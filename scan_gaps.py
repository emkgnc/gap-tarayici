#!/usr/bin/env python3
"""
ABD hisselerinde son 5 işlem günündeki FULL GAP'leri bulur.

Full gap tanımı
  Yukarı: gap günündeki en düşük fiyat  > bir önceki günün en yüksek fiyatı
  Aşağı : gap günündeki en yüksek fiyat < bir önceki günün en düşük fiyatı
Yani gap günü boyunca fiyat, bir önceki günün aralığına hiç girmemiştir.

Dolma (fill)
  Gap'ten sonraki günlerde fiyat boşluğa ne kadar girdi?
  %0    -> açık
  %100  -> doldu (fiyat gap öncesi seviyeye geri döndü)
  arası -> kısmen doldu

Her gap için ayrıca
  ADR%       : son 20 işlem gününde ortalama günlük aralık
               100 * (ortalama(en yüksek / en düşük) - 1)
  Ort. hacim : son 20 işlem gününün ortalama hacmi
  Piyasa değ.: Nasdaq hisse tarayıcısından (NYSE, Nasdaq, AMEX hisseleri)

Veri
  Fiyatlar: Massive (eski adıyla Polygon.io) "Grouped Daily" uç noktası. Tek
  istekte bir günün bütün ABD hisseleri gelir. Ücretsiz planda dakikada 5 istek
  hakkı olduğu için istekler arasında beklenir; 20 gün ≈ 4-5 dakika.
  Ücretsiz planda o günün verisi yoktur; bir günün verisi New York saatiyle
  gece yarısından sonra açılır.

Çıktı
  docs/gaps.json  - ham sonuç
  docs/data.js    - web sayfasının okuduğu dosya (window.GAP_DATA = {...})

Kullanım
  MASSIVE_API_KEY=anahtarın python3 scan_gaps.py

Sadece Python'un kendi kütüphaneleri kullanılır; pip install gerekmez.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------- ayarlar
API_BASE = os.environ.get("MASSIVE_API_BASE", "https://api.massive.com")
GROUPED_PATH = "/v2/aggs/grouped/locale/us/market/stocks/{day}"
NASDAQ_URL = os.environ.get("NASDAQ_SCREENER_URL",
                            "https://api.nasdaq.com/api/screener/stocks?download=true")

WINDOW_DAYS = 5          # gap'lere kaç işlem günü geriye bakılır ("1 hafta")
ADR_DAYS = 20            # ADR ve ortalama hacim kaç günden hesaplanır
ADR_MIN_BARS = 10        # bundan az günlük verisi olan hissede ADR hesaplanmaz
MIN_PRICE = 1.0          # gap günü kapanışı bunun altındaysa listeye alma ($)
MIN_VOLUME = 50_000      # gap günü hacmi bunun altındaysa listeye alma (adet)
MIN_AVG_VOLUME = 100_000 # 20 günlük ortalama hacim bunun altındaysa alma (adet)
REQUESTS_PER_MIN = int(os.environ.get("MASSIVE_REQUESTS_PER_MIN", "5"))
MAX_LOOKBACK_DAYS = 45   # tatiller için en fazla bu kadar takvim günü geri git
TOTAL_DAYS = max(WINDOW_DAYS + 1, ADR_DAYS)

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "docs")
NEW_YORK = ZoneInfo("America/New_York")


class ApiError(Exception):
    """Taramayı durduran hata (mesajı loglarda görünür)."""


class NotAvailableYet(Exception):
    """İstenen günün verisi plana göre henüz açılmamış (HTTP 403)."""


# ---------------------------------------------------------------- fiyat verisi
def fetch_grouped(day: date, api_key: str) -> list[dict]:
    """Bir günün bütün ABD hisselerini getirir. Tatil günü -> boş liste."""
    url = (API_BASE + GROUPED_PATH.format(day=day.isoformat())
           + "?adjusted=true&include_otc=false")
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "gap-tarayici/1.0",
    })
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                payload = json.load(resp)
            return payload.get("results") or []
        except urllib.error.HTTPError as err:
            body = err.read().decode("utf-8", "replace")[:300]
            if err.code == 429 and attempt == 0:
                print("  dakika limiti aşıldı, 65 sn bekleniyor...", flush=True)
                time.sleep(65)
                continue
            if err.code == 401:
                raise ApiError("API anahtarı geçersiz (401). MASSIVE_API_KEY değerini kontrol et.")
            if err.code == 403:
                raise NotAvailableYet(body)
            raise ApiError(f"{day} için HTTP {err.code}: {body}")
        except urllib.error.URLError as err:
            if attempt == 0:
                time.sleep(10)
                continue
            raise ApiError(f"{day} için bağlantı hatası: {err.reason}")
    raise ApiError(f"{day} için istek başarısız.")


def index_bars(rows: list[dict]) -> dict[str, dict]:
    """API satırlarını {hisse: {o,h,l,c,v}} sözlüğüne çevirir."""
    bars = {}
    for r in rows:
        t = r.get("T")
        if not t or r.get("otc"):
            continue
        try:
            bar = {k: float(r[k]) for k in ("o", "h", "l", "c", "v")}
        except (KeyError, TypeError, ValueError):
            continue
        if bar["h"] <= 0 or bar["l"] <= 0 or bar["h"] < bar["l"]:
            continue
        bars[t] = bar
    return bars


def collect_days(api_key: str, today_ny: date, fetch=fetch_grouped,
                 sleep=time.sleep, need: int = TOTAL_DAYS):
    """
    Dünden (New York tarihi) geriye doğru giderek `need` işlem günü toplar.
    Dönüş: [(tarih, {hisse: bar}), ...] eskiden yeniye.
    """
    wait = 60.0 / max(REQUESTS_PER_MIN, 1) + 0.5
    days: list[tuple[date, dict]] = []
    d = today_ny - timedelta(days=1)
    calls = 0
    while len(days) < need and (today_ny - d).days <= MAX_LOOKBACK_DAYS:
        if d.weekday() < 5:  # hafta sonuna istek atma
            if calls:
                sleep(wait)
            calls += 1
            try:
                rows = fetch(d, api_key)
            except NotAvailableYet as err:
                if not days:  # en yeni gün henüz açılmamış olabilir: atla
                    print(f"  {d}: henüz yok (403), bir önceki güne geçiliyor", flush=True)
                    d -= timedelta(days=1)
                    continue
                raise ApiError(f"{d} verisine planın izin vermiyor (403): {err}")
            bars = index_bars(rows)
            if bars:
                days.append((d, bars))
                print(f"  {d}: {len(bars)} hisse", flush=True)
            else:
                print(f"  {d}: işlem yok (tatil)", flush=True)
        d -= timedelta(days=1)
    if len(days) < need:
        raise ApiError(f"{need} işlem günü bulunamadı (bulunan: {len(days)}).")
    days.reverse()
    return days


# ---------------------------------------------------------------- piyasa değeri
def parse_money(value) -> float | None:
    """'1,234,567.00' / '$1.2' / 1234 -> float; boş ya da 0 -> None."""
    if value is None:
        return None
    try:
        num = float(str(value).replace(",", "").replace("$", "").strip())
    except ValueError:
        return None
    return num if num > 0 else None


def fetch_market_caps(url: str | None = None) -> dict[str, float] | None:
    """
    Nasdaq hisse tarayıcısından {hisse: piyasa değeri $} döndürür.
    Alınamazsa None döner; tarama durmaz, sadece piyasa değeri boş kalır.
    """
    req = urllib.request.Request(url or NASDAQ_URL, headers={
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Origin": "https://www.nasdaq.com",
        "Referer": "https://www.nasdaq.com/",
    })
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                payload = json.load(resp)
            data = payload.get("data") or {}
            rows = data.get("rows") or (data.get("table") or {}).get("rows") or []
            caps = {}
            for r in rows:
                sym = str(r.get("symbol") or "").strip().upper()
                if not sym or "^" in sym:      # tercihli hisseler
                    continue
                cap = parse_money(r.get("marketCap"))
                if cap:
                    caps[sym.replace("/", ".")] = cap   # BRK/B -> BRK.B (Massive yazımı)
            if caps:
                return caps
            print("  UYARI: Nasdaq yanıtında piyasa değeri yok", flush=True)
            return None
        except Exception as err:  # ağ, JSON, beklenmeyen biçim
            if attempt == 0:
                time.sleep(10)
                continue
            print(f"  UYARI: piyasa değeri alınamadı: {err}", flush=True)
            return None
    return None


# ---------------------------------------------------------------- hesap
def fill_ratio(direction: str, zone_low: float, zone_high: float,
               after: list[dict]) -> float:
    """Gap boşluğunun sonraki günlerde ne kadar dolduğu (0..1)."""
    size = zone_high - zone_low
    if not after or size <= 0:
        return 0.0
    if direction == "up":
        deepest = min(b["l"] for b in after)
        ratio = (zone_high - deepest) / size
    else:
        deepest = max(b["h"] for b in after)
        ratio = (deepest - zone_low) / size
    return max(0.0, min(1.0, ratio))


def status_of(ratio: float) -> str:
    if ratio <= 0:
        return "open"
    if ratio >= 1:
        return "filled"
    return "partial"


def pct(a: float, b: float) -> float:
    return round((a - b) / b * 100.0, 2)


def ticker_stats(days, ticker: str):
    """Son ADR_DAYS günden (ADR%, ortalama hacim). Veri azsa (None, None)."""
    bars = [d[1][ticker] for d in days[-ADR_DAYS:] if ticker in d[1]]
    if len(bars) < ADR_MIN_BARS:
        return None, None
    adr = (sum(b["h"] / b["l"] for b in bars) / len(bars) - 1) * 100
    avg_vol = sum(b["v"] for b in bars) / len(bars)
    return round(adr, 2), int(avg_vol)


def find_gaps(days, market_caps: dict | None = None,
              min_price: float = MIN_PRICE, min_volume: float = MIN_VOLUME,
              min_avg_volume: float = MIN_AVG_VOLUME) -> list[dict]:
    """
    days: collect_days çıktısı. Son WINDOW_DAYS gündeki bütün full gap'leri
    döndürür; ADR ve ortalama hacim son ADR_DAYS günden hesaplanır.
    """
    caps = market_caps or {}
    window = days[-(WINDOW_DAYS + 1):]
    stats_cache: dict[str, tuple] = {}
    gaps = []
    last_index = len(window) - 1
    for i in range(1, len(window)):
        day, bars = window[i]
        prev = window[i - 1][1]
        for ticker, b in bars.items():
            p = prev.get(ticker)
            if p is None:
                continue
            if b["c"] < min_price or b["v"] < min_volume:
                continue
            if b["l"] > p["h"]:
                direction, zone_low, zone_high = "up", p["h"], b["l"]
                gap = pct(b["l"], p["h"])
            elif b["h"] < p["l"]:
                direction, zone_low, zone_high = "down", b["h"], p["l"]
                gap = pct(b["h"], p["l"])
            else:
                continue
            if ticker not in stats_cache:
                stats_cache[ticker] = ticker_stats(days, ticker)
            adr, avg_vol = stats_cache[ticker]
            if avg_vol is not None and avg_vol < min_avg_volume:
                continue
            after = [window[j][1][ticker] for j in range(i + 1, len(window))
                     if ticker in window[j][1]]
            ratio = fill_ratio(direction, zone_low, zone_high, after)
            last = after[-1] if after else b
            cap = caps.get(ticker)
            gaps.append({
                "t": ticker,
                "d": day.isoformat(),
                "ago": last_index - i,           # 0 = en son işlem günü
                "dir": direction,
                "gap": gap,                      # boşluk büyüklüğü, %
                "og": pct(b["o"], p["c"]),       # açılışın önceki kapanışa göre farkı, %
                "zl": round(zone_low, 4),        # boşluğun alt sınırı
                "zh": round(zone_high, 4),       # boşluğun üst sınırı
                "o": round(b["o"], 4), "h": round(b["h"], 4),
                "l": round(b["l"], 4), "c": round(b["c"], 4),
                "pc": round(p["c"], 4),          # gap öncesi kapanış
                "v": int(b["v"]),                # gap günü hacmi
                "av": avg_vol,                   # 20 günlük ortalama hacim
                "adr": adr,                      # 20 günlük ADR, %
                "mc": int(cap) if cap else None, # piyasa değeri, $
                "fill": round(ratio * 100, 1),
                "st": status_of(ratio),
                "last": round(last["c"], 4),     # en son kapanış
                "since": pct(last["c"], b["c"]), # gap günü kapanışından bu yana, %
            })
    gaps.sort(key=lambda g: (g["d"], abs(g["gap"])), reverse=True)
    return gaps


def build_output(days, market_caps: dict | None = None,
                 generated_at: datetime | None = None, sample: bool = False) -> dict:
    generated_at = generated_at or datetime.now(timezone.utc)
    gaps = find_gaps(days, market_caps)
    window = days[-(WINDOW_DAYS + 1):]
    return {
        "generated_at": generated_at.astimezone(timezone.utc)
                                    .isoformat(timespec="seconds")
                                    .replace("+00:00", "Z"),
        "sample": sample,
        "source": "Massive Grouped Daily (adjusted)",
        "reference_day": window[0][0].isoformat(),
        "days": [d.isoformat() for d, _ in window[1:]],
        "tickers_scanned": len(days[-1][1]),
        "min_price": MIN_PRICE,
        "min_volume": MIN_VOLUME,
        "min_avg_volume": MIN_AVG_VOLUME,
        "adr_days": ADR_DAYS,
        "mcap_source": "Nasdaq" if market_caps else None,
        "mcap_count": len(market_caps or {}),
        "count_up": sum(1 for g in gaps if g["dir"] == "up"),
        "count_down": sum(1 for g in gaps if g["dir"] == "down"),
        "gaps": gaps,
    }


def write_outputs(result: dict, out_dir: str = OUT_DIR) -> None:
    os.makedirs(out_dir, exist_ok=True)
    text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    for name, content in (("gaps.json", text),
                          ("data.js", f"window.GAP_DATA={text};\n")):
        path = os.path.join(out_dir, name)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp, path)


# ---------------------------------------------------------------- çalıştır
def main() -> int:
    api_key = os.environ.get("MASSIVE_API_KEY", "").strip()
    if not api_key:
        print("HATA: MASSIVE_API_KEY tanımlı değil.", file=sys.stderr)
        return 2
    today_ny = datetime.now(NEW_YORK).date()
    print(f"Tarama başlıyor (New York tarihi: {today_ny}, {TOTAL_DAYS} işlem günü)", flush=True)
    try:
        days = collect_days(api_key, today_ny)
    except ApiError as err:
        print(f"HATA: {err}", file=sys.stderr)
        return 1
    print("Piyasa değerleri alınıyor (Nasdaq)...", flush=True)
    caps = fetch_market_caps()
    if caps:
        print(f"  {len(caps)} hissenin piyasa değeri alındı", flush=True)
    result = build_output(days, caps)
    write_outputs(result)
    with_cap = sum(1 for g in result["gaps"] if g["mc"])
    print(f"Bitti: {result['count_up']} yukarı, {result['count_down']} aşağı full gap "
          f"({result['days'][0]} – {result['days'][-1]}, "
          f"{result['tickers_scanned']} hisse tarandı, "
          f"{with_cap} gap'te piyasa değeri var)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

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

Veri
  Massive (eski adıyla Polygon.io) "Grouped Daily" uç noktası: tek istekte
  bir günün bütün ABD hisselerinin açılış/yüksek/düşük/kapanış/hacim değerleri.
  Ücretsiz planda dakikada 5 istek hakkı olduğu için istekler arasında beklenir.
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

WINDOW_DAYS = 5          # kaç işlem gününe bakılır ("1 hafta")
MIN_PRICE = 1.0          # gap günü kapanışı bunun altındaysa listeye alma ($)
MIN_VOLUME = 50_000      # gap günü hacmi bunun altındaysa listeye alma (adet)
REQUESTS_PER_MIN = int(os.environ.get("MASSIVE_REQUESTS_PER_MIN", "5"))
MAX_LOOKBACK_DAYS = 20   # tatiller için en fazla bu kadar takvim günü geri git

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "docs")
NEW_YORK = ZoneInfo("America/New_York")


class ApiError(Exception):
    """Taramayı durduran hata (mesajı loglarda görünür)."""


class NotAvailableYet(Exception):
    """İstenen günün verisi plana göre henüz açılmamış (HTTP 403)."""


# ---------------------------------------------------------------- veri çekme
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
                 sleep=time.sleep, window: int = WINDOW_DAYS):
    """
    Dünden (New York tarihi) geriye doğru giderek window+1 işlem günü toplar.
    İlk gün yalnızca karşılaştırma içindir (ilk gap gününün "önceki günü").
    Dönüş: [(tarih, {hisse: bar}), ...] eskiden yeniye.
    """
    need = window + 1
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


def find_gaps(days, min_price: float = MIN_PRICE,
              min_volume: float = MIN_VOLUME) -> list[dict]:
    """days: collect_days çıktısı. Penceredeki bütün full gap'leri döndürür."""
    gaps = []
    last_index = len(days) - 1
    for i in range(1, len(days)):
        day, bars = days[i]
        prev = days[i - 1][1]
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
            after = [days[j][1][ticker] for j in range(i + 1, len(days))
                     if ticker in days[j][1]]
            ratio = fill_ratio(direction, zone_low, zone_high, after)
            last = after[-1] if after else b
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
                "v": int(b["v"]),
                "fill": round(ratio * 100, 1),
                "st": status_of(ratio),
                "last": round(last["c"], 4),     # en son kapanış
                "since": pct(last["c"], b["c"]), # gap günü kapanışından bu yana, %
            })
    gaps.sort(key=lambda g: (g["d"], abs(g["gap"])), reverse=True)
    return gaps


def build_output(days, generated_at: datetime | None = None,
                 sample: bool = False) -> dict:
    generated_at = generated_at or datetime.now(timezone.utc)
    gaps = find_gaps(days)
    return {
        "generated_at": generated_at.astimezone(timezone.utc)
                                    .isoformat(timespec="seconds")
                                    .replace("+00:00", "Z"),
        "sample": sample,
        "source": "Massive Grouped Daily (adjusted)",
        "reference_day": days[0][0].isoformat(),
        "days": [d.isoformat() for d, _ in days[1:]],
        "tickers_scanned": len(days[-1][1]),
        "min_price": MIN_PRICE,
        "min_volume": MIN_VOLUME,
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
    print(f"Tarama başlıyor (New York tarihi: {today_ny})", flush=True)
    try:
        days = collect_days(api_key, today_ny)
    except ApiError as err:
        print(f"HATA: {err}", file=sys.stderr)
        return 1
    result = build_output(days)
    write_outputs(result)
    print(f"Bitti: {result['count_up']} yukarı, {result['count_down']} aşağı full gap "
          f"({result['days'][0]} – {result['days'][-1]}, "
          f"{result['tickers_scanned']} hisse tarandı)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

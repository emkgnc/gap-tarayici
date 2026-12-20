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
  Piyasa değ.: SEC'e bildirilen hisse sayısı × son kapanış (yaklaşık).
               SEC'ten alınamazsa Nasdaq hisse tarayıcısı denenir.

Parabolik hareket taraması (docs/parabolic.js)
  Son 5 işlem gününde sert yükselen (parabolic short adayı) ya da sert düşen
  (parabolic long adayı) hisseler. Her hisse için kontrol listesi:
    1. Üst üste en az 3 yükseliş (long: düşüş) günü
    2. Son 3 günün en az 2'sinde günlük hareket bir önceki günden büyük (hızlanma)
    3. Son 2 günde hacim art arda artmış
    4. Son 2 gün gap ile açılmış (açılış önceki kapanışın üstünde / altında)
    5. Fiyat 10 günlük ortalamadan en az 3 ADR uzakta

Veri
  Fiyatlar: Massive (eski adıyla Polygon.io) "Grouped Daily" uç noktası. Tek
  istekte bir günün bütün ABD hisseleri gelir. Ücretsiz planda dakikada 5 istek
  hakkı olduğu için istekler arasında beklenir; 20 gün ≈ 4-5 dakika.
  Ücretsiz planda o günün verisi yoktur; bir günün verisi New York saatiyle
  gece yarısından sonra açılır.

Çıktı
  docs/gaps.json, docs/data.js            - full gap sayfası (index.html)
  docs/parabolic.json, docs/parabolic.js  - parabolik hareket sayfası (parabolik.html)

Kullanım
  MASSIVE_API_KEY=anahtarın python3 scan_gaps.py

Sadece Python'un kendi kütüphaneleri kullanılır; pip install gerekmez.
"""

from __future__ import annotations

import gzip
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
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_FRAMES_URL = ("https://data.sec.gov/api/xbrl/frames/dei/"
                  "EntityCommonStockSharesOutstanding/shares/{period}.json")

WINDOW_DAYS = 5          # gap'lere kaç işlem günü geriye bakılır ("1 hafta")
ADR_DAYS = 20            # ADR ve ortalama hacim kaç günden hesaplanır
ADR_MIN_BARS = 10        # bundan az günlük verisi olan hissede ADR hesaplanmaz
MIN_PRICE = 1.0          # gap günü kapanışı bunun altındaysa listeye alma ($)
MIN_VOLUME = 50_000      # gap günü hacmi bunun altındaysa listeye alma (adet)
MIN_AVG_VOLUME = 100_000 # 20 günlük ortalama hacim bunun altındaysa alma (adet)
REQUESTS_PER_MIN = int(os.environ.get("MASSIVE_REQUESTS_PER_MIN", "5"))
MAX_LOOKBACK_DAYS = 45   # tatiller için en fazla bu kadar takvim günü geri git
TOTAL_DAYS = max(WINDOW_DAYS + 1, ADR_DAYS)

PARA_LOOKBACK = 5        # parabolik hareket: kaç işlem günlük değişim
PARA_MIN_UP = 25.0       # bu kadar (%) yükselen short adayı olarak listeye girer
PARA_MIN_DOWN = 15.0     # bu kadar (%) düşen long adayı olarak listeye girer
PARA_MIN_AVG_VOLUME = 100_000
PARA_EXT_ADR = 3.0       # 10 günlük ortalamadan kaç ADR uzaklık "aşırı uzama" sayılır
PARA_NEED = 11           # son 11 günün eksiksiz verisi gerekir (10 günlük ortalama)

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


def http_get_json(url: str, headers: dict, timeout: int = 60):
    req = urllib.request.Request(url, headers={**headers, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
            raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


def sec_user_agent() -> str:
    """SEC, isteklerde ad ve iletişim adresi ister."""
    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    if ua:
        return ua
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "").strip() or "gap-tarayici"
    return f"gap-tarayici {owner}@users.noreply.github.com"


def recent_quarters(today: date, n: int = 4) -> list[str]:
    """Bugünden geriye n çeyrek: ['CY2026Q4I', 'CY2026Q3I', ...]"""
    y, q = today.year, (today.month - 1) // 3 + 1
    out = []
    for _ in range(n):
        out.append(f"CY{y}Q{q}I")
        q -= 1
        if q == 0:
            y, q = y - 1, 4
    return out


def fetch_sec_caps(last_bars: dict, today: date, get=http_get_json,
                   tickers_url: str | None = None, frames_url: str | None = None,
                   pause: float = 0.2) -> dict[str, float] | None:
    """
    SEC'e bildirilen dolaşımdaki hisse sayısı × son kapanış = yaklaşık piyasa değeri.
    Hisse sayısı şirketlerin raporlarının kapağından gelir (dei:EntityCommonStockSharesOutstanding).
    """
    headers = {"User-Agent": sec_user_agent(), "Accept": "application/json"}
    try:
        tickers = get(tickers_url or SEC_TICKERS_URL, headers)
    except Exception as err:
        print(f"  UYARI: SEC hisse listesi alınamadı: {err}", flush=True)
        return None
    cik_of = {}
    for row in (tickers.values() if isinstance(tickers, dict) else tickers):
        try:
            sym = str(row["ticker"]).strip().upper().replace("-", ".")  # BRK-B -> BRK.B
            cik_of[sym] = int(row["cik_str"])
        except (KeyError, TypeError, ValueError):
            continue
    shares: dict[int, tuple[str, float]] = {}
    for period in recent_quarters(today):
        try:
            frame = get((frames_url or SEC_FRAMES_URL).format(period=period), headers)
        except Exception as err:
            print(f"  SEC {period}: alınamadı ({err})", flush=True)
            continue
        for r in frame.get("data") or []:
            try:
                cik, end, val = int(r["cik"]), str(r["end"]), float(r["val"])
            except (KeyError, TypeError, ValueError):
                continue
            if val > 0 and (cik not in shares or end > shares[cik][0]):
                shares[cik] = (end, val)
        time.sleep(pause)  # SEC: saniyede 10 istekten az
    if not shares:
        print("  UYARI: SEC'ten hisse sayısı alınamadı", flush=True)
        return None
    caps = {}
    for t, bar in last_bars.items():
        cik = cik_of.get(t)
        if cik in shares:
            caps[t] = shares[cik][1] * bar["c"]
    return caps or None


def get_market_caps(last_bars: dict, today: date):
    """Önce SEC, olmazsa Nasdaq. Dönüş: (piyasa değerleri, kaynak) ya da (None, None)."""
    caps = fetch_sec_caps(last_bars, today)
    if caps:
        return caps, "SEC"
    caps = fetch_nasdaq_caps(timeout=25, attempts=1)
    if caps:
        return caps, "Nasdaq"
    return None, None


def fetch_nasdaq_caps(url: str | None = None, timeout: int = 60,
                      attempts: int = 2) -> dict[str, float] | None:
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
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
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
            if attempt + 1 < attempts:
                time.sleep(10)
                continue
            print(f"  UYARI: Nasdaq'tan piyasa değeri alınamadı: {err}", flush=True)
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


def build_output(days, market_caps: dict | None = None, mcap_source: str | None = None,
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
        "mcap_source": (mcap_source or "?") if market_caps else None,
        "mcap_count": len(market_caps or {}),
        "count_up": sum(1 for g in gaps if g["dir"] == "up"),
        "count_down": sum(1 for g in gaps if g["dir"] == "down"),
        "gaps": gaps,
    }


# ---------------------------------------------------------------- parabolik hareket
def parabolic_row(days, ticker: str, cap: float | None):
    """Bir hissenin son 5 günlük parabolik hareket satırı; aday değilse None."""
    seq = [d[1].get(ticker) for d in days[-PARA_NEED:]]
    if len(seq) < PARA_NEED or any(b is None for b in seq):
        return None
    last = seq[-1]
    if last["c"] < MIN_PRICE:
        return None
    chg = pct(last["c"], seq[-1 - PARA_LOOKBACK]["c"])
    if chg >= PARA_MIN_UP:
        side, sgn = "short", 1
    elif chg <= -PARA_MIN_DOWN:
        side, sgn = "long", -1
    else:
        return None
    adr, avg_vol = ticker_stats(days, ticker)
    if not adr or avg_vol < PARA_MIN_AVG_VOLUME:
        return None

    closes = [b["c"] for b in seq]
    daily = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    streak = 0
    for x in reversed(daily):
        if x * sgn > 0:
            streak += 1
        else:
            break
    accel = sum(1 for i in (-3, -2, -1)
                if daily[i] * sgn > 0 and (daily[i] - daily[i - 1]) * sgn > 0)
    vols = [b["v"] for b in seq]
    vol_up = vols[-1] > vols[-2] > vols[-3]
    opened_away = [(seq[i]["o"] - seq[i - 1]["c"]) * sgn > 0
                   for i in range(len(seq) - PARA_LOOKBACK, len(seq))]
    sma10 = sum(closes[-10:]) / 10
    d10 = pct(last["c"], sma10)
    ext = round(d10 / adr, 2)
    window = seq[-PARA_LOOKBACK:]
    if side == "short":
        from_extreme = pct(last["c"], max(b["h"] for b in window))
    else:
        from_extreme = pct(last["c"], min(b["l"] for b in window))
    checks = [streak >= 3, accel >= 2, vol_up, opened_away[-1] and opened_away[-2],
              ext * sgn >= PARA_EXT_ADR]
    return {
        "t": ticker,
        "side": side,
        "chg": chg,                       # 5 günlük değişim, %
        "c": round(last["c"], 4),         # son kapanış
        "c0": round(seq[-1 - PARA_LOOKBACK]["c"], 4),  # 5 gün önceki kapanış
        "fx": from_extreme,               # short: 5 günün zirvesinden, long: dibinden uzaklık, %
        "streak": streak,                 # üst üste yükseliş (long: düşüş) günü
        "gaps": sum(opened_away),         # son 5 günde gap ile açılış sayısı
        "d10": d10,                       # 10 günlük ortalamaya uzaklık, %
        "ext": ext,                       # aynı uzaklık, ADR cinsinden
        "k": [int(x) for x in checks],    # kontrol listesi
        "score": sum(checks),
        "adr": adr,
        "av": avg_vol,
        "v": int(last["v"]),
        "mc": int(cap) if cap else None,
        "sp": [round(x, 4) for x in closes[-10:]],  # son 10 kapanış (küçük grafik)
    }


def find_parabolic(days, market_caps: dict | None = None) -> list[dict]:
    caps = market_caps or {}
    rows = [r for t in days[-1][1]
            if (r := parabolic_row(days, t, caps.get(t))) is not None]
    rows.sort(key=lambda r: (r["score"], abs(r["chg"])), reverse=True)
    return rows


def build_parabolic_output(days, market_caps: dict | None = None,
                           mcap_source: str | None = None,
                           generated_at: datetime | None = None,
                           sample: bool = False) -> dict:
    generated_at = generated_at or datetime.now(timezone.utc)
    rows = find_parabolic(days, market_caps)
    return {
        "generated_at": generated_at.astimezone(timezone.utc)
                                    .isoformat(timespec="seconds")
                                    .replace("+00:00", "Z"),
        "sample": sample,
        "lookback": PARA_LOOKBACK,
        "base_day": days[-1 - PARA_LOOKBACK][0].isoformat(),
        "last_day": days[-1][0].isoformat(),
        "tickers_scanned": len(days[-1][1]),
        "min_up": PARA_MIN_UP,
        "min_down": PARA_MIN_DOWN,
        "min_avg_volume": PARA_MIN_AVG_VOLUME,
        "ext_adr": PARA_EXT_ADR,
        "mcap_source": (mcap_source or "?") if market_caps else None,
        "count_short": sum(1 for r in rows if r["side"] == "short"),
        "count_long": sum(1 for r in rows if r["side"] == "long"),
        "rows": rows,
    }


def write_outputs(result: dict, out_dir: str = OUT_DIR, json_name: str = "gaps.json",
                  js_name: str = "data.js", var: str = "GAP_DATA") -> None:
    os.makedirs(out_dir, exist_ok=True)
    text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    for name, content in ((json_name, text),
                          (js_name, f"window.{var}={text};\n")):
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
    print("Piyasa değerleri alınıyor...", flush=True)
    caps, source = get_market_caps(days[-1][1], today_ny)
    if caps:
        print(f"  {len(caps)} hissenin piyasa değeri hesaplandı (kaynak: {source})", flush=True)
    result = build_output(days, caps, source)
    write_outputs(result)
    para = build_parabolic_output(days, caps, source)
    write_outputs(para, json_name="parabolic.json", js_name="parabolic.js", var="PARA_DATA")
    print(f"Parabolik: {para['count_short']} short adayı, {para['count_long']} long adayı")
    with_cap = sum(1 for g in result["gaps"] if g["mc"])
    print(f"Bitti: {result['count_up']} yukarı, {result['count_down']} aşağı full gap "
          f"({result['days'][0]} – {result['days'][-1]}, "
          f"{result['tickers_scanned']} hisse tarandı, "
          f"{with_cap} gap'te piyasa değeri var)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

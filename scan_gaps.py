#!/usr/bin/env python3
"""
ABD hisselerinde son 5 işlem günündeki FULL GAP'leri bulur.

Full gap tanımı
  Yukarı: gap günündeki en düşük fiyat  > bir önceki günün en yüksek fiyatı
  Aşağı : gap günündeki en yüksek fiyat < bir önceki günün en düşük fiyatı
Yani gap günü boyunca fiyat, bir önceki günün aralığına hiç girmemiştir.

Breakout taraması (docs/breakout.js) — Qullamaggie tarzı
  Son 3 ayda (63 işlem günü) dipten zirveye en az %15 yükselmiş, 50 günlük
  ortalamanın üstünde ve zirvesinden en fazla %35 geri çekilmiş hisseler.
  Kontrol listesi: 10/20 günlük ortalamada "sörf", yükselen dipler, daralan
  aralık (son 10 gün / ADR ≤ 3), hacim kuruması (son 5 gün / 20 gün < 0,8),
  yükselen 10 ve 20 günlük ortalamalar.

Fiyat geçmişi
  Günlük fiyatlar .cache/bars/ içinde gün gün saklanır (GitHub Actions önbelleği);
  her taramada sadece eksik günler çekilir. Bölünen hisselerin eski fiyatları
  Massive'ın bölünme listesiyle bulunup hisse bazında yeniden çekilir.

Dolma (fill)
  Gap'ten sonraki günlerde fiyat boşluğa ne kadar girdi?
  %0    -> açık
  %100  -> doldu (fiyat gap öncesi seviyeye geri döndü)
  arası -> kısmen doldu

Her gap için ayrıca
  ADR%       : son 20 işlem gününde ortalama günlük aralık
               100 * (ortalama(en yüksek / en düşük) - 1)
  Ort. hacim : son 20 işlem gününün ortalama hacmi
  Piyasa değ.: dolaşımdaki hisse sayısı × son kapanış. Hisse sayıları Massive'dan
               hisse hisse sorgulanır ve data/shares.json'da saklanır (60 günde
               bir yenilenir). Dakikada 5 istek sınırı yüzünden her taramada
               sınırlı süre ayrılır; henüz sorgulanmamış hisseler "…" görünür.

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
  data/shares.json                        - hisse sayısı önbelleği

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
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------- ayarlar
API_BASE = os.environ.get("MASSIVE_API_BASE", "https://api.massive.com")
GROUPED_PATH = "/v2/aggs/grouped/locale/us/market/stocks/{day}"
OVERVIEW_PATH = "/v3/reference/tickers/{ticker}"
SPLITS_PATH = "/v3/reference/splits"
RANGE_PATH = "/v2/aggs/ticker/{ticker}/range/1/day/{start}/{end}"

WINDOW_DAYS = 5          # gap'lere kaç işlem günü geriye bakılır ("1 hafta")
ADR_DAYS = 20            # ADR ve ortalama hacim kaç günden hesaplanır
ADR_MIN_BARS = 10        # bundan az günlük verisi olan hissede ADR hesaplanmaz
MIN_PRICE = 1.0          # gap günü kapanışı bunun altındaysa listeye alma ($)
MIN_VOLUME = 50_000      # gap günü hacmi bunun altındaysa listeye alma (adet)
MIN_AVG_VOLUME = 100_000 # 20 günlük ortalama hacim bunun altındaysa alma (adet)
REQUESTS_PER_MIN = int(os.environ.get("MASSIVE_REQUESTS_PER_MIN", "5"))
MAX_LOOKBACK_DAYS = 110  # tatiller için en fazla bu kadar takvim günü geri git

BO_LOOKBACK = 63         # breakout: 3 aylık pencere (işlem günü)
BO_MIN_LEG = 15.0        # 3 ayda dipten zirveye en az bu kadar (%) yükselmiş olmalı
BO_MAX_PULLBACK = 35.0   # zirveden en fazla bu kadar (%) geri çekilmiş olmalı
BO_MIN_BARS = 55         # 3 aylık pencerede en az bu kadar günlük veri
BO_MIN_AVG_VOLUME = 100_000
TOTAL_DAYS = max(WINDOW_DAYS + 1, ADR_DAYS, BO_LOOKBACK + 2)

PARA_LOOKBACK = 5        # parabolik hareket: kaç işlem günlük değişim
PARA_MIN_UP = 25.0       # bu kadar (%) yükselen short adayı olarak listeye girer
PARA_MIN_DOWN = 15.0     # bu kadar (%) düşen long adayı olarak listeye girer
PARA_MIN_AVG_VOLUME = 100_000
PARA_EXT_ADR = 3.0       # 10 günlük ortalamadan kaç ADR uzaklık "aşırı uzama" sayılır
PARA_NEED = 11           # son 11 günün eksiksiz verisi gerekir (10 günlük ortalama)

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "docs")
BARS_DIR = os.environ.get("BARS_DIR", os.path.join(HERE, ".cache", "bars"))
BARS_KEEP_DAYS = 160     # bundan eski (takvim günü) fiyat dosyaları silinir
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


def day_path(cache_dir: str, d: date) -> str:
    return os.path.join(cache_dir, f"{d.isoformat()}.json.gz")


def read_cached_day(cache_dir: str, d: date):
    """Önbellekteki gün: (bars, çekildiği tarih). Yoksa None. Tatilse bars = {}."""
    try:
        with gzip.open(day_path(cache_dir, d), "rt", encoding="utf-8") as fh:
            data = json.load(fh)
        fetched = date.fromisoformat(data["f"])
        bars = {t: {"o": v[0], "h": v[1], "l": v[2], "c": v[3], "v": v[4]}
                for t, v in data["b"].items()}
        return bars, fetched
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, EOFError) as err:
        print(f"  UYARI: {d} önbellek dosyası bozuk ({err}), yeniden çekilecek", flush=True)
        return None


def write_cached_day(cache_dir: str, d: date, bars: dict, fetched: date) -> None:
    os.makedirs(cache_dir, exist_ok=True)
    data = {"f": fetched.isoformat(),
            "b": {t: [round(b["o"], 4), round(b["h"], 4), round(b["l"], 4),
                      round(b["c"], 4), int(b["v"])] for t, b in bars.items()}}
    path = day_path(cache_dir, d)
    with gzip.open(path + ".tmp", "wt", encoding="utf-8") as fh:
        json.dump(data, fh, separators=(",", ":"))
    os.replace(path + ".tmp", path)


def prune_cache(cache_dir: str, today: date, keep_days: int = BARS_KEEP_DAYS) -> None:
    if not os.path.isdir(cache_dir):
        return
    for name in os.listdir(cache_dir):
        if name.endswith(".json.gz"):
            try:
                if (today - date.fromisoformat(name[:10])).days > keep_days:
                    os.remove(os.path.join(cache_dir, name))
            except ValueError:
                continue


def collect_days(api_key: str, today_ny: date, fetch=fetch_grouped,
                 sleep=time.sleep, need: int = TOTAL_DAYS,
                 cache_dir: str | None = None, fetched_on: dict | None = None):
    """
    Dünden (New York tarihi) geriye doğru giderek `need` işlem günü toplar.
    cache_dir verilirse önce önbelleğe bakar, sadece eksik günleri çeker.
    fetched_on sözlüğüne her günün hangi tarihte çekildiği yazılır.
    Dönüş: [(tarih, {hisse: bar}), ...] eskiden yeniye.
    """
    wait = 60.0 / max(REQUESTS_PER_MIN, 1) + 0.5
    days: list[tuple[date, dict]] = []
    d = today_ny - timedelta(days=1)
    calls = cached = 0
    while len(days) < need and (today_ny - d).days <= MAX_LOOKBACK_DAYS:
        if d.weekday() < 5:  # hafta sonuna istek atma
            hit = read_cached_day(cache_dir, d) if cache_dir else None
            if hit is not None:
                bars, fetched = hit
                cached += 1
            else:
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
                bars, fetched = index_bars(rows), today_ny
                # tatil işaretini sadece birkaç gün geçmişse sakla (veri gecikmesine karşı)
                if cache_dir and (bars or (today_ny - d).days > 4):
                    write_cached_day(cache_dir, d, bars, fetched)
                print(f"  {d}: " + (f"{len(bars)} hisse" if bars else "işlem yok (tatil)"), flush=True)
            if bars:
                days.append((d, bars))
                if fetched_on is not None:
                    fetched_on[d] = fetched
        d -= timedelta(days=1)
    if cache_dir:
        print(f"  {cached} gün önbellekten, {calls} gün Massive'dan", flush=True)
    if len(days) < need:
        raise ApiError(f"{need} işlem günü bulunamadı (bulunan: {len(days)}).")
    days.reverse()
    return days


# ---------------------------------------------------------------- bölünmeler
def api_get(path: str, api_key: str, timeout: int = 90) -> dict:
    """Massive'a GET isteği; 429'da bir kez bekleyip tekrar dener."""
    req = urllib.request.Request(API_BASE + path, headers={
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "gap-tarayici/1.0",
    })
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as err:
            if err.code == 429 and attempt == 0:
                time.sleep(65)
                continue
            raise ApiError(f"{path.split('?')[0]} için HTTP {err.code}")
        except urllib.error.URLError as err:
            if attempt == 0:
                time.sleep(10)
                continue
            raise ApiError(f"{path.split('?')[0]} için bağlantı hatası: {err.reason}")
    raise ApiError(f"{path.split('?')[0]} isteği başarısız.")


def fetch_splits(api_key: str, since: date, until: date) -> list[dict]:
    q = (f"?execution_date.gte={since.isoformat()}&execution_date.lte={until.isoformat()}"
         "&limit=1000&sort=execution_date")
    return api_get(SPLITS_PATH + q, api_key).get("results") or []


def fetch_ticker_range(api_key: str, ticker: str, start: date, end: date) -> dict:
    """Tek hissenin günlük fiyatları (bölünmeye göre düzeltilmiş): {tarih: bar}"""
    path = RANGE_PATH.format(ticker=urllib.parse.quote(ticker, safe=""),
                             start=start.isoformat(), end=end.isoformat())
    data = api_get(path + "?adjusted=true&sort=asc&limit=5000", api_key)
    out = {}
    for r in data.get("results") or []:
        try:
            d = datetime.fromtimestamp(r["t"] / 1000, NEW_YORK).date()
            out[d] = {k: float(r[k]) for k in ("o", "h", "l", "c", "v")}
        except (KeyError, TypeError, ValueError):
            continue
    return out


def apply_splits(days, fetched_on: dict, api_key: str, today: date, cache_dir: str | None,
                 sleep=time.sleep, get_splits=fetch_splits, get_range=fetch_ticker_range) -> int:
    """
    Önbellekteki eski fiyatlar, sonradan bölünen hisselerde yanlış ölçekte kalır.
    Bölünme listesini çeker; etkilenen her hisseyi baştan (düzeltilmiş) çekip
    bellekteki ve önbellekteki fiyatlarını değiştirir. Düzeltilen hisse sayısını döndürür.
    """
    if not days:
        return 0
    wait = 60.0 / max(REQUESTS_PER_MIN, 1) + 0.5
    start, end = days[0][0], days[-1][0]
    done_path = os.path.join(cache_dir, "splits_done.json") if cache_dir else None
    done = set()
    if done_path:
        try:
            with open(done_path, encoding="utf-8") as fh:
                done = set(json.load(fh))
        except (FileNotFoundError, ValueError, OSError):
            done = set()
    sleep(wait)
    try:
        splits = get_splits(api_key, start, today)
    except ApiError as err:
        print(f"  UYARI: bölünme listesi alınamadı ({err}); bu taramada düzeltme yapılmadı", flush=True)
        return 0
    by_date = dict(days)
    rewrite: set[date] = set()
    fixed = 0
    seen_ids = set()
    for sp in splits:
        t = sp.get("ticker")
        try:
            e = date.fromisoformat(sp["execution_date"])
        except (KeyError, TypeError, ValueError):
            continue
        sid = str(sp.get("id") or f"{t}-{e.isoformat()}")
        seen_ids.add(sid)
        if not t or sid in done:
            continue
        affected = [d for d, bars in days
                    if d < e and t in bars and fetched_on.get(d, today) <= e]
        if not affected:
            done.add(sid)
            continue
        sleep(wait)
        try:
            rng = get_range(api_key, t, start, end)
        except ApiError as err:
            print(f"  UYARI: {t} bölünme düzeltmesi yapılamadı ({err})", flush=True)
            continue
        for d, bar in rng.items():
            if d in by_date and t in by_date[d]:
                by_date[d][t] = bar
                rewrite.add(d)
        done.add(sid)
        fixed += 1
        print(f"  {t}: {e} bölünmesi için fiyatlar düzeltildi", flush=True)
    if cache_dir:
        for d in sorted(rewrite):
            write_cached_day(cache_dir, d, by_date[d], fetched_on.get(d, today))
        os.makedirs(cache_dir, exist_ok=True)
        with open(done_path, "w", encoding="utf-8") as fh:
            json.dump(sorted(done & seen_ids), fh)
    return fixed


# ---------------------------------------------------------------- piyasa değeri
SHARES_FILE = os.path.join(HERE, "data", "shares.json")
SHARES_MAX_AGE_DAYS = 60        # hisse sayısı bu kadar günden eskiyse yeniden sorgulanır
STOCK_TYPES = {"CS", "ADRC", "OS", "NYRS", "GDR"}   # piyasa değeri anlamlı olan türler
LOOKUP_MINUTES = 12             # normal taramada sorgulara ayrılan süre (dakika)
BOOTSTRAP_MINUTES = 170         # önbellek neredeyse boşken (ilk doldurma) ayrılan süre
BOOTSTRAP_BELOW = 300           # önbellekte bundan az hisse varsa ilk doldurma sayılır


def fetch_overview(ticker: str, api_key: str) -> dict:
    """Hissenin türü ve dolaşımdaki hisse sayısı. Bulunamazsa {'type': None, 's': 0}."""
    url = API_BASE + OVERVIEW_PATH.format(ticker=urllib.parse.quote(ticker, safe=""))
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "gap-tarayici/1.0",
    })
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                r = json.load(resp).get("results")
            if not isinstance(r, dict):
                r = {}
            shares = (r.get("share_class_shares_outstanding")
                      or r.get("weighted_shares_outstanding") or 0)
            return {"type": r.get("type"), "s": float(shares)}
        except urllib.error.HTTPError as err:
            if err.code == 429 and attempt == 0:
                time.sleep(65)
                continue
            if err.code == 404:
                return {"type": None, "s": 0.0}
            raise ApiError(f"{ticker} bilgisi alınamadı (HTTP {err.code})")
        except urllib.error.URLError as err:
            if attempt == 0:
                time.sleep(10)
                continue
            raise ApiError(f"{ticker} için bağlantı hatası: {err.reason}")
    raise ApiError(f"{ticker} bilgisi alınamadı.")


def load_shares(path: str = SHARES_FILE) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh).get("t", {})
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as err:
        print(f"  UYARI: {path} okunamadı ({err}), boş başlanıyor", flush=True)
        return {}


def save_shares(cache: dict, path: str = SHARES_FILE) -> None:
    """Her hisse ayrı satırda: git'te değişiklikler okunaklı kalır."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    lines = [f"{json.dumps(t)}:{json.dumps(cache[t], separators=(',', ':'))}"
             for t in sorted(cache)]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write('{"t":{\n' + ",\n".join(lines) + "\n}}\n")
    os.replace(tmp, path)


def is_fresh(entry: dict, today: date) -> bool:
    try:
        return date.fromisoformat(entry["d"]) >= today - timedelta(days=SHARES_MAX_AGE_DAYS)
    except (KeyError, TypeError, ValueError):
        return False


def plan_lookups(cache: dict, today: date, groups) -> list[str]:
    """
    groups: öncelik sırasıyla hisse listeleri. Önce hiç sorgulanmamışlar
    (grup sırasıyla), sonra bilgisi eskimiş olanlar.
    """
    seen, missing, stale = set(), [], []
    for group in groups:
        for t in group:
            if t in seen:
                continue
            seen.add(t)
            entry = cache.get(t)
            if entry is None:
                missing.append(t)
            elif not is_fresh(entry, today):
                stale.append(t)
    return missing + stale


def run_lookups(order: list[str], cache: dict, api_key: str, today: date,
                minutes: float, fetch=fetch_overview, sleep=time.sleep,
                clock=time.monotonic) -> int:
    """Süre dolana kadar sırayla sorgular, sonucu önbelleğe yazar. Sorgu sayısını döndürür."""
    wait = 60.0 / max(REQUESTS_PER_MIN, 1) + 0.5
    deadline = clock() + minutes * 60
    done = 0
    for t in order:
        if clock() + wait > deadline:
            break
        sleep(wait)
        try:
            info = fetch(t, api_key)
        except ApiError as err:
            print(f"  UYARI: {err}; bu taramadaki sorgular durduruldu", flush=True)
            break
        cache[t] = {"s": info["s"], "type": info["type"], "d": today.isoformat()}
        done += 1
        if done % 50 == 0:
            print(f"  {done} hisse sorgulandı...", flush=True)
    return done


def market_caps(cache: dict, last_bars: dict) -> dict[str, float]:
    """Hisse sayısı × son kapanış; ETF, varant vb. ve hisse sayısı bilinmeyenler hariç."""
    caps = {}
    for t, bar in last_bars.items():
        entry = cache.get(t)
        if entry and entry.get("type") in STOCK_TYPES and entry.get("s"):
            caps[t] = entry["s"] * bar["c"]
    return caps


def lookup_groups(gaps: list[dict], para: list[dict],
                  bo: list[dict] | None = None) -> list[list[str]]:
    """Sorgu önceliği: sayfaların varsayılan filtrelerinden geçen adaylar önce."""
    def ok(r, min_av):
        return r.get("adr") is not None and r["adr"] > 3.5 and (r.get("av") or 0) >= min_av and r["c"] >= 1
    para_sorted = sorted(para, key=lambda r: abs(r["chg"]), reverse=True)
    bo = bo or []
    return [
        [r["t"] for r in para_sorted if ok(r, 200_000)],
        [r["t"] for r in bo if ok(r, 200_000) and r["leg"] >= 20 and r["pb"] >= -25],
        [r["t"] for r in gaps if ok(r, 500_000)],
        [r["t"] for r in para_sorted],
        [r["t"] for r in bo],
        [r["t"] for r in gaps if ok(r, 200_000)],
        [r["t"] for r in gaps],
    ]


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


def find_gaps(days, market_caps: dict | None = None, known: set | None = None,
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
                "mq": int(known is not None and ticker not in known),  # 1 = henüz sorgulanmadı
                "fill": round(ratio * 100, 1),
                "st": status_of(ratio),
                "last": round(last["c"], 4),     # en son kapanış
                "since": pct(last["c"], b["c"]), # gap günü kapanışından bu yana, %
            })
    gaps.sort(key=lambda g: (g["d"], abs(g["gap"])), reverse=True)
    return gaps


def build_output(days, market_caps: dict | None = None, mcap_source: str | None = None,
                 generated_at: datetime | None = None, sample: bool = False,
                 known: set | None = None) -> dict:
    generated_at = generated_at or datetime.now(timezone.utc)
    gaps = find_gaps(days, market_caps, known)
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
        "mcap_pending": len({g["t"] for g in gaps if g["mq"]}),
        "count_up": sum(1 for g in gaps if g["dir"] == "up"),
        "count_down": sum(1 for g in gaps if g["dir"] == "down"),
        "gaps": gaps,
    }


# ---------------------------------------------------------------- parabolik hareket
def parabolic_row(days, ticker: str, cap: float | None, pending: bool = False):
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
        "mq": int(pending),               # 1 = piyasa değeri henüz sorgulanmadı
        "sp": [round(x, 4) for x in closes[-10:]],  # son 10 kapanış (küçük grafik)
    }


def find_parabolic(days, market_caps: dict | None = None,
                   known: set | None = None) -> list[dict]:
    caps = market_caps or {}
    rows = [r for t in days[-1][1]
            if (r := parabolic_row(days, t, caps.get(t),
                                   known is not None and t not in known)) is not None]
    rows.sort(key=lambda r: (r["score"], abs(r["chg"])), reverse=True)
    return rows


def build_parabolic_output(days, market_caps: dict | None = None,
                           mcap_source: str | None = None,
                           generated_at: datetime | None = None,
                           sample: bool = False, known: set | None = None) -> dict:
    generated_at = generated_at or datetime.now(timezone.utc)
    rows = find_parabolic(days, market_caps, known)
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
        "mcap_pending": sum(1 for r in rows if r["mq"]),
        "count_short": sum(1 for r in rows if r["side"] == "short"),
        "count_long": sum(1 for r in rows if r["side"] == "long"),
        "rows": rows,
    }


# ---------------------------------------------------------------- breakout (Qullamaggie)
def sma(xs: list[float], n: int) -> float:
    return sum(xs[-n:]) / n


def breakout_row(days, ticker: str, cap: float | None, pending: bool = False):
    """3 ayda yükselmiş ve şimdi sıkışan hisse satırı; aday değilse None."""
    if ticker not in days[-1][1]:
        return None
    seq = [d[1][ticker] for d in days[-BO_LOOKBACK:] if ticker in d[1]]
    if len(seq) < BO_MIN_BARS:
        return None
    last = seq[-1]
    if last["c"] < MIN_PRICE:
        return None
    adr, avg_vol = ticker_stats(days, ticker)
    if not adr or avg_vol < BO_MIN_AVG_VOLUME:
        return None
    closes = [b["c"] for b in seq]
    highs = [b["h"] for b in seq]
    lows = [b["l"] for b in seq]
    vols = [b["v"] for b in seq]
    sma50 = sma(closes, 50)
    if last["c"] <= sma50:                 # 50 günlük ortalamanın altında alım yok
        return None
    i_hi = max(range(len(highs)), key=lambda i: (highs[i], i))   # 3 aylık zirve (en yenisi)
    hi = highs[i_hi]
    lo = min(lows[:i_hi + 1])              # zirveden önceki dip
    leg = pct(hi, lo)
    if leg < BO_MIN_LEG:
        return None
    pullback = pct(last["c"], hi)
    if pullback < -BO_MAX_PULLBACK:
        return None

    sma10, sma20 = sma(closes, 10), sma(closes, 20)
    sma10_prev, sma20_prev = sma(closes[:-5], 10), sma(closes[:-5], 20)
    d10, d20 = pct(last["c"], sma10), pct(last["c"], sma20)
    surf = min(abs(d10), abs(d20)) <= adr
    blocks = [min(lows[-5:]), min(lows[-10:-5]), min(lows[-15:-10])]
    higher_lows = blocks[0] > blocks[1] > blocks[2]
    pivot = max(highs[-10:])               # sıkışmanın tepesi = kırılım seviyesi
    rng10 = (pivot - min(lows[-10:])) / last["c"] * 100
    tight = rng10 / adr
    dry = (sum(vols[-5:]) / 5) / avg_vol
    rising = sma10 > sma10_prev and sma20 > sma20_prev
    checks = [surf, higher_lows, tight <= 3, dry < 0.8, rising]

    lo_s = min(closes)
    span = (max(max(closes), pivot) - lo_s) or 1
    return {
        "t": ticker,
        "leg": leg,                         # 3 ayda dipten zirveye, %
        "pb": pullback,                     # zirveden uzaklık, %
        "base": len(seq) - 1 - i_hi,        # zirveden bu yana gün (sıkışma süresi)
        "pivot": round(pivot, 4),           # son 10 günün en yükseği
        "tp": round(pct(pivot, last["c"]) / adr, 2),   # kırılıma uzaklık, ADR cinsinden
        "rng": round(rng10, 2),             # son 10 günün aralığı, %
        "tight": round(tight, 2),           # aralık / ADR
        "dry": round(dry, 2),               # son 5 gün hacmi / 20 günlük ort.
        "d10": d10, "d20": d20, "d50": pct(last["c"], sma50),
        "k": [int(x) for x in checks],
        "score": sum(checks),
        "c": round(last["c"], 4),
        "adr": adr,
        "av": avg_vol,
        "v": int(last["v"]),
        "mc": int(cap) if cap else None,
        "mq": int(pending),
        "sp": [round((x - lo_s) / span * 99) for x in closes],   # 3 aylık kapanış (0-99)
        "pv": round((pivot - lo_s) / span * 99),                  # kırılım seviyesi (0-99)
    }


def find_breakout(days, market_caps: dict | None = None, known: set | None = None) -> list[dict]:
    caps = market_caps or {}
    rows = [r for t in days[-1][1]
            if (r := breakout_row(days, t, caps.get(t),
                                  known is not None and t not in known)) is not None]
    rows.sort(key=lambda r: (-r["score"], r["tp"]))
    return rows


def build_breakout_output(days, market_caps: dict | None = None, mcap_source: str | None = None,
                          generated_at: datetime | None = None, sample: bool = False,
                          known: set | None = None) -> dict:
    generated_at = generated_at or datetime.now(timezone.utc)
    rows = find_breakout(days, market_caps, known)
    window = days[-BO_LOOKBACK:]
    return {
        "generated_at": generated_at.astimezone(timezone.utc)
                                    .isoformat(timespec="seconds")
                                    .replace("+00:00", "Z"),
        "sample": sample,
        "first_day": window[0][0].isoformat(),
        "last_day": days[-1][0].isoformat(),
        "lookback": BO_LOOKBACK,
        "tickers_scanned": len(days[-1][1]),
        "min_leg": BO_MIN_LEG,
        "max_pullback": BO_MAX_PULLBACK,
        "min_avg_volume": BO_MIN_AVG_VOLUME,
        "mcap_source": (mcap_source or "?") if market_caps else None,
        "mcap_pending": sum(1 for r in rows if r["mq"]),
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
    fetched_on: dict = {}
    try:
        days = collect_days(api_key, today_ny, cache_dir=BARS_DIR, fetched_on=fetched_on)
    except ApiError as err:
        print(f"HATA: {err}", file=sys.stderr)
        return 1
    fixed = apply_splits(days, fetched_on, api_key, today_ny, BARS_DIR)
    if fixed:
        print(f"  {fixed} hissenin fiyatları bölünme nedeniyle düzeltildi", flush=True)
    prune_cache(BARS_DIR, today_ny)
    cache = load_shares()
    order = plan_lookups(cache, today_ny, lookup_groups(find_gaps(days), find_parabolic(days),
                                                        find_breakout(days)))
    env_minutes = os.environ.get("LOOKUP_MINUTES", "").strip()
    if env_minutes:
        minutes = float(env_minutes)
    else:
        minutes = BOOTSTRAP_MINUTES if len(cache) < BOOTSTRAP_BELOW else LOOKUP_MINUTES
    print(f"Piyasa değeri: önbellekte {len(cache)} hisse, {len(order)} hisse sorgu bekliyor, "
          f"en fazla {minutes:g} dakika ayrıldı", flush=True)
    done = run_lookups(order, cache, api_key, today_ny, minutes)
    save_shares(cache)
    print(f"  {done} hisse sorgulandı, {max(len(order) - done, 0)} hisse sonraki taramalara kaldı", flush=True)
    caps = market_caps(cache, days[-1][1])
    known = set(cache)
    result = build_output(days, caps, "Massive", known=known)
    write_outputs(result)
    para = build_parabolic_output(days, caps, "Massive", known=known)
    write_outputs(para, json_name="parabolic.json", js_name="parabolic.js", var="PARA_DATA")
    print(f"Parabolik: {para['count_short']} short adayı, {para['count_long']} long adayı")
    bo = build_breakout_output(days, caps, "Massive", known=known)
    write_outputs(bo, json_name="breakout.json", js_name="breakout.js", var="BO_DATA")
    print(f"Breakout: {len(bo['rows'])} aday (taban filtrelerle)")
    with_cap = sum(1 for g in result["gaps"] if g["mc"])
    print(f"Bitti: {result['count_up']} yukarı, {result['count_down']} aşağı full gap "
          f"({result['days'][0]} – {result['days'][-1]}, "
          f"{result['tickers_scanned']} hisse tarandı, "
          f"{with_cap} gap'te piyasa değeri var, {result['mcap_pending']} hisse sorgu bekliyor)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

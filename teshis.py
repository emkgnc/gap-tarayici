"""Geçici teşhis: piyasa değeri kaynakları GitHub Actions'tan çalışıyor mu? (anahtar yazdırılmaz)"""
import gzip, json, os, time, urllib.error, urllib.request

def get(url, headers, timeout=25):
    t = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
            body = r.read()
            if (r.headers.get("Content-Encoding") or "") == "gzip":
                body = gzip.decompress(body)
            return r.status, body, round(time.time() - t, 1)
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:400], round(time.time() - t, 1)
    except Exception as e:
        return "ERR", str(e).encode(), round(time.time() - t, 1)

UA = "gap-tarayici emkgnc@users.noreply.github.com"
for name, hdr in [
    ("SEC tickers, UA+gzip", {"User-Agent": UA, "Accept-Encoding": "gzip, deflate"}),
    ("SEC tickers, sadece UA", {"User-Agent": UA}),
]:
    st, body, sec = get("https://www.sec.gov/files/company_tickers.json", hdr)
    print(f"{name}: {st} {sec}s {len(body)}B :: {body[:160]!r}")
    time.sleep(0.5)
st, body, sec = get("https://data.sec.gov/api/xbrl/frames/dei/EntityCommonStockSharesOutstanding/shares/CY2026Q3I.json",
                    {"User-Agent": UA, "Accept-Encoding": "gzip, deflate"})
print(f"SEC frames Q3: {st} {sec}s {len(body)}B :: {body[:160]!r}")
if st == 200:
    d = json.loads(body); print("  frames kayıt:", len(d.get("data", [])), d.get("data", [{}])[0])
time.sleep(0.5)
st, body, sec = get("https://data.sec.gov/api/xbrl/frames/dei/EntityCommonStockSharesOutstanding/shares/CY2026Q4I.json",
                    {"User-Agent": UA, "Accept-Encoding": "gzip, deflate"})
print(f"SEC frames Q4: {st} {sec}s {len(body)}B")
if st == 200:
    print("  frames kayıt:", len(json.loads(body).get("data", [])))

key = os.environ.get("MASSIVE_API_KEY", "")
H = {"Authorization": f"Bearer {key}", "User-Agent": "gap-tarayici/1.0"}
st, body, sec = get("https://api.massive.com/v3/reference/tickers/AAPL", H)
print(f"Massive ticker overview AAPL: {st} {sec}s")
if st == 200:
    r = json.loads(body).get("results", {})
    print("  alanlar:", sorted(r)[:40]); print("  market_cap:", r.get("market_cap"), "cik:", r.get("cik"), "shares:", r.get("share_class_shares_outstanding"), r.get("weighted_shares_outstanding"))
else:
    print("  ", body[:300])
time.sleep(13)
st, body, sec = get("https://api.massive.com/v3/reference/tickers?market=stocks&active=true&limit=1000", H)
print(f"Massive all tickers: {st} {sec}s")
if st == 200:
    d = json.loads(body); res = d.get("results", [])
    print("  adet:", len(res), "next_url var:", bool(d.get("next_url")))
    print("  örnek:", res[:2])
    from collections import Counter
    print("  tipler:", Counter(x.get("type") for x in res).most_common(12))
    print("  cik olan:", sum(1 for x in res if x.get("cik")))
else:
    print("  ", body[:300])

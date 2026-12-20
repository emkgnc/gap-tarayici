"""scan_gaps.py için testler. Çalıştır: python3 -m unittest -v test_scan_gaps.py"""

import json
import os
import tempfile
import threading
import unittest
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer

import scan_gaps as sg


def bar(o, h, l, c, v=1_000_000):
    return {"o": o, "h": h, "l": l, "c": c, "v": v}


def six_days(per_day):
    """per_day: 6 sözlükten oluşan liste -> [(tarih, bars), ...]"""
    dates = [date(2026, 12, d) for d in (11, 14, 15, 16, 17, 18)]
    return list(zip(dates, per_day))


FLAT = bar(10, 10, 9, 9.5)


class FullGapTests(unittest.TestCase):
    def test_gap_up_detected(self):
        days = six_days([{"AAA": FLAT}] * 4 + [
            {"AAA": bar(9.6, 10.0, 9.0, 9.8)},
            {"AAA": bar(11.0, 11.5, 10.5, 11.2)},
        ])
        gaps = sg.find_gaps(days)
        self.assertEqual(len(gaps), 1)
        g = gaps[0]
        self.assertEqual((g["t"], g["dir"], g["d"], g["ago"]), ("AAA", "up", "2026-12-18", 0))
        self.assertEqual(g["gap"], 5.0)            # 10.5 / 10.0 - 1
        self.assertEqual(g["og"], 12.24)           # 11.0 / 9.8 - 1
        self.assertEqual((g["zl"], g["zh"]), (10.0, 10.5))
        self.assertEqual(g["st"], "open")          # sonrası yok

    def test_open_gap_but_low_enters_previous_range_is_not_full_gap(self):
        days = six_days([{"AAA": FLAT}] * 5 + [{"AAA": bar(11.0, 11.5, 9.9, 11.2)}])
        self.assertEqual(sg.find_gaps(days), [])

    def test_touching_previous_high_is_not_full_gap(self):
        days = six_days([{"AAA": FLAT}] * 5 + [{"AAA": bar(10.5, 11, 10.0, 10.8)}])
        self.assertEqual(sg.find_gaps(days), [])

    def test_gap_down_detected(self):
        days = six_days([{"BBB": bar(21, 22, 20, 21)}] * 5 + [{"BBB": bar(18.5, 19, 18, 18.2)}])
        g = sg.find_gaps(days)[0]
        self.assertEqual((g["dir"], g["gap"]), ("down", -5.0))   # 19 / 20 - 1
        self.assertEqual((g["zl"], g["zh"]), (19.0, 20.0))

    def test_filters(self):
        cheap = six_days([{"X": bar(0.5, 0.5, 0.4, 0.45)}] * 5 + [{"X": bar(0.9, 0.95, 0.85, 0.9)}])
        thin = six_days([{"Y": FLAT}] * 5 + [{"Y": bar(11, 11.5, 10.5, 11, v=40_000)}])
        self.assertEqual(sg.find_gaps(cheap), [])
        self.assertEqual(sg.find_gaps(thin), [])

    def test_missing_previous_day_skipped(self):
        days = six_days([{"Z": FLAT}] * 4 + [{}, {"Z": bar(11, 11.5, 10.5, 11)}])
        self.assertEqual(sg.find_gaps(days), [])


class FillTests(unittest.TestCase):
    def gap_then(self, *after):
        # gap 2. günde (ago=3): önceki yüksek 10.0, gap günü düşüğü 10.5
        days = six_days([{"A": FLAT}, {"A": bar(11, 11.5, 10.5, 11)}] + [{"A": a} for a in after])
        return sg.find_gaps(days)[0]

    def test_still_open(self):
        g = self.gap_then(bar(11, 12, 10.6, 11.8), bar(12, 12.5, 11.5, 12), bar(12, 13, 11.9, 12.9), bar(13, 13.2, 12.5, 13))
        self.assertEqual((g["st"], g["fill"], g["ago"]), ("open", 0.0, 4))
        self.assertEqual(g["last"], 13)
        self.assertEqual(g["since"], 18.18)   # 13 / 11 - 1

    def test_partial(self):
        g = self.gap_then(bar(11, 11.2, 10.4, 10.9), FLAT_UP, FLAT_UP, FLAT_UP)
        self.assertEqual((g["st"], g["fill"]), ("partial", 20.0))  # (10.5-10.4)/0.5

    def test_filled(self):
        g = self.gap_then(FLAT_UP, bar(10.8, 10.9, 9.9, 10.0), FLAT_UP, FLAT_UP)
        self.assertEqual((g["st"], g["fill"]), ("filled", 100.0))

    def test_down_gap_partial(self):
        r = sg.fill_ratio("down", 19.0, 20.0, [bar(19, 19.5, 18.8, 19.2)])
        self.assertAlmostEqual(r, 0.5)


FLAT_UP = bar(11, 11.4, 10.8, 11)


def many_days(n, per_day):
    """n işlem günü: per_day(i) -> {hisse: bar}"""
    out, d = [], date(2026, 11, 2)
    while len(out) < n:
        if d.weekday() < 5:
            out.append((d, per_day(len(out))))
        d = date.fromordinal(d.toordinal() + 1)
    return out


class StatsTests(unittest.TestCase):
    def test_adr_and_avg_volume(self):
        days = many_days(25, lambda i: {"A": bar(10.2, 10.5, 10.0, 10.3, v=200_000 if i < 5 else 1_000_000)})
        adr, av = sg.ticker_stats(days, "A")
        self.assertEqual(adr, 5.0)          # 10.5 / 10.0 = 1.05 -> %5
        self.assertEqual(av, 1_000_000)     # sadece son 20 gün

    def test_too_few_bars(self):
        days = many_days(20, lambda i: {"A": FLAT} if i >= 12 else {})
        self.assertEqual(sg.ticker_stats(days, "A"), (None, None))

    def test_gap_row_has_adr_avgvol_mcap_and_window(self):
        def day(i):
            b = {"A": bar(10, 10.4, 10.0, 10.2, v=800_000), "LOW": bar(10, 10.4, 10.0, 10.2, v=60_000)}
            if i == 3:     # pencerenin dışında kalan eski gap
                b["A"] = bar(12, 12.4, 12.0, 12.2, v=800_000)
            if i == 21:    # son günde ikisi de yukarı gap yapıyor
                b = {"A": bar(11, 11.5, 10.9, 11.2, v=3_000_000), "LOW": bar(11, 11.5, 10.9, 11.2, v=90_000)}
            return b
        days = many_days(22, day)
        gaps = sg.find_gaps(days, {"A": 7.5e8})
        self.assertEqual([g["t"] for g in gaps], ["A"])     # LOW ort. hacim < 100 bin
        g = gaps[0]
        self.assertEqual(g["d"], days[-1][0].isoformat())
        self.assertEqual(g["mc"], 750_000_000)
        self.assertEqual(g["av"], int((19 * 800_000 + 3_000_000) / 20))
        self.assertAlmostEqual(g["adr"], round(((18 * 1.04 + 12.4 / 12.0 + 11.5 / 10.9) / 20 - 1) * 100, 2))  # 3. gün de son 20 günün içinde
        res = sg.build_output(days, {"A": 7.5e8})
        self.assertEqual(len(res["days"]), 5)
        self.assertEqual((res["mcap_source"], res["mcap_count"]), ("Nasdaq", 1))
        self.assertIsNone(sg.build_output(days, None)["mcap_source"])
        self.assertIsNone(sg.find_gaps(days)[0]["mc"])

    def test_parse_money(self):
        self.assertEqual(sg.parse_money("1,234,567.50"), 1234567.5)
        self.assertEqual(sg.parse_money("$2.5"), 2.5)
        self.assertEqual(sg.parse_money(3000), 3000.0)
        for v in ("", "0.00", None, "NA"):
            self.assertIsNone(sg.parse_money(v))


class Fetcher:
    """Sahte API: tarih -> satırlar, ya da istisna."""
    def __init__(self, table):
        self.table, self.calls = table, []

    def __call__(self, d, key):
        self.calls.append(d)
        v = self.table.get(d, [])
        if isinstance(v, Exception):
            raise v
        return v


def rows(ticker="AAA", c=10.0):
    return [{"T": ticker, "o": c, "h": c + 0.5, "l": c - 0.5, "c": c, "v": 1e6}]


class CollectDaysTests(unittest.TestCase):
    def test_skips_weekend_and_holiday(self):
        # 29 Aralık 2026 Salı. 25 Aralık tatil (boş), 26-27 hafta sonu.
        table = {date(2026, 12, d): rows() for d in (28, 24, 23, 22, 21, 18)}
        table[date(2026, 12, 25)] = []
        f = Fetcher(table)
        sleeps = []
        days = sg.collect_days("k", date(2026, 12, 29), fetch=f, sleep=sleeps.append, need=6)
        self.assertEqual([d.day for d, _ in days], [18, 21, 22, 23, 24, 28])
        self.assertTrue(all(d.weekday() < 5 for d in f.calls))
        self.assertEqual(len(f.calls), 7)
        self.assertEqual(len(sleeps), 6)
        self.assertGreaterEqual(sleeps[0], 12)   # dakikada 5 istek

    def test_newest_day_403_is_skipped(self):
        table = {date(2026, 12, d): rows() for d in (17, 16, 15, 14, 11, 10)}
        table[date(2026, 12, 18)] = sg.NotAvailableYet("x")
        days = sg.collect_days("k", date(2026, 12, 19), fetch=Fetcher(table), sleep=lambda s: None, need=6)
        self.assertEqual(days[-1][0], date(2026, 12, 17))

    def test_403_on_older_day_fails(self):
        table = {date(2026, 12, 18): rows(), date(2026, 12, 17): sg.NotAvailableYet("x")}
        with self.assertRaises(sg.ApiError):
            sg.collect_days("k", date(2026, 12, 19), fetch=Fetcher(table), sleep=lambda s: None, need=6)

    def test_default_needs_20_trading_days(self):
        table = {}
        d = date(2026, 12, 18)
        while len(table) < 20:
            if d.weekday() < 5:
                table[d] = rows()
            d = date.fromordinal(d.toordinal() - 1)
        days = sg.collect_days("k", date(2026, 12, 19), fetch=Fetcher(table), sleep=lambda s: None)
        self.assertEqual(len(days), 20)
        self.assertEqual(days[-1][0], date(2026, 12, 18))

    def test_not_enough_days(self):
        with self.assertRaises(sg.ApiError):
            sg.collect_days("k", date(2026, 12, 19), fetch=Fetcher({}), sleep=lambda s: None)

    def test_index_bars_drops_bad_rows(self):
        bars = sg.index_bars([
            {"T": "OK", "o": 1, "h": 2, "l": 1, "c": 1.5, "v": 10},
            {"T": "NOV", "o": 1, "h": 2, "l": 1, "c": 1.5},            # hacim yok
            {"T": "BAD", "o": 1, "h": 1, "l": 2, "c": 1.5, "v": 10},   # h < l
            {"T": "OTC", "o": 1, "h": 2, "l": 1, "c": 1.5, "v": 10, "otc": True},
        ])
        self.assertEqual(list(bars), ["OK"])


class OutputTests(unittest.TestCase):
    def test_build_and_write(self):
        days = six_days([{"AAA": FLAT}] * 5 + [{"AAA": bar(11, 11.5, 10.5, 11)}])
        res = sg.build_output(days)
        self.assertEqual(res["days"][0], "2026-12-14")
        self.assertEqual(res["reference_day"], "2026-12-11")
        self.assertEqual((res["count_up"], res["count_down"]), (1, 0))
        with tempfile.TemporaryDirectory() as tmp:
            sg.write_outputs(res, tmp)
            with open(os.path.join(tmp, "data.js"), encoding="utf-8") as fh:
                js = fh.read()
            self.assertTrue(js.startswith("window.GAP_DATA="))
            self.assertEqual(json.loads(js[len("window.GAP_DATA="):].rstrip().rstrip(";")), res)
            with open(os.path.join(tmp, "gaps.json"), encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), res)


class HttpTests(unittest.TestCase):
    """fetch_grouped'ı yerel sahte sunucuya karşı dener."""

    @classmethod
    def setUpClass(cls):
        os.environ["no_proxy"] = os.environ["NO_PROXY"] = "127.0.0.1,localhost"
        seen = cls.seen = []

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                code, body = 200, {"status": "OK", "results": rows("ZZZ")}
                if "2026-12-01" in self.path:
                    code, body = 401, {"status": "ERROR"}
                if "2026-12-02" in self.path:
                    code, body = 403, {"status": "NOT_AUTHORIZED"}
                if "2026-12-03" in self.path:
                    body = {"status": "OK", "resultsCount": 0}
                if self.path.startswith("/nasdaq-rows"):
                    body = {"data": {"rows": [
                        {"symbol": "AAPL", "marketCap": "3,500,000,000,000.00"},
                        {"symbol": "BRK/B", "marketCap": "1000000000000"},
                        {"symbol": "ABR^D", "marketCap": "500000000"},
                        {"symbol": "NOCAP", "marketCap": ""},
                        {"symbol": "ZERO", "marketCap": "0.00"}]}}
                if self.path.startswith("/nasdaq-table"):
                    body = {"data": {"table": {"rows": [{"symbol": "MSFT ", "marketCap": "3,000,000,000,000"}]}}}
                if self.path.startswith("/nasdaq-broken"):
                    code, body = 500, {"error": "x"}
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        cls.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.old_base = sg.API_BASE
        sg.API_BASE = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        sg.API_BASE = cls.old_base
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_ok_sends_key_in_header(self):
        res = sg.fetch_grouped(date(2026, 12, 18), "secret")
        self.assertEqual(res[0]["T"], "ZZZ")
        path, auth = self.seen[-1]
        self.assertIn("/v2/aggs/grouped/locale/us/market/stocks/2026-12-18", path)
        self.assertIn("adjusted=true", path)
        self.assertNotIn("secret", path)
        self.assertEqual(auth, "Bearer secret")

    def test_market_caps(self):
        base = sg.API_BASE
        caps = sg.fetch_market_caps(base + "/nasdaq-rows")
        self.assertEqual(caps, {"AAPL": 3.5e12, "BRK.B": 1e12})
        self.assertEqual(sg.fetch_market_caps(base + "/nasdaq-table"), {"MSFT": 3e12})
        real_sleep, sg.time.sleep = sg.time.sleep, lambda s: None
        try:
            self.assertIsNone(sg.fetch_market_caps(base + "/nasdaq-broken"))
        finally:
            sg.time.sleep = real_sleep

    def test_errors(self):
        with self.assertRaises(sg.ApiError):
            sg.fetch_grouped(date(2026, 12, 1), "k")
        with self.assertRaises(sg.NotAvailableYet):
            sg.fetch_grouped(date(2026, 12, 2), "k")
        self.assertEqual(sg.fetch_grouped(date(2026, 12, 3), "k"), [])


if __name__ == "__main__":
    unittest.main()

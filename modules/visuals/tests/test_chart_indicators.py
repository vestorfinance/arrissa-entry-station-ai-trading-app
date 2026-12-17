"""Charts that carry indicators.

The chart draws shapes, not indicators: the Indicators module (paid, and not in
this tree) says which shape each one is. So these tests hand the chart shapes
directly, and stand in for that module with a stub, the way core reaches it:
through the registry, and only when it is installed.
"""
import sys
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "backend"))

import charts  # noqa: E402


def candles(n=80, start=100.0):
    out, p = [], start
    for i in range(n):
        o, c = p, p + (0.6 if i % 5 else -1.1)
        out.append({"time": f"2026-12-0{1 + i // 24}T{i % 24:02d}:00:00Z", "open": o,
                    "high": max(o, c) + 0.4, "low": min(o, c) - 0.4, "close": c, "volume": 10 + i})
        p = c
    return out


def layers(n):
    line = [None] * 5 + [100 + i * 0.4 for i in range(n - 5)]
    return {
        "overlays": [
            {"kind": "line", "label": "ema_20", "values": line},
            {"kind": "band", "label": "bb_20_2.0", "upper": [v and v + 3 for v in line],
             "lower": [v and v - 3 for v in line], "middle": line},
            {"kind": "cloud", "label": "ichimoku cloud", "a": [v and v - 1 for v in line],
             "b": [v and v - 2 for v in line]},
            {"kind": "dots", "label": "sar", "values": [v and v - 4 for v in line]},
            {"kind": "trend", "label": "supertrend", "values": [v and v - 5 for v in line],
             "direction": [None] * 5 + [1 if i < 40 else -1 for i in range(n - 5)]},
            {"kind": "markers", "label": "fractals", "up": [None] * (n - 3) + [140, None, None],
             "down": [None] * n},
            {"kind": "steps", "label": "pivots", "levels": {"pp": [120.0] * n, "r9": [9999.0] * n}},
        ],
        "panes": [
            {"title": "rsi_14", "levels": [70, 30],
             "layers": [{"kind": "line", "label": "rsi_14", "values": [50 + (i % 9) for i in range(n)]}]},
            {"title": "macd_12_26_9", "levels": [0],
             "layers": [{"kind": "hist", "label": "macd_12_26_9.histogram", "color_by": "sign",
                         "values": [(-1) ** i * 0.5 for i in range(n)]},
                        {"kind": "line", "label": "macd_12_26_9.main", "values": [0.1] * n,
                         "color": "#3b82f6"}]},
        ],
    }


class Drawing(unittest.TestCase):
    def test_every_shape_is_drawn(self):
        c = candles()
        lay = layers(len(c))
        total = charts.chart_height(560, lay)
        self.assertEqual(total, 560 + 2 * charts.PANE_H)
        html = charts.candles_html(c, symbol="XAUUSD", timeframe="H1", height=total, layers=lay)
        for bit in ("ema_20 ", "bb_20_2.0", "ichimoku cloud", "<circle", "<polygon", ">PP<",
                    "rsi_14", "macd_12_26_9", "main 0.1<", "70.00", "30.00"):
            self.assertIn(bit, html, bit)
        self.assertNotIn(">R9<", html)          # a level far off the scale is not drawn
        # the legend carries the newest value of a line
        dp = charts._dp(c[-1]["close"])
        self.assertIn(f"ema_20 {charts._num(lay['overlays'][0]['values'][-1], dp)}", html)

    def test_panes_are_capped_and_plain_charts_unchanged(self):
        lay = {"panes": [{"title": f"p{i}", "layers": []} for i in range(9)]}
        self.assertEqual(charts.chart_height(560, lay), 560 + charts.MAX_PANES * charts.PANE_H)
        self.assertEqual(charts.chart_height(560, None), 560)
        plain = charts.candles_html(candles(), symbol="EURUSD", timeframe="M15")
        self.assertNotIn("<polygon", plain)

    def test_a_line_wears_no_colour_already_taken(self):
        lay = {"overlays": [{"kind": "line", "label": "kijun", "values": [1.0], "color": charts.PALETTE[0]},
                            {"kind": "dots", "label": "sar", "values": [1.0]}]}
        charts.candles_html(candles(10), height=600, layers=lay)
        ov = [dict(o) for o in lay["overlays"]]
        charts._colour(ov, taken=[charts.PALETTE[0]])
        self.assertNotEqual(ov[1]["color"], charts.PALETTE[0])


class ThroughTheRegistry(unittest.TestCase):
    """make_chart asks the registry for the Indicators module; it never imports it."""

    def setUp(self):
        import module as m
        self.m = m
        self.saved = {}
        self._orig = (m._save, m._candles, m.render.html_to_png, m._indicators)
        m._save = lambda uid, png, **kw: {"id": "1", "url": "/api/v1/visuals/1.png", **kw}
        m._candles = lambda *a, **k: (candles(), "XAUUSD")
        m.render.html_to_png = lambda html, **kw: (self.saved.update(html=html, **kw) or b"png")

    def tearDown(self):
        m = self.m
        m._save, m._candles, m.render.html_to_png, m._indicators = self._orig

    def test_without_the_module_it_says_so(self):
        self.m._indicators = lambda: None
        out = self.m.make_chart("u", symbol="XAUUSD", timeframe="H1", indicators="rsi 14")
        self.assertIn("not installed", out["indicators_note"])
        self.assertEqual(self.saved["height"], 560)

    def test_with_the_module_it_draws_them(self):
        seen = {}
        c = candles()

        def for_chart(symbol, timeframe, indicators, **kw):
            seen.update(indicators=indicators, **kw)
            return {"symbol": symbol, "timeframe": timeframe, "candles": c, "layers": layers(len(c)),
                    "drawn": ["ema_20", "rsi_14"], "latest": {"rsi_14": 55.0}, "unknown": [],
                    "notes": []}

        stub = types.SimpleNamespace(for_chart=for_chart,
                                     wants=lambda p: any(k in ("rsi", "ema_1") for k in p))
        self.m._indicators = lambda: stub
        out = self.m.make_chart("u", symbol="XAUUSD", timeframe="H1",
                                params={"symbol": "XAUUSD", "tp": "1.2", "rsi": "14", "title": "x"})
        self.assertEqual(out["indicators"], ["ema_20", "rsi_14"])
        self.assertEqual(seen["params"], {"rsi": "14"})          # the chart's own keys stay its own
        self.assertEqual(self.saved["height"], 560 + 2 * charts.PANE_H)
        self.assertIn("rsi_14", self.saved["html"])
        # nothing that looks like an indicator: a plain chart, no module call
        seen.clear()
        self.m.make_chart("u", symbol="XAUUSD", params={"symbol": "XAUUSD", "tp": "1.2"})
        self.assertEqual(seen, {})


if __name__ == "__main__":
    unittest.main()

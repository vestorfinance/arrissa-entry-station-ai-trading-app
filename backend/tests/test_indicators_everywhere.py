"""
Indicators reach the rest of the system only where the module is installed.

The Indicators module is paid, so core cannot import it. It reaches the
market-data node, the Market Data API and the Autopilot through
registry.get("indicators") and registry tools. Installed, `rsi=14&ema_1=20` on
those calls computes; not installed, the same keys are named back instead of
doing nothing, and the Autopilot is never shown a tool it cannot call.

    cd backend && python -m unittest tests.test_indicators_everywhere
"""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import registry  # noqa: E402


class FakeIndicators:
    MARKET_FIELDS = "Indicators can ride on the candles."

    def __init__(self):
        self.calls = []

    @staticmethod
    def wants(p):
        return any(k in p for k in ("rsi", "ema_1", "indicators"))

    def for_market(self, params, **kw):
        self.calls.append((dict(params), kw))
        return {"symbol": kw.get("symbol"), "indicators": {"rsi_14": [55.0]}}


def _get(fake):
    return lambda name: fake if name == "indicators" else None


class MarketNode(unittest.TestCase):
    def test_indicator_keys_go_to_the_module(self):
        import analysis_agent as eng
        fake = FakeIndicators()
        with mock.patch.object(registry, "get", side_effect=_get(fake)):
            out = eng._n_market("", {"vars": {}}, {}, {"api_params": "symbol=XAUUSD&timeframe=H1&rsi=14"})
        self.assertEqual(out["indicators"], {"rsi_14": [55.0]})
        params, kw = fake.calls[0]
        self.assertEqual((params["rsi"], kw["symbol"], kw["timeframe"]), ("14", "XAUUSD", "H1"))

    def test_plain_candles_stay_plain(self):
        import analysis_agent as eng
        import market
        fake = FakeIndicators()
        with mock.patch.object(registry, "get", side_effect=_get(fake)), \
                mock.patch.object(market, "candles", return_value={"candles": []}) as c:
            eng._n_market("", {"vars": {}}, {}, {"api_params": "symbol=XAUUSD&timeframe=H1"})
        c.assert_called_once()
        self.assertEqual(fake.calls, [])

    def test_without_the_module_nothing_changes(self):
        import analysis_agent as eng
        import market
        with mock.patch.object(registry, "get", return_value=None), \
                mock.patch.object(market, "candles", return_value={"candles": []}) as c:
            eng._n_market("", {"vars": {}}, {}, {"api_params": "symbol=XAUUSD&rsi=14"})
        c.assert_called_once()


class MarketDataApi(unittest.TestCase):
    def _call(self, query, get):
        import trading_api
        import market
        req = types.SimpleNamespace(query_params=query)
        with mock.patch.object(trading_api, "api_user"), \
                mock.patch.object(registry, "get", side_effect=get), \
                mock.patch.object(market, "candles", return_value={"candles": []}):
            return trading_api.market_candles(req, api_key="k", symbol=query["symbol"],
                                              timeframe=query.get("timeframe", "M15"), count=100,
                                              price="bid", end=None, account=None)

    def test_installed(self):
        fake = FakeIndicators()
        out = self._call({"api_key": "k", "symbol": "EURUSD", "timeframe": "H1", "rsi": "14",
                          "ema_1": "20"}, _get(fake))
        self.assertIn("indicators", out)
        self.assertEqual(fake.calls[0][0], {"rsi": "14", "ema_1": "20"})

    def test_not_installed_names_the_keys(self):
        out = self._call({"api_key": "k", "symbol": "EURUSD", "rsi": "14"}, lambda n: None)
        self.assertEqual(out["ignored"]["params"], ["rsi"])
        self.assertIn("Indicators module", out["ignored"]["why"])

    def test_no_extra_keys_no_note(self):
        out = self._call({"api_key": "k", "symbol": "EURUSD", "pretend_date": "2026-12-10"},
                         lambda n: None)
        self.assertNotIn("ignored", out)


class Autopilot(unittest.TestCase):
    TOOL = {"name": "indicators", "description": "x",
            "input_schema": {"type": "object", "required": ["symbol"], "properties": {
                "symbol": {"type": "string", "description": "d"}, "timeframe": {"type": "string"},
                "indicators": {"type": "string"}, "count": {"type": "integer"},
                "candles": {"type": "integer"}}}}

    def _names(self, have):
        import autopilot
        with mock.patch.object(autopilot, "_all_tools", return_value=(have, [], {})):
            tools, _ = autopilot._turn_tools("u1")
        return {t["name"]: t for t in tools}

    def test_listed_only_when_installed(self):
        import agent
        base = {t["name"]: t for t in agent.TOOLS}
        self.assertNotIn("indicators", self._names(dict(base)))
        got = self._names({**base, "indicators": self.TOOL})
        lean = got["indicators"]["input_schema"]
        self.assertEqual(sorted(lean["properties"]), ["indicators", "symbol", "timeframe"])
        self.assertEqual(lean["required"], ["symbol"])


class Mcp(unittest.TestCase):
    def test_read_only_mcp_may_call_it(self):
        mcp = Path(__file__).resolve().parents[2] / "modules" / "mcp" / "backend" / "mcp.py"
        if not mcp.exists():
            self.skipTest("MCP module not in this tree")
        self.assertIn('"indicators"', mcp.read_text())


if __name__ == "__main__":
    unittest.main()

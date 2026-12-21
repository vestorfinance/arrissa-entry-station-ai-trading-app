"""
Majors and crosses on every broker.

On an MT5 account Hexapus was asked to scan the majors: list_symbols returned no
symbols for "majors" or "crosses", and it told the user their demo account had no
major pairs. The MT5 Gateway (and the Exness Official API) file every pair under
one "forex"; the group words map to the Exness web terminal's Majors / Minors.

    cd backend && python -m unittest tests.test_symbol_groups
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import trading_api  # noqa: E402

MT5 = [
    {"symbol": "EURUSDm", "category": "forex"},
    {"symbol": "USDJPYm", "category": "forex"},
    {"symbol": "EURGBPm", "category": "forex"},
    {"symbol": "AUDNZD", "category": "forex"},
    {"symbol": "USDZARm", "category": "forex"},
    {"symbol": "XAUUSDm", "category": "metals"},
    {"symbol": "US30m", "category": "indices"},
]
WEB = [
    {"symbol": "EURUSDm", "category": "Majors"},
    {"symbol": "EURGBPm", "category": "Minors"},
    {"symbol": "XAUUSDm", "category": "Metals"},
]


class _Trader:
    def __init__(self, ins):
        self.ins = ins

    def instruments(self):
        return self.ins


class SymbolGroups(unittest.TestCase):
    def test_a_plain_forex_pair_is_sorted_by_its_name(self):
        self.assertEqual(trading_api.fx_group("EURUSDm"), "Majors")
        self.assertEqual(trading_api.fx_group("USDJPY#"), "Majors")
        self.assertEqual(trading_api.fx_group("EURGBP"), "Minors")
        self.assertEqual(trading_api.fx_group("USDZARm"), "Exotic")

    def test_other_categories_are_left_alone(self):
        self.assertEqual(trading_api.symbol_group({"symbol": "XAUUSDm", "category": "metals"}), "metals")
        self.assertEqual(trading_api.symbol_group({"symbol": "EURUSDm", "category": "Majors"}), "Majors")

    def _list(self, ins, group):
        import agent
        with mock.patch.object(trading_api, "trader", return_value=_Trader(ins)):
            return agent._execute_tool("list_symbols", {"group": group})["symbols"]

    def test_majors_and_crosses_on_mt5(self):
        self.assertEqual(self._list(MT5, "majors"), ["EURUSDm", "USDJPYm"])
        self.assertEqual(self._list(MT5, "crosses"), ["EURGBPm", "AUDNZD"])
        self.assertEqual(self._list(MT5, "exotics"), ["USDZARm"])
        self.assertEqual(self._list(MT5, "metals"), ["XAUUSDm"])

    def test_the_web_terminal_is_unchanged(self):
        self.assertEqual(self._list(WEB, "majors"), ["EURUSDm"])
        self.assertEqual(self._list(WEB, "crosses"), ["EURGBPm"])

    def test_the_instruments_api_filters_the_same_way(self):
        with mock.patch.object(trading_api, "trader", return_value=_Trader(MT5)):
            got = [i["symbol"] for i in trading_api._filter_instruments(category="majors")]
            self.assertEqual(got, ["EURUSDm", "USDJPYm"])
            self.assertEqual(len(trading_api._filter_instruments(category="forex")), 5)


if __name__ == "__main__":
    unittest.main()

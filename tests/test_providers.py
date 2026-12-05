# -*- coding: utf-8 -*-
"""Provider registry: the 23/5 overnight gap is declared, not merely implied."""
import unittest

from fa.data import providers
from fa.data.providers import (
    INTRADAY_UNSUPPORTED_SESSIONS,
    KIND_INTRADAY,
    KIND_PRICE,
    capabilities,
    unsupported_sessions,
)


class IntradayOvernightGapTests(unittest.TestCase):
    def test_the_intraday_capability_does_not_declare_overnight(self):
        cap = capabilities("yahoo", KIND_INTRADAY)
        self.assertIsNotNone(cap)
        assert cap is not None
        self.assertNotIn("OVERNIGHT", cap.session_states)

    def test_overnight_is_a_named_gap(self):
        self.assertIn("OVERNIGHT", INTRADAY_UNSUPPORTED_SESSIONS)
        self.assertEqual(
            unsupported_sessions("yahoo", KIND_INTRADAY),
            frozenset({"OVERNIGHT"}))

    def test_other_kinds_and_unknown_providers_have_no_session_gap(self):
        self.assertEqual(unsupported_sessions("yahoo", KIND_PRICE), frozenset())
        self.assertEqual(
            unsupported_sessions("unknown", KIND_INTRADAY), frozenset())

    def test_the_notes_state_the_gap(self):
        cap = capabilities("yahoo", KIND_INTRADAY)
        assert cap is not None
        self.assertIn("隔夜", cap.notes)

    def test_declared_sessions_are_unchanged(self):
        cap = capabilities("yahoo", KIND_INTRADAY)
        assert cap is not None
        self.assertLessEqual(
            {"PRE_MARKET", "REGULAR_SESSION", "EARLY_CLOSE", "POST_MARKET"},
            set(cap.session_states))

    def test_registry_still_imports_without_third_party_modules(self):
        imported = set(vars(providers))
        for banned in ("requests", "yfinance", "pandas", "numpy"):
            self.assertNotIn(banned, imported)


if __name__ == "__main__":
    unittest.main()

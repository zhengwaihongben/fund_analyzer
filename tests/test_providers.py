# -*- coding: utf-8 -*-
"""Provider registry: the 23/5 overnight gap is derived, never a constant."""
import unittest
from unittest import mock

from fa.data import providers
from fa.data.providers import (
    INTRADAY_QUOTE_SESSIONS,
    KIND_INTRADAY,
    KIND_PRICE,
    ProviderCapability,
    capabilities,
    unsupported_sessions,
)

DECLARED = {"PRE_MARKET", "REGULAR_SESSION", "EARLY_CLOSE", "POST_MARKET"}


class IntradayOvernightGapTests(unittest.TestCase):
    def test_the_intraday_capability_does_not_declare_overnight(self):
        cap = capabilities("yahoo", KIND_INTRADAY)
        self.assertIsNotNone(cap)
        assert cap is not None
        self.assertNotIn("OVERNIGHT", cap.session_states)

    def test_the_gap_is_derived_from_the_capability(self):
        # yahoo declares the four legacy sessions, so only OVERNIGHT is missing.
        self.assertEqual(unsupported_sessions("yahoo", KIND_INTRADAY),
                         frozenset({"OVERNIGHT"}))

    def test_a_provider_that_declares_overnight_has_no_gap(self):
        cap = ProviderCapability(
            provider="future", kind=KIND_INTRADAY,
            session_states=frozenset(DECLARED | {"OVERNIGHT"}))
        self.assertEqual(
            unsupported_sessions("future", KIND_INTRADAY, capability=cap),
            frozenset())
        # And the derivation tracks the live capability too, not a constant.
        self.assertEqual(
            frozenset(INTRADAY_QUOTE_SESSIONS) - frozenset(cap.session_states),
            frozenset())

    def test_pause_is_not_a_quote_session(self):
        # The venue is not trading during the pause: it must not be a gap.
        self.assertNotIn("PAUSE", INTRADAY_QUOTE_SESSIONS)
        self.assertIn("OVERNIGHT", INTRADAY_QUOTE_SESSIONS)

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
        self.assertLessEqual(DECLARED, set(cap.session_states))

    def test_registry_still_imports_without_third_party_modules(self):
        imported = set(vars(providers))
        for banned in ("requests", "yfinance", "pandas", "numpy"):
            self.assertNotIn(banned, imported)


class AvailableIntradayProviderTests(unittest.TestCase):
    """P7: the selectable provider set is derived, never a hardcoded list."""

    def test_yahoo_is_always_available(self):
        self.assertIn("yahoo", providers.available_intraday_providers())

    def test_an_unconfigured_opt_in_provider_is_not_available(self):
        with mock.patch.object(providers, "_alpaca_capability",
                               return_value=None):
            self.assertEqual(providers.available_intraday_providers(), ("yahoo",))

    def test_a_configured_opt_in_provider_becomes_available(self):
        cap = ProviderCapability(
            provider="alpaca", kind=KIND_INTRADAY,
            markets=frozenset({"US"}), asset_types=frozenset({"equity"}),
            session_states=frozenset(INTRADAY_QUOTE_SESSIONS))
        with mock.patch.object(providers, "_alpaca_capability",
                               return_value=cap):
            self.assertEqual(providers.available_intraday_providers(),
                             ("yahoo", "alpaca"))
            self.assertIs(providers.capabilities("alpaca", KIND_INTRADAY), cap)

    def test_available_providers_are_registry_derived(self):
        fake = ProviderCapability(
            provider="beta-feed", kind=KIND_INTRADAY,
            session_states=frozenset({"OVERNIGHT"}))
        with mock.patch.dict(providers._OPT_IN_INTRADAY,
                             {"beta-feed": lambda: fake}):
            self.assertIn("beta-feed", providers.available_intraday_providers())


if __name__ == "__main__":
    unittest.main()

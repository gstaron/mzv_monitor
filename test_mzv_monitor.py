"""
Tests for mzv_monitor.py — pure-logic tests, no real browser or network.
"""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# ---------------------------------------------------------------------------
# Import guard: undetected_chromedriver / selenium may not be available in CI.
# We stub them before importing the module so the module-level `import` won't
# fail even without Chrome installed.
# ---------------------------------------------------------------------------
_uc_stub = MagicMock()
_selenium_stub = MagicMock()
sys.modules.setdefault("undetected_chromedriver", _uc_stub)
sys.modules.setdefault("selenium", _selenium_stub)
sys.modules.setdefault("selenium.webdriver", _selenium_stub)
sys.modules.setdefault("selenium.webdriver.common", _selenium_stub)
sys.modules.setdefault("selenium.webdriver.common.by", _selenium_stub)
sys.modules.setdefault("selenium.webdriver.support", _selenium_stub)
sys.modules.setdefault("selenium.webdriver.support.ui", _selenium_stub)
sys.modules.setdefault("selenium.webdriver.support.expected_conditions", _selenium_stub)
sys.modules.setdefault("selenium.common", _selenium_stub)
sys.modules.setdefault("selenium.common.exceptions", _selenium_stub)

# Make By.CSS_SELECTOR etc. usable as simple strings
_uc_stub.ChromeOptions.return_value = MagicMock()
_selenium_stub.webdriver.common.by.By.CSS_SELECTOR = "css selector"
_selenium_stub.webdriver.common.by.By.ID = "id"
_selenium_stub.webdriver.common.by.By.TAG_NAME = "tag name"
_selenium_stub.webdriver.common.by.By.LINK_TEXT = "link text"

import mzv_monitor as mzv  # noqa: E402  (import after stubs)


# ===========================================================================
# slot_sort_key
# ===========================================================================

class TestSlotSortKey(unittest.TestCase):

    def test_correct_tuple(self):
        self.assertEqual(mzv.slot_sort_key("15. Február 2026 (3 miest)"), (2026, 2, 15))

    def test_january_is_month_1(self):
        self.assertEqual(mzv.slot_sort_key("1. Január 2026 (1 miest)"), (2026, 1, 1))

    def test_december_is_month_12(self):
        self.assertEqual(mzv.slot_sort_key("31. December 2026 (5 miest)"), (2026, 12, 31))

    def test_unknown_month_name_returns_99(self):
        key = mzv.slot_sort_key("10. Foo 2026 (2 miest)")
        self.assertEqual(key[1], 99)

    def test_malformed_string_returns_sentinel(self):
        self.assertEqual(mzv.slot_sort_key("not a date"), (9999, 99, 99))

    def test_sorting_order(self):
        slots = [
            "20. Február 2026 (1 miest)",
            "5. Január 2026 (2 miest)",
            "1. Marec 2026 (3 miest)",
        ]
        result = sorted(slots, key=mzv.slot_sort_key)
        self.assertEqual(result[0], "5. Január 2026 (2 miest)")
        self.assertEqual(result[-1], "1. Marec 2026 (3 miest)")


# ===========================================================================
# parse_calendar_data
# ===========================================================================

class TestParseCalendarData(unittest.TestCase):

    def test_empty_calendar(self):
        result = mzv.parse_calendar_data({}, "Február", 2026)
        self.assertEqual(result, [])

    def test_all_zero(self):
        result = mzv.parse_calendar_data({"1": 0, "15": 0}, "Február", 2026)
        self.assertEqual(result, [])

    def test_single_available_day(self):
        result = mzv.parse_calendar_data({"15": 3}, "Február", 2026)
        self.assertEqual(result, ["15. Február 2026 (3 miest)"])

    def test_multiple_available_days(self):
        result = mzv.parse_calendar_data({"1": 0, "10": 2, "20": 5}, "Marec", 2026)
        self.assertIn("10. Marec 2026 (2 miest)", result)
        self.assertIn("20. Marec 2026 (5 miest)", result)
        self.assertEqual(len(result), 2)

    def test_float_count_converted_to_int(self):
        result = mzv.parse_calendar_data({"7": 2.0}, "Apríl", 2026)
        self.assertEqual(result, ["7. Apríl 2026 (2 miest)"])

    def test_non_numeric_count_ignored(self):
        result = mzv.parse_calendar_data({"5": "available"}, "Máj", 2026)
        self.assertEqual(result, [])


# ===========================================================================
# build_notification_message
# ===========================================================================

class TestBuildNotificationMessage(unittest.TestCase):

    def _slots(self, n=5):
        months = ["Január", "Február", "Marec", "Apríl", "Máj"]
        return [f"{i+1}. {months[i]} 2026 ({i+1} miest)" for i in range(n)]

    def test_title_always_set(self):
        title, _ = mzv.build_notification_message(["1. Január 2026 (1 miest)"])
        self.assertIn("TERMÍNY", title)

    def test_message_contains_slot(self):
        _, msg = mzv.build_notification_message(["15. Február 2026 (3 miest)"])
        self.assertIn("15. Február 2026", msg)

    def test_max_slots_limits_output(self):
        _, msg = mzv.build_notification_message(self._slots(5), max_slots=3)
        # Only 3 bullet points
        self.assertEqual(msg.count("•"), 3)

    def test_extra_count_shown(self):
        _, msg = mzv.build_notification_message(self._slots(5), max_slots=3)
        self.assertIn("2 ďalších", msg)

    def test_no_extra_line_when_within_limit(self):
        _, msg = mzv.build_notification_message(self._slots(2), max_slots=3)
        self.assertNotIn("ďalších", msg)

    def test_slots_sorted_in_message(self):
        slots = [
            "20. Február 2026 (1 miest)",
            "5. Január 2026 (2 miest)",
        ]
        _, msg = mzv.build_notification_message(slots, max_slots=3)
        jan_pos = msg.index("Január")
        feb_pos = msg.index("Február")
        self.assertLess(jan_pos, feb_pos)

    def test_max_slots_zero_shows_all_extra(self):
        _, msg = mzv.build_notification_message(self._slots(3), max_slots=0)
        self.assertEqual(msg.count("•"), 0)
        self.assertIn("3 ďalších", msg)


# ===========================================================================
# is_cloudflare_challenge
# ===========================================================================

class TestIsCloudflareChallenge(unittest.TestCase):

    def _driver_with_source(self, html):
        d = MagicMock()
        d.page_source = html
        return d

    def test_verify_you_are_human(self):
        driver = self._driver_with_source("<html>Verify you are human</html>")
        self.assertTrue(mzv.is_cloudflare_challenge(driver))

    def test_performing_security_verification(self):
        driver = self._driver_with_source("<html>Performing Security Verification</html>")
        self.assertTrue(mzv.is_cloudflare_challenge(driver))

    def test_challenges_cloudflare(self):
        driver = self._driver_with_source('<script src="https://challenges.cloudflare.com/x.js">')
        self.assertTrue(mzv.is_cloudflare_challenge(driver))

    def test_cf_challenge_class(self):
        driver = self._driver_with_source('<div class="cf-challenge"></div>')
        self.assertTrue(mzv.is_cloudflare_challenge(driver))

    def test_normal_page_not_challenge(self):
        driver = self._driver_with_source("<html><body>MZV Reservácia</body></html>")
        self.assertFalse(mzv.is_cloudflare_challenge(driver))

    def test_exception_returns_false(self):
        driver = MagicMock()
        driver.page_source = property(lambda self: (_ for _ in ()).throw(Exception("err")))
        # The property raises; is_cloudflare_challenge should return False
        # We simulate it by making page_source raise
        type(driver).page_source = property(lambda s: (_ for _ in ()).throw(Exception()))
        result = mzv.is_cloudflare_challenge(driver)
        self.assertFalse(result)


# ===========================================================================
# load_user_config
# ===========================================================================

class TestLoadUserConfig(unittest.TestCase):

    def _write_config(self, tmp_path, data):
        p = tmp_path / "config.json"
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return str(p)

    def test_valid_config_loaded(self, tmp_path=None):
        import tempfile, os
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            cfg = {
                "ntfy_topic": "moj-topic-xk9f2m",
                "meno": "Milan",
                "priezvisko": "Trnavský",
                "telefon": "+420700000000",
                "email": "milan.trnavsky@gmail.com",
                "adresa": "Testovacia 1, Praha 1",
            }
            p.write_text(json.dumps(cfg), encoding="utf-8")
            result = mzv.load_user_config(str(p))
            self.assertEqual(result["meno"], "Milan")
            self.assertEqual(result["ntfy_topic"], "moj-topic-xk9f2m")

    def test_missing_field_exits(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            cfg = {
                "ntfy_topic": "moj-topic-abc",
                "meno": "Milan",
                # missing the rest
            }
            p.write_text(json.dumps(cfg), encoding="utf-8")
            with self.assertRaises(SystemExit):
                mzv.load_user_config(str(p))

    def test_default_ntfy_topic_exits(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            cfg = {
                "ntfy_topic": "your-unique-topic-here",  # unchanged default
                "meno": "Milan",
                "priezvisko": "Trnavský",
                "telefon": "+420700000000",
                "email": "milan.trnavsky@gmail.com",
                "adresa": "Testovacia 1, Praha 1",
            }
            p.write_text(json.dumps(cfg), encoding="utf-8")
            with self.assertRaises(SystemExit):
                mzv.load_user_config(str(p))

    def test_creates_template_when_missing(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "nonexistent.json"
            with self.assertRaises(SystemExit):
                mzv.load_user_config(str(p))
            # File should have been created
            self.assertTrue(p.exists())
            created = json.loads(p.read_text())
            self.assertIn("ntfy_topic", created)


# ===========================================================================
# CLI argument parsing
# ===========================================================================

class TestArgParser(unittest.TestCase):

    def _parse(self, args):
        return mzv.build_arg_parser().parse_args(args)

    def test_defaults(self):
        args = self._parse([])
        self.assertFalse(args.loop)
        self.assertFalse(args.reserve)
        self.assertFalse(args.headless)
        self.assertEqual(args.max_slots, 3)
        self.assertEqual(args.interval, 300)
        self.assertIsNone(args.config)

    def test_reserve_flag(self):
        args = self._parse(["--reserve"])
        self.assertTrue(args.reserve)

    def test_loop_flag(self):
        args = self._parse(["--loop"])
        self.assertTrue(args.loop)

    def test_max_slots(self):
        args = self._parse(["--max-slots", "5"])
        self.assertEqual(args.max_slots, 5)

    def test_max_months(self):
        args = self._parse(["--max-months", "3"])
        self.assertEqual(args.max_months, 3)

    def test_custom_interval(self):
        args = self._parse(["--interval", "120"])
        self.assertEqual(args.interval, 120)

    def test_custom_config(self):
        args = self._parse(["--config", "/tmp/my.json"])
        self.assertEqual(args.config, "/tmp/my.json")

    def test_probe_defaults_match_readme(self):
        args = self._parse([])
        self.assertEqual(args.probe_meno, "Milan")
        self.assertEqual(args.probe_priezvisko, "Trnavský")
        self.assertEqual(args.probe_telefon, "+420700000000")
        self.assertEqual(args.probe_email, "milan.trnavsky@gmail.com")
        self.assertEqual(args.probe_adresa, "Testovacia 1, Praha 1")

    def test_custom_probe_credentials(self):
        args = self._parse([
            "--probe-meno", "Test",
            "--probe-priezvisko", "User",
            "--probe-telefon", "+420700000000",
            "--probe-email", "test@example.com",
            "--probe-adresa", "Test 1, Praha",
        ])
        self.assertEqual(args.probe_meno, "Test")
        self.assertEqual(args.probe_priezvisko, "User")

    def test_cf_timeout(self):
        args = self._parse(["--cf-timeout", "60"])
        self.assertEqual(args.cf_timeout, 60)


# ===========================================================================
# probe credentials differ from real config
# ===========================================================================

class TestProbeCredentials(unittest.TestCase):

    def test_probe_defaults_are_not_real_user_data(self):
        """Probe credentials should never be the USER_CONFIG_TEMPLATE values."""
        probe = mzv.DEFAULT_PROBE_CREDENTIALS
        template = mzv.USER_CONFIG_TEMPLATE
        # Phone numbers must differ
        self.assertNotEqual(probe["telefon"], template.get("telefon"))

    def test_probe_has_all_required_fields(self):
        required = {"meno", "priezvisko", "telefon", "email", "adresa"}
        self.assertTrue(required.issubset(mzv.DEFAULT_PROBE_CREDENTIALS.keys()))

    def test_probe_email_is_valid_format(self):
        import re
        email = mzv.DEFAULT_PROBE_CREDENTIALS["email"]
        self.assertRegex(email, r".+@.+\..+")

    def test_probe_phone_has_country_code(self):
        phone = mzv.DEFAULT_PROBE_CREDENTIALS["telefon"]
        self.assertTrue(phone.startswith("+"))


# ===========================================================================
# run_check with mocked driver — no-reserve path
# ===========================================================================

class TestRunCheckNoReserve(unittest.TestCase):

    def _make_driver(self):
        return MagicMock()

    def _user_config(self):
        return {
            "ntfy_topic": "test-topic-abc",
            "meno": "Milan",
            "priezvisko": "Trnavský",
            "telefon": "+420700000000",
            "email": "milan.trnavsky@gmail.com",
            "adresa": "Testovacia 1, Praha 1",
        }

    @patch("mzv_monitor.step1_click_reservation_button", return_value=False)
    def test_returns_none_when_step1_fails(self, _mock):
        result = mzv.run_check(self._make_driver(), self._user_config())
        self.assertIsNone(result)

    @patch("mzv_monitor.step1_click_reservation_button", return_value=True)
    @patch("mzv_monitor.step2_fill_and_submit_form", return_value=False)
    def test_returns_none_when_step2_fails(self, _m2, _m1):
        result = mzv.run_check(self._make_driver(), self._user_config())
        self.assertIsNone(result)

    @patch("mzv_monitor.step1_click_reservation_button", return_value=True)
    @patch("mzv_monitor.step2_fill_and_submit_form", return_value=True)
    @patch("mzv_monitor.step3_check_calendar_ajax", return_value=[])
    def test_returns_empty_when_no_slots(self, _m3, _m2, _m1):
        result = mzv.run_check(self._make_driver(), self._user_config())
        self.assertEqual(result, [])

    @patch("mzv_monitor.step1_click_reservation_button", return_value=True)
    @patch("mzv_monitor.step2_fill_and_submit_form", return_value=True)
    @patch("mzv_monitor.step3_check_calendar_ajax", return_value=["15. Február 2026 (3 miest)"])
    @patch("mzv_monitor.notify")
    @patch("mzv_monitor.step4_reserve_earliest_slot")
    def test_no_reserve_skips_step4(self, mock_step4, mock_notify, _m3, _m2, _m1):
        result = mzv.run_check(
            self._make_driver(), self._user_config(),
            reserve=False,
        )
        self.assertEqual(result, ["15. Február 2026 (3 miest)"])
        mock_step4.assert_not_called()

    @patch("mzv_monitor.step1_click_reservation_button", return_value=True)
    @patch("mzv_monitor.step2_fill_and_submit_form", return_value=True)
    @patch("mzv_monitor.step3_check_calendar_ajax", return_value=["15. Február 2026 (3 miest)"])
    @patch("mzv_monitor.notify")
    @patch("mzv_monitor.step4_reserve_earliest_slot", return_value="15. Február 2026 o 10:00")
    def test_reserve_calls_step4(self, mock_step4, mock_notify, _m3, _m2, _m1):
        result = mzv.run_check(
            self._make_driver(), self._user_config(),
            reserve=True,
        )
        mock_step4.assert_called_once()
        self.assertEqual(result, ["15. Február 2026 (3 miest)"])

    @patch("mzv_monitor.step1_click_reservation_button", return_value=True)
    @patch("mzv_monitor.step2_fill_and_submit_form", return_value=True)
    @patch("mzv_monitor.step3_check_calendar_ajax", side_effect=Exception("XHR failed"))
    @patch("mzv_monitor.step3_check_calendar_html", return_value=[])
    def test_falls_back_to_html_on_ajax_error(self, mock_html, mock_ajax, _m2, _m1):
        result = mzv.run_check(self._make_driver(), self._user_config())
        mock_html.assert_called_once()
        self.assertEqual(result, [])

    @patch("mzv_monitor.step1_click_reservation_button", return_value=True)
    @patch("mzv_monitor.step2_fill_and_submit_form", return_value=True)
    @patch("mzv_monitor.step3_check_calendar_ajax",
           return_value=[f"{i}. Február 2026 ({i} miest)" for i in range(1, 6)])
    @patch("mzv_monitor.notify")
    def test_max_slots_passed_to_notification(self, mock_notify, _m3, _m2, _m1):
        mzv.run_check(self._make_driver(), self._user_config(),
                      reserve=False, max_slots=2)
        # notify should have been called with a message containing only 2 bullets
        call_args = mock_notify.call_args
        message = call_args[0][2]  # positional: user_config, title, message
        self.assertEqual(message.count("•"), 2)

    @patch("mzv_monitor.step1_click_reservation_button", return_value=True)
    @patch("mzv_monitor.step2_fill_and_submit_form", return_value=True)
    @patch("mzv_monitor.step3_check_calendar_ajax", return_value=["15. Február 2026 (3 miest)"])
    @patch("mzv_monitor.notify")
    def test_probe_credentials_passed_to_step2(self, mock_notify, _m3, mock_step2, _m1):
        custom_probe = {
            "meno": "Custom",
            "priezvisko": "Probe",
            "telefon": "+421999999999",
            "email": "custom@example.com",
            "adresa": "Custom 1",
        }
        mzv.run_check(self._make_driver(), self._user_config(),
                      probe_credentials=custom_probe)
        # step2 first call should use probe credentials
        first_call_creds = mock_step2.call_args_list[0][0][1]
        self.assertEqual(first_call_creds["meno"], "Custom")


if __name__ == "__main__":
    unittest.main(verbosity=2)

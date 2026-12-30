import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import monitor
import scheduled


class ScheduledTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict("os.environ", {"VISA_CITIES": "A", "VISA_TYPE": "V"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        config = patch.multiple(monitor, CITIES=["A"], VISA_PREFIX="V",
                                NOTIFY_CHANNELS=("bark",), BARK_KEY="unit-test")
        config.start()
        self.addCleanup(config.stop)
        self.today = dt.date(2026, 10, 1)
        self.event = {"city": "A", "visa": "V", "date": "2027-04-20", "age": "刚刚"}

    def test_single_target_and_dates_beyond_sixty_days(self):
        rows = [self.event, dict(self.event, age="7天"), dict(self.event, city="B"),
                dict(self.event, visa="V2", date="2026-11-05"),
                dict(self.event, date="2026-09-30"), dict(self.event, date="invalid")]
        current = scheduled.observations({"records": rows}, self.today)
        self.assertEqual(current, {"QMQ": {"2027-04-20": 0}, "VisaBida": {}})
        with patch.dict("os.environ", {"VISA_CITIES": ""}), self.assertRaises(SystemExit):
            scheduled.check_target()

    def test_baseline_and_new_grab_on_same_day(self):
        first = {"QMQ": {"2027-04-20": 90}, "VisaBida": {}}
        self.assertEqual(scheduled.new_signals(first, {}), {})
        older = {"QMQ": {"2027-04-20": 106}}
        self.assertEqual(scheduled.new_signals(older, first), {})
        fresh = {"QMQ": {"2027-04-20": 2}}
        self.assertEqual(scheduled.new_signals(fresh, older), {"2027-04-20": ["QMQ"]})

    def test_reopened_and_duplicate_across_feeds(self):
        both = {"VisaBida": {"2027-04-20": None}, "QMQ": {"2027-04-20": 3}}
        self.assertEqual(len(scheduled.new_signals(both, {})), 1)
        self.assertEqual(scheduled.new_signals(both, both), {})
        self.assertEqual(len(scheduled.new_signals(both, {"VisaBida": {}, "QMQ": {}})), 1)

    def test_outages_do_not_clear_history(self):
        data = {"records": [self.event], "warnings": ["VisaBida: unavailable"]}
        current = scheduled.observations(data, self.today)
        self.assertNotIn("VisaBida", current)
        with self.assertRaises(RuntimeError):
            scheduled.observations({"error": "all failed"}, self.today)

    def test_failed_delivery_retries_and_success_deduplicates(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(monitor, "STATE_FILE", Path(tmp) / "state.json"), \
                patch.object(scheduled, "FEED", Path(tmp) / "observations.json"), \
                patch.object(monitor, "push_bark", side_effect=[False, True]) as push:
            scheduled.FEED.write_text(json.dumps({"QMQ": {}, "VisaBida": {}}))
            scheduled.main("monitor")
            scheduled.FEED.write_text(json.dumps({"QMQ": {"2027-04-20": 1},
                                                   "VisaBida": {"2027-04-20": None}}))
            scheduled.main("diagnostics")
            push.assert_not_called()
            with self.assertRaises(SystemExit):
                scheduled.main("monitor")
            scheduled.main("monitor")
            scheduled.main("monitor")
            self.assertEqual(push.call_count, 2)
            self.assertEqual(push.call_args.args[1].count("2027-04-20"), 1)

    def test_test_mode_sends_one_labeled_message(self):
        with patch.object(monitor, "push_bark", return_value=True) as push, \
                patch.object(monitor, "collect") as collect, patch.object(monitor, "save_state") as save:
            scheduled.main("test-push")
            push.assert_called_once()
            self.assertIn("测试", push.call_args.args[0])
            collect.assert_not_called()
            save.assert_not_called()

    def test_five_minute_spaced_checks_include_fetch_and_delivery_time(self):
        elapsed = 0
        starts = []

        def advance(seconds):
            nonlocal elapsed
            elapsed += seconds

        def fetch(command, env):
            self.assertEqual(command[-1], "fetch")
            self.assertNotIn("VISA_BARK_KEY", env)
            starts.append(elapsed)
            advance(8)
            return scheduled.subprocess.CompletedProcess(command, 0)

        with patch.dict("os.environ", {"VISA_BARK_KEY": "unit-test"}), \
                patch.object(scheduled.subprocess, "run", side_effect=fetch), \
                patch.object(scheduled.time, "monotonic", side_effect=lambda: elapsed), \
                patch.object(scheduled.time, "sleep", side_effect=advance), \
                patch.object(scheduled, "main", side_effect=lambda mode: advance(2)) as check:
            scheduled.run_checks("monitor")
        self.assertEqual(starts, [0, 60, 120, 180, 240])
        self.assertEqual(elapsed, 250)
        self.assertEqual(check.call_count, 5)

    def test_failed_fetch_skips_old_feed_and_retries_on_next_tick(self):
        with patch.object(scheduled.subprocess, "run") as fetch, \
                patch.object(scheduled.time, "sleep") as sleep, \
                patch.object(scheduled, "main") as check:
            fetch.side_effect = [scheduled.subprocess.CompletedProcess([], code)
                                 for code in (0, 1, 0, 0, 1)]
            with self.assertRaises(SystemExit):
                scheduled.run_checks("monitor")
            self.assertEqual(check.call_count, 3)
            self.assertEqual(sleep.call_count, 4)

    def test_cross_run_gap_is_visible_and_first_read_is_quiet(self):
        state = {}
        start = dt.datetime(2026, 1, 1, 8, 0, tzinfo=scheduled.visabida.BEIJING)
        with patch("builtins.print") as log:
            scheduled.record_interval(state, start)
            log.assert_not_called()
            scheduled.record_interval(state, start + dt.timedelta(seconds=60))
            self.assertIn("poll: 60", log.call_args.args[0])
            scheduled.record_interval(state, start + dt.timedelta(seconds=240))
            self.assertIn("::warning::", log.call_args.args[0])
            self.assertIn("poll: 180", log.call_args.args[0])

    def test_diagnostics_only_reads_once(self):
        with patch.object(scheduled.subprocess, "run") as fetch, \
                patch.object(scheduled.time, "sleep") as sleep, \
                patch.object(scheduled, "main") as check:
            fetch.return_value.returncode = 0
            scheduled.run_checks("diagnostics")
            fetch.assert_called_once()
            check.assert_called_once_with("diagnostics")
            sleep.assert_not_called()

    def test_bark_device_key_or_app_link(self):
        self.assertEqual(scheduled.device_key("  sample-unit-key "), "sample-unit-key")
        self.assertEqual(scheduled.device_key("https://api.day.app/sample-unit-key/body?group=1"), "sample-unit-key")
        for invalid in ["https://example.com/sample-unit-key", "https://api.day.app/", "device key", ""]:
            with self.assertRaises(SystemExit):
                scheduled.device_key(invalid)

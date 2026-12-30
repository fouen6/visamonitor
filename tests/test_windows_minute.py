import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import monitor
import scheduled
import windows_minute as win


class WindowsMinuteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.queue = root / "outbox.json"
        env = patch.dict("os.environ", {"VISA_CITIES": "A", "VISA_TYPE": "V",
                                      "VISA_RELAY_REPO": "owner/repo"}, clear=True)
        config = patch.multiple(monitor, CITIES=["A"], VISA_PREFIX="V",
                                STATE_FILE=root / "state.json")
        feed = patch.object(scheduled, "FEED", root / "observations.json")
        for item in (env, config, feed):
            item.start()
            self.addCleanup(item.stop)
        self.now = dt.datetime.now(scheduled.visabida.BEIJING)
        self.day = (self.now.date() + dt.timedelta(days=45)).isoformat()

    def test_local_to_remote_signal_deduplicates_and_confirms(self):
        with patch.object(win.subprocess, "run") as read:
            read.return_value.returncode = 0
            scheduled.FEED.write_text(json.dumps({"QMQ": {}, "VisaBida": {}}))
            win.check(self.queue, self.now)
            self.assertFalse(self.queue.exists())
            scheduled.FEED.write_text(json.dumps({"QMQ": {self.day: 1}}))
            self.assertEqual(win.check(self.queue, self.now)["new"], 1)
            self.assertEqual(win.check(self.queue, self.now)["new"], 0)
        queue = json.loads(self.queue.read_text())
        self.assertEqual(len(queue), 1)
        with patch.object(win, "github", side_effect=[{"workflow_run_id": 123},
                          {"status": "in_progress"}, {"status": "completed", "conclusion": "success"}]) as api:
            win.deliver(queue, self.queue, 1000)
            self.assertEqual(queue[0]["run_id"], 123)
            self.assertEqual(json.loads(api.call_args.args[1]["inputs"]["signal"]), {self.day: ["QMQ"]})
            win.deliver(queue, self.queue, 1060)
            self.assertEqual(len(queue), 1)
            win.deliver(queue, self.queue, 1120)
            self.assertEqual(json.loads(self.queue.read_text()), [])

    def test_remote_receipt_failure_retries_without_forgetting(self):
        queue = [{"id": "event01", "signal": "test", "run_id": 123, "retry_after": 1200}]
        with patch.object(win, "github", side_effect=[{"status": "completed", "conclusion": "failure"},
                                                    {"workflow_run_id": 234}]) as api:
            win.deliver(queue, self.queue, 1060)
            self.assertEqual(api.call_count, 1)
            win.deliver(queue, self.queue, 1240)
            self.assertEqual(queue[0]["run_id"], 234)

    def test_backup_watchdog_is_rate_limited_and_resets_on_recovery(self):
        path = self.queue.parent / "health.json"
        with patch.object(win, "github", return_value={"workflow_run_id": 42}) as api:
            win.request_backup({"read": "ok"}, path, 1000)
            win.request_backup({"read": "failed"}, path, 1060)
            api.assert_not_called()
            degraded = {"read": "degraded"}
            win.request_backup(degraded, path, 1120)
            self.assertEqual(degraded["backup"], 42)
            self.assertEqual(api.call_args.args[1]["inputs"], {"mode": "monitor"})
            win.request_backup({"read": "failed"}, path, 1180)
            api.assert_called_once()
            win.request_backup({"read": "ok"}, path, 1240)
            win.request_backup({"read": "failed"}, path, 1500)
            api.assert_called_once()
            win.request_backup({"read": "failed"}, path, 1560)
            self.assertEqual(api.call_count, 2)

    def test_only_validated_release_dates_reach_bark(self):
        with patch.object(scheduled, "send") as send:
            for invalid in [{}, {"abc": ["QMQ"]}, {self.day: ["untrusted"]}]:
                with self.assertRaises((ValueError, SystemExit)):
                    scheduled.windows_notice(json.dumps(invalid))
            send.assert_not_called()
            scheduled.windows_notice(json.dumps({self.day: ["QMQ", "VisaBida"]}))
            self.assertIn(self.day, send.call_args.args[1])
            self.assertIn("QMQ", send.call_args.args[1])
            scheduled.windows_notice("test")
            self.assertIn("测试", send.call_args.args[0])

    def test_reader_failure_never_replays_old_match(self):
        scheduled.FEED.write_text(json.dumps({"QMQ": {self.day: 1}}))
        with patch.object(win.subprocess, "run") as read:
            read.return_value.returncode = 1
            with self.assertRaises(RuntimeError):
                win.check(self.queue, self.now)
        self.assertFalse(self.queue.exists())
        self.assertFalse(monitor.STATE_FILE.exists())

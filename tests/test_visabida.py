import datetime as dt
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import monitor
import visabida as vb


def example(now):
    stamp = now.strftime("%Y/%m/%d %H:%M")
    day = (now.date() + dt.timedelta(days=3)).strftime("%Y年%m月%d日")
    return f"""<section class="slots-ssr-post"><h3>上海领馆美签可约日期</h3>
        <table><tr><th>B1/B2</th><td>普通面谈</td><td>观测到可约日期</td>
        <td>{day}</td><td>2 个</td><td>—</td><td><time>{stamp}</time></td>
        </tr></table></section>"""


class CalendarTest(unittest.TestCase):
    def setUp(self):
        self.now = dt.datetime.now(vb.BEIJING)
        self.html = example(self.now)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        config = patch.multiple(monitor, VISABIDA=True, CITIES=["上海"], VISA_PREFIX="B1/B2",
                                STATE_FILE=Path(tmp.name)/"state.json",
                                HISTORY_FILE=Path(tmp.name)/"history.jsonl",
                                CUTOFF=(self.now.date()+dt.timedelta(days=10)).isoformat())
        config.start()
        self.addCleanup(config.stop)

    def test_sections_and_interview_only(self):
        html = self.html + self.html.replace("上海", "北京").replace("普通面谈", "免面谈")
        html += self.html.replace("上海", "武汉").replace("观测到可约日期", "本次未观测到日期")
        with patch.object(vb, "fetch", return_value=vb.parse(html)):
            records = vb.snapshot({}, self.now)
        self.assertEqual([r["city"] for r in records], ["上海"])
        self.assertIn("北京时间", records[0]["age"])
        with self.assertRaises(ValueError):
            vb.parse("<html>unexpected page</html>")

    def test_stale_and_past(self):
        for days in (1, 5, -1):
            rows = vb.parse(example(self.now - dt.timedelta(days=days)))
            if days == 5:
                rows[0]["observed"] = self.now.isoformat()
            with patch.object(vb, "fetch", return_value=rows), self.assertRaises(ValueError):
                vb.snapshot({}, self.now)

    def test_cache_expiry(self):
        with patch.object(vb, "fetch", return_value=vb.parse(self.html)) as fetch:
            cache = {}
            for seconds in (0, 10, 3599, 3600):
                vb.snapshot(cache, self.now + dt.timedelta(seconds=seconds))
            self.assertEqual(fetch.call_count, 2)

    def test_baseline_and_duplicate_across_sources(self):
        rows = vb.parse(self.html)
        monitor.save_state(dict(fresh=True, known={}, src_stale=True))
        with patch.object(vb, "fetch", return_value=rows) as fetch, \
             patch.object(monitor, "scrape", side_effect=[TimeoutError(), {"records": [
                 dict(city="上海", visa="B1/B2", date=rows[0]["date"], age="15小时")]}]), \
             patch.object(monitor, "notify") as notify:
            monitor.run_once()
            self.assertTrue(monitor.load_state()["src_stale"])
            monitor.run_once()
            self.assertEqual(notify.call_count, 2)
            self.assertIn("来源：VisaBida", notify.call_args_list[0].args[1])
            self.assertIn("来源：QMQ", notify.call_args_list[1].args[1])
            fetch.assert_called_once()

    def test_failed_calendar_does_not_break_qmq_or_retry_in_burst(self):
        qmq = dict(city="上海", visa="B1/B2", date="2027-01-01", age="刚刚")
        with patch.object(vb, "fetch", side_effect=TimeoutError()) as fetch, \
             patch.object(monitor, "render_and_extract", return_value={"records": [qmq]}):
            for _ in range(2):
                self.assertEqual(monitor.collect(object())["records"], [qmq])
            fetch.assert_called_once()

    def test_status_does_not_consume_alert(self):
        with patch.object(vb, "fetch", return_value=vb.parse(self.html)), \
             patch.object(monitor, "scrape", return_value={"records": []}), \
             patch.object(monitor, "notify") as notify:
            monitor.run_check()
            self.assertIn("VisaBida", notify.call_args.args[1])
            self.assertFalse(monitor.load_state()["fresh"])
            monitor.run_once()
            notify.assert_called_once()

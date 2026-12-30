"""Single-target GitHub Actions runner for the public feeds in monitor.py."""
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit
from pathlib import Path

import monitor
import visabida

FEED = Path("observations.json")


def check_target():
    city = os.environ.get("VISA_CITIES", "").strip()
    visa = os.environ.get("VISA_TYPE", "").strip()
    if not city or not visa or monitor.CITIES != [city] or monitor.VISA_PREFIX != visa:
        raise SystemExit("Set one VISA_CITIES and one VISA_TYPE in Actions secrets.")


def observations(data, today):
    """Keep successful sources separate. A failed read must not clear its history."""
    if data.get("error"):
        raise RuntimeError("Both public sources failed")
    unavailable = {w.split(":", 1)[0] for w in data.get("warnings", [])}
    result = {name: {} for name in ("QMQ", "VisaBida") if name not in unavailable}
    for row in data["records"]:
        source = row.get("source", "QMQ")
        if source not in result or row["city"] != monitor.CITIES[0] or row["visa"] != monitor.VISA_PREFIX:
            continue
        try:
            day = dt.date.fromisoformat(row["date"])
        except (KeyError, ValueError, TypeError):
            continue
        if day < today:
            continue
        age = monitor.parse_age_minutes(row.get("age", "")) if source == "QMQ" else None
        days = result[source]
        old = days.get(day.isoformat())
        if old is None or (age is not None and age < old):
            days[day.isoformat()] = age
    return result


def new_signals(current, previous):
    """Re-alert for a reopened calendar date or a more recent grab for that day."""
    hits = {}
    for source, days in current.items():
        # A new feed's old success stories should not trigger a flood on setup.
        if source == "QMQ" and source not in previous:
            continue
        prior = previous.get(source, {})
        for day, age in days.items():
            old = prior.get(day)
            if day not in prior or (age is not None and old is not None and age < old):
                hits.setdefault(day, []).append(source)
    return hits


def device_key(value):
    """Accept the device key or the app's sample link. Always use the configured server."""
    key = value.strip().strip("\u200b\ufeff").strip()
    if "://" in key:
        try:
            url = urlsplit(key)
            if url.scheme != "https" or url.netloc.lower() != urlsplit(monitor.BARK_SERVER).netloc.lower():
                raise ValueError
        except ValueError:
            raise SystemExit("Bark server mismatch. Check the app's server and Actions secret.") from None
        key = url.path.strip("/").split("/", 1)[0]
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,128}", key) or key.lower() in {"device_key", "yourkey"}:
        raise SystemExit("Invalid Bark device key format. Copy the device key from the app again.")
    return key


def send(title, body):
    if not monitor.BARK_KEY or monitor.NOTIFY_CHANNELS != ("bark",):
        raise SystemExit("Check VISA_BARK_KEY and the Bark channel in Actions settings.")
    monitor.BARK_KEY = device_key(monitor.BARK_KEY)
    if not monitor.push_bark(title, body):
        raise SystemExit("Bark rejected the notification. Check the key and retry.")
    print("[bark] API accepted (code 200)")


def windows_notice(raw):
    """Format the local checker's structured signals here, where Bark is configured."""
    check_target()
    target = monitor.target_label()
    if raw == "test":
        send("美签提醒 · Windows 联调测试", f"{target} 本机定时检查和云端通知通道测试。")
        return
    if len(raw) > 8192:
        raise SystemExit("Unexpected signal size")
    hits = json.loads(raw)
    if not isinstance(hits, dict) or not 1 <= len(hits) <= 100:
        raise SystemExit("Invalid signal batch")
    today = dt.datetime.now(visabida.BEIJING).date()
    lines = []
    for day in sorted(hits):
        sources = hits[day]
        if not isinstance(sources, list) or not 1 <= len(sources) <= 2 or any(
            source not in ("QMQ", "VisaBida") for source in sources
        ):
            raise SystemExit("Unknown public source")
        if dt.date.fromisoformat(day).isoformat() != day:
            raise SystemExit("Invalid signal date")
        if day >= today.isoformat():
            lines.append(f"{day} · {' / '.join(sources)}")
    if lines:
        lines.append("公开平台出现新记录，点此到官方预约系统确认余号。")
        send(f"{target} · 美签放号提醒", "\n".join(lines))


def record_interval(state, started):
    """Measure gaps across runs using the same restored state as alert deduplication."""
    previous = state.get("poll_started") or state.get("last_checked")
    state["poll_started"] = started.isoformat(timespec="seconds")
    if not previous:
        return
    try:
        gap = round((started - dt.datetime.fromisoformat(previous)).total_seconds())
    except (TypeError, ValueError):
        return
    prefix = "::warning::" if gap > 90 else ""
    print(f"{prefix}Seconds since previous successful poll: {gap}", flush=True)


def main(mode):
    check_target()
    target = monitor.target_label()
    if mode == "test-push":
        send("美签提醒 · 推送测试", f"监测目标 {target}。这是部署测试消息，未触发放号提醒。")
        return
    if mode == "fetch":
        now = dt.datetime.now(visabida.BEIJING)
        current = observations(monitor.collect(), now.date())
        for source, days in current.items():
            print(f"{source}: read OK, matching dates = {len(days)}")
        FEED.write_text(json.dumps(current), encoding="utf-8")
        return
    if mode not in ("monitor", "diagnostics"):
        raise SystemExit("Unknown mode")
    current = json.loads(FEED.read_text(encoding="utf-8"))
    state = monitor.load_state()
    prior = state.setdefault("signals", {})
    hits = new_signals(current, prior)
    print(f"Previous state restored: {bool(prior)}. New date signals: {len(hits)}.")
    if mode == "diagnostics":
        return
    if not monitor.BARK_KEY or monitor.NOTIFY_CHANNELS != ("bark",):
        raise SystemExit("Set VISA_BARK_KEY and select Bark before monitoring.")
    if hits:
        lines = [f"{day} · {' / '.join(hits[day])}" for day in sorted(hits)]
        lines.append("公开平台出现新记录，点此到官方预约系统确认余号。")
        send(f"{target} · 美签放号提醒", "\n".join(lines))
    # Only advance after delivery. Keep the last snapshot for unavailable feeds.
    prior.update(current)
    record_interval(state, dt.datetime.fromtimestamp(FEED.stat().st_mtime, visabida.BEIJING))
    state["last_checked"] = dt.datetime.now(visabida.BEIJING).isoformat(timespec="seconds")
    monitor.save_state(state)
    print("Monitoring state saved.")


def run_checks(mode):
    """Run five one-minute checks per Actions batch, or one read-only diagnostic."""
    if mode not in ("monitor", "diagnostics"):
        raise SystemExit("Unknown checking mode")
    count = 5 if mode == "monitor" else 1
    # Playwright and the pages it loads have no need for the Bark key.
    reader_env = os.environ.copy()
    reader_env.pop("VISA_BARK_KEY", None)
    for index in range(count):
        started = time.monotonic()
        timestamp = dt.datetime.now(visabida.BEIJING).isoformat(timespec="seconds")
        print(f"[poll {index + 1}/{count}] {timestamp}", flush=True)
        read = subprocess.run([sys.executable, __file__, "fetch"], env=reader_env)
        if read.returncode == 0:
            main(mode)
        elif index + 1 == count:
            raise SystemExit("Public feed read failed on the last check")
        else:
            print("::warning::Read failed. Keeping the previous state for the next check.")
        if index + 1 < count:
            # Measure start to start so reading and sending do not add to the minute.
            time.sleep(max(0, 60 - (time.monotonic() - started)))


if __name__ == "__main__":
    if sys.argv[1] == "workflow":
        run_checks(sys.argv[2])
    elif sys.argv[1] == "windows-bark":
        windows_notice(os.environ["RELEASE_SIGNAL"])
    else:
        main(sys.argv[1])

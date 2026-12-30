"""One Windows Task Scheduler tick. Device credentials stay in Actions."""
import datetime as dt
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

if __name__ == "__main__":
    # Runtime settings are local to the Windows account. They never enter the Fork.
    os.chdir(Path(__file__).resolve().parent)
    settings = json.loads(Path("windows-settings.json").read_text(encoding="utf-8-sig"))
    for name in ("CITIES", "TYPE", "VISABIDA", "GH_EXE", "RELAY_REPO"):
        os.environ["VISA_" + name] = settings[name]
    os.environ.pop("VISA_BARK_KEY", None)
    os.environ["VISA_STATE"] = str(Path("state.json").resolve())

import monitor
import scheduled
import visabida


def write_json(path, data):
    temp = path.with_suffix(".pending")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def github(args, payload=None):
    """Use the signed-in user's gh credential helper. Do not log request data."""
    response = subprocess.run(
        [os.environ["VISA_GH_EXE"], "api", *args],
        input=json.dumps(payload) if payload is not None else None,
        capture_output=True, text=True, encoding="utf-8", timeout=12,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env=dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1"),
    )
    if response.returncode:
        raise RuntimeError("GitHub request failed; check gh auth status or network")
    return json.loads(response.stdout or "{}")


def actions_path():
    repo = os.environ["VISA_RELAY_REPO"]
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("Invalid deployment repository")
    return f"repos/{repo}/actions"


def request_backup(status, health_path, now):
    """After two consecutive failed live reads, request five cloud checks."""
    health = json.loads(health_path.read_text(encoding="utf-8")) if health_path.exists() else {}
    if status["read"] == "ok":
        if health.get("misses"):
            health["misses"] = 0
            write_json(health_path, health)
        return
    health["misses"] = health.get("misses", 0) + 1
    write_json(health_path, health)
    if health["misses"] < 2 or now < health.get("next_backup", 0):
        return
    flow = actions_path() + "/workflows/monitor.yml/dispatches"
    result = github(["--method", "POST", flow, "--input", "-"],
                    {"ref": "main", "inputs": {"mode": "monitor"}})
    health["next_backup"] = now + 300
    status["backup"] = result.get("workflow_run_id") or "accepted"
    write_json(health_path, health)
    logging.info("Requested five cloud checks, run=%s", status["backup"])


def deliver(queue, path, now):
    """Send via workflow_dispatch only for a new signal, with durable retry on failure."""
    if not queue:
        return
    base = actions_path()
    flow = f"{base}/workflows/windows-bark.yml"
    # Confirm previous submissions on later ticks, without blocking the next scrape.
    for item in list(queue):
        run_id = item.get("run_id")
        if not run_id and item.get("submitted"):
            recent = github([f"{flow}/runs?event=workflow_dispatch&per_page=30"])
            name = "Windows signal " + item["id"]
            run_id = next((r["id"] for r in recent["workflow_runs"]
                           if r.get("display_title") == name), None)
            if not run_id and now - item["submitted"] < 180:
                continue
            if run_id:
                item["run_id"] = int(run_id)
                write_json(path, queue)
        if run_id:
            status = github([f"{base}/runs/{int(run_id)}"])
            if status["status"] != "completed":
                continue
            if status["conclusion"] == "success":
                logging.info("Bark delivery confirmed, run=%s", run_id)
                queue.remove(item)
                write_json(path, queue)
                continue
            logging.warning("Delivery failed, run=%s; retry pending", run_id)
            item.pop("run_id", None)
            item.pop("submitted", None)
            write_json(path, queue)
        if now < item.get("retry_after", 0):
            continue
        item["retry_after"] = now + 180
        item["submitted"] = now
        write_json(path, queue)
        request = {"ref": "main", "inputs": {"notice_id": item["id"], "signal": item["signal"]}}
        result = github(["--method", "POST", f"{flow}/dispatches", "--input", "-"], request)
        if result.get("workflow_run_id"):
            item["run_id"] = int(result["workflow_run_id"])
        write_json(path, queue)
        logging.info("Queued Bark delivery, run=%s", item.get("run_id", "pending"))
        break


def check(store, started):
    """Run the exact cloud filter but keep local history outside the checkout."""
    reader = os.environ.copy()
    reader.pop("VISA_BARK_KEY", None)
    worker = Path(sys.executable).with_name("python.exe")
    proc = subprocess.run([str(worker), str(Path(scheduled.__file__).resolve()), "fetch"],
                          env=reader, capture_output=True, encoding="utf-8", errors="replace",
                          timeout=40, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode:
        raise RuntimeError("Both feeds unavailable or reader failed")
    current = json.loads(scheduled.FEED.read_text(encoding="utf-8"))
    if not current:
        raise RuntimeError("No usable public feed")
    state = monitor.load_state()
    prior = state.setdefault("signals", {})
    hits = scheduled.new_signals(current, prior)
    if hits:
        queue = json.loads(store.read_text(encoding="utf-8")) if store.exists() else []
        queue.append({"id": uuid.uuid4().hex, "signal": json.dumps(hits, separators=(",", ":"))})
        write_json(store, queue)
    prior.update(current)
    scheduled.record_interval(state, started)
    state["last_checked"] = dt.datetime.now(visabida.BEIJING).isoformat(timespec="seconds")
    write_json(monitor.STATE_FILE, state)
    counts = {key: len(days) for key, days in current.items()}
    return {"sources": counts, "new": len(hits)}


def run():
    started = dt.datetime.now(visabida.BEIJING)
    folder = Path.cwd()
    scheduled.check_target()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[RotatingFileHandler(folder / "checks.log", maxBytes=2_000_000,
                                                      backupCount=2, encoding="utf-8")])
    queue_file = folder / "outbox.json"
    log_file = folder / "checks.jsonl"
    status = {"started": started.isoformat(timespec="seconds")}
    try:
        status.update(check(queue_file, started))
        status["read"] = "ok" if "QMQ" in status["sources"] else "degraded"
    except Exception as exc:
        status["read"] = "failed"
        status["error"] = type(exc).__name__
        logging.error("Feed check failed: %s", type(exc).__name__)
    if queue_file.exists():
        try:
            queue = json.loads(queue_file.read_text(encoding="utf-8"))
            deliver(queue, queue_file, time.time())
            status["pending"] = len(queue)
        except Exception as exc:
            status["delivery"] = "failed"
            logging.error("Delivery deferred: %s", type(exc).__name__)
    try:
        request_backup(status, folder / "health.json", time.time())
    except Exception as exc:
        status["backup"] = "unavailable"
        logging.error("Cloud backup unavailable: %s", type(exc).__name__)
    status["ended"] = dt.datetime.now(visabida.BEIJING).isoformat(timespec="seconds")
    if log_file.exists() and log_file.stat().st_size > 4_000_000:
        log_file.replace(folder / "checks.previous.jsonl")
    with log_file.open("a", encoding="utf-8") as log:
        log.write(json.dumps(status) + "\n")
    logging.info("Read %s; %s new dates", status["read"], status.get("new", 0))
    return 1 if status["read"] != "ok" or status.get("delivery") else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--test-relay"]:
        test_file = Path("test-delivery.json")
        test_queue = [{"id": uuid.uuid4().hex, "signal": "test"}]
        deliver(test_queue, test_file, time.time())
        for _ in range(18):
            time.sleep(5)
            deliver(test_queue, test_file, time.time())
            if not test_queue:
                print("Windows to GitHub to Bark: delivery confirmed")
                break
        else:
            raise SystemExit("Delivery unconfirmed. Check Windows monitor runs.")
    else:
        sys.exit(run())

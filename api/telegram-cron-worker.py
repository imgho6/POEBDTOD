"""Authenticated Vercel entrypoint for the complete PoltavaLight bot cycle."""
import hashlib
import importlib.util
import json
import os
import sys
import time
import traceback
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
os.environ.setdefault("TELEGRAM_SCHEDULES_DIR", "/tmp/poltava-schedules")
os.environ.setdefault("TELEGRAM_STATE_PATH", "/tmp/poltava-schedules/telegram-state.json")
os.environ.setdefault("TELEGRAM_MONITOR_STATE_PATH", "/tmp/poltava-schedules/monitor-state.json")
os.environ.setdefault("TELEGRAM_CHAT_ID", "@PoltavaLight")
os.environ.setdefault("TELEGRAM_BOUNDARY_ADVANCE_SECONDS", "0")
os.environ.setdefault("TELEGRAM_SKIP_TESTS", "1")
KYIV = ZoneInfo("Europe/Kyiv")
SCHEDULE_DIR = Path(os.environ["TELEGRAM_SCHEDULES_DIR"])
UPSTREAM = "https://raw.githubusercontent.com/yaroslav2901/OE_OUTAGE_DATA/main/data/Poltavaoblenergo.json"


def json_response(handler, status, payload):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def bot_db():
    import bot_db as database
    return database


def source_date(timestamp):
    return datetime.fromtimestamp(int(timestamp), KYIV).date().isoformat()


def expand_hour(value, previous=None):
    if value == "yes":
        return ["on", "on"]
    if value == "no":
        return ["off", "off"]
    if value == "first":
        return ["off", "on"]
    if value == "second":
        return ["on", "off"]
    if value == "mfirst":
        return ["switching", "on"]
    if value == "msecond":
        previous_second = expand_hour(previous)[1] if previous else "on"
        return ["off" if previous_second == "off" else "on", "switching"]
    raise ValueError("Unknown outage status in upstream schedule: " + str(value))


def convert_payload(payload, date_key):
    data = payload.get("fact", {}).get("data", {})
    timestamp = next((key for key in data if source_date(key) == date_key), None)
    if not timestamp:
        raise ValueError("Upstream schedule not published for " + date_key)
    source_queues = data[timestamp]
    queues = {}
    for group in range(1, 7):
        for sub in (1, 2):
            name = f"{group}.{sub}"
            source = source_queues.get("GPV" + name)
            if not isinstance(source, dict):
                raise ValueError("Missing queue " + name + " for " + date_key)
            slots = []
            for hour in range(1, 25):
                slots.extend(expand_hour(source.get(str(hour)), source.get(str(hour - 1)) if hour > 1 else None))
            if len(slots) != 48:
                raise ValueError("Invalid slot count for " + name)
            queues[name] = slots
    return {
        "date": date_key,
        "fetchedAt": payload.get("lastUpdated") or datetime.now(KYIV).isoformat(),
        "queues": queues,
        "source": "OE_OUTAGE_DATA",
    }


def persist_schedule(schedule):
    SCHEDULE_DIR.mkdir(parents=True, exist_ok=True)
    path = SCHEDULE_DIR / (schedule["date"] + ".json")
    path.write_text(json.dumps(schedule, ensure_ascii=False), encoding="utf-8")
    bot_db().save_runtime_state("schedule:" + schedule["date"], schedule)


def restore_schedule_cache(dates):
    SCHEDULE_DIR.mkdir(parents=True, exist_ok=True)
    db = bot_db()
    restored = 0
    for date_key in dates:
        value = db.load_runtime_state("schedule:" + date_key, None)
        if isinstance(value, dict) and value.get("date") == date_key:
            (SCHEDULE_DIR / (date_key + ".json")).write_text(
                json.dumps(value, ensure_ascii=False), encoding="utf-8"
            )
            restored += 1
    return restored


PARSER_API = "https://parsing-energo.vercel.app/api/schedules/poltava"


def fetch_json(url, label, timeout=18):
    parsed = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    query.append(("_cacheBust", str(int(time.time() * 1000))))
    request_url = urllib.parse.urlunsplit((
        parsed.scheme, parsed.netloc, parsed.path,
        urllib.parse.urlencode(query), parsed.fragment
    ))
    request = urllib.request.Request(
        request_url,
        headers={
            "User-Agent": "PoltavaLight-Vercel/1.0",
            "Cache-Control": "no-cache, no-store",
            "Pragma": "no-cache",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(label + " did not return a JSON object")
    return payload


def convert_parser_payload(payload, date_key):
    if payload.get("regionSlug") != "poltava":
        raise ValueError("Parser returned an unexpected region")
    if payload.get("dateLabel") != date_key:
        raise ValueError(
            "Parser schedule date mismatch: expected " + date_key
            + ", received " + str(payload.get("dateLabel"))
        )
    if payload.get("emergency"):
        raise ValueError("Parser reports emergency shutdowns; refusing to publish this as a planned schedule")

    source_queues = payload.get("queues")
    if not isinstance(source_queues, dict):
        raise ValueError("Parser response has no queues object")

    queues = {}
    for group in range(1, 7):
        for sub in (1, 2):
            name = f"{group}.{sub}"
            source = source_queues.get("GPV" + name)
            if not isinstance(source, dict):
                raise ValueError("Parser response is missing queue " + name)
            slots = []
            for hour in range(1, 25):
                value = source.get(str(hour))
                previous = source.get(str(hour - 1)) if hour > 1 else None
                slots.extend(expand_hour(value, previous))
            if len(slots) != 48:
                raise ValueError("Parser returned an invalid slot count for " + name)
            queues[name] = slots

    return {
        "date": date_key,
        "fetchedAt": payload.get("fetchedAt") or datetime.now(KYIV).isoformat(),
        "queues": queues,
        "source": "parsing-energo",
    }


def refresh_schedules(dates):
    updated = 0
    legacy_payload = None

    for index, date_key in enumerate(dates):
        schedule = None

        # The central parser is the primary source for today's Poltava schedule.
        # Its public API currently exposes only the current day, not tomorrow.
        if index == 0:
            try:
                parser_payload = fetch_json(PARSER_API, "parsing-energo", timeout=12)
                schedule = convert_parser_payload(parser_payload, date_key)
                print(
                    "Schedule " + date_key + " loaded from parsing-energo"
                    + " (source kind: " + str(parser_payload.get("sourceKind", "unknown")) + ")"
                )
            except Exception as error:
                print("parsing-energo unavailable or invalid; using legacy fallback:", str(error))

        # Keep the existing OE_OUTAGE_DATA feed as a temporary fallback and
        # as the source for tomorrow until the parser API exposes future dates.
        if schedule is None:
            try:
                if legacy_payload is None:
                    legacy_payload = fetch_json(UPSTREAM, "OE_OUTAGE_DATA")
                schedule = convert_payload(legacy_payload, date_key)
                print("Schedule " + date_key + " loaded from OE_OUTAGE_DATA fallback")
            except Exception as error:
                print("Schedule unavailable:", str(error))
                bot_db().delete_runtime_state("schedule:" + date_key)
                (SCHEDULE_DIR / (date_key + ".json")).unlink(missing_ok=True)
                continue

        persist_schedule(schedule)
        updated += 1

    if not updated:
        raise RuntimeError("Neither parsing-energo nor the legacy schedule feed returned valid data")
    return updated


def call_script(name, filename, args=None):
    module = load_module(name, filename)
    old_argv = sys.argv
    try:
        sys.argv = [filename] + (args or [])
        module.main()
    finally:
        sys.argv = old_argv


def module_enabled(admin, key):
    return bool(admin.is_enabled(key))


def run_cycle():
    started = datetime.now(KYIV)
    now = started
    dates = [now.date().isoformat(), (now.date() + timedelta(days=1)).isoformat()]
    db = bot_db()
    restored = restore_schedule_cache(dates)
    refresh_status = "success"
    try:
        updated = refresh_schedules(dates)
    except Exception as error:
        refresh_status = "failure"
        updated = 0
        print("Schedule refresh failed; using durable Neon cache:", str(error))
    admin = load_module("telegram_admin", "telegram-admin.py")
    results = {}

    if refresh_status == "success" and module_enabled(admin, "schedules"):
        try:
            call_script("telegram_schedules_publish", "telegram-schedules.py")
            results["schedule_publish"] = "success"
        except Exception as error:
            results["schedule_publish"] = "failure"
            print("Schedule-change publication failed:", str(error))
    else:
        results["schedule_publish"] = "skipped"

    # Half-hour forecasts run in a separate worker with an independent lock.
    # Do not run them here: refresh/news/monitor work must never delay publication.
    results["status_forecast"] = "delegated"

    try:
        if module_enabled(admin, "news"):
            call_script("telegram_editorial", "telegram-editorial.py")
            results["editorial"] = "success"
        else:
            results["editorial"] = "skipped"
    except Exception as error:
        results["editorial"] = "failure"
        print("Editorial module failed:", str(error))

    try:
        admin.dispatch_due()
        results["scheduled_posts"] = "success"
    except Exception as error:
        results["scheduled_posts"] = "failure"
        print("Scheduled posts failed:", str(error))

    try:
        if module_enabled(admin, "monitor"):
            os.environ["TELEGRAM_CHAT_ID"] = "-1003570758649"
            os.environ["REFRESH_STATUS"] = refresh_status
            os.environ["SCHEDULE_PUBLISH_STATUS"] = results["schedule_publish"]
            os.environ["EDITORIAL_STATUS"] = results["editorial"]
            os.environ["SCHEDULE_PUBLISH_RESULT"] = (
                "published" if results["schedule_publish"] == "success" else "no-change"
            )
            os.environ["WORKFLOW_EVENT_NAME"] = "vercel-cron"
            call_script("telegram_monitor", "telegram-monitor.py")
            results["monitor"] = "success"
        else:
            results["monitor"] = "skipped"
    except Exception as error:
        results["monitor"] = "failure"
        print("Monitoring failed:", str(error))
    finally:
        os.environ["TELEGRAM_CHAT_ID"] = "@PoltavaLight"

    completed = datetime.now(KYIV)
    db.save_runtime_state("vercel-scheduler-heartbeat", {
        "startedAt": started.isoformat(),
        "completedAt": completed.isoformat(),
        "refresh": refresh_status,
        "cacheRestored": restored,
        "schedulesUpdated": updated,
        "tasks": results,
    })
    return {
        "ok": all(value not in ("failure",) for value in results.values()),
        "startedAt": started.isoformat(),
        "completedAt": completed.isoformat(),
        "refresh": refresh_status,
        "cacheRestored": restored,
        "schedulesUpdated": updated,
        "tasks": results,
    }


def forecast_boundary_wait_seconds(now, max_wait_seconds=46):
    """Return 0 for a recent boundary, a short wait for a pre-trigger, or None."""
    seconds_into_half_hour = (
        (now.minute % 30) * 60 + now.second + now.microsecond / 1_000_000
    )
    # The :00/:30 invocation is a safety net if the :29/:59 pre-trigger misses.
    if seconds_into_half_hour <= 59:
        return 0

    seconds_until_boundary = 1800 - seconds_into_half_hour
    return seconds_until_boundary if seconds_until_boundary <= max_wait_seconds else None


def wait_for_forecast_boundary():
    """
    Align the fast worker to the next :00/:30 boundary.

    Cron-job.org invokes once per minute. The :29/:59 invocation can wait
    briefly for the boundary; the :00/:30 invocation is the fallback.
    """
    now = datetime.now(KYIV)
    wait_seconds = forecast_boundary_wait_seconds(now)
    if wait_seconds == 0:
        seconds_into_half_hour = (
            (now.minute % 30) * 60 + now.second + now.microsecond / 1_000_000
        )
        print(
            f"Fast forecast dispatch: {seconds_into_half_hour:.1f} s after "
            "the half-hour boundary; publishing immediately."
        )
        return now

    if wait_seconds is not None:
        seconds_until_boundary = wait_seconds
    else:
        seconds_until_boundary = 1800 - (
            (now.minute % 30) * 60 + now.second + now.microsecond / 1_000_000
        )
    if wait_seconds is not None:
        print(
            f"Fast forecast dispatch: waiting {seconds_until_boundary:.1f} s "
            "for the next :00/:30 boundary."
        )
        time.sleep(max(0, seconds_until_boundary))
        aligned = datetime.now(KYIV)
        print(
            f"Fast forecast boundary reached at {aligned:%H:%M:%S} Europe/Kyiv."
        )
        return aligned

    next_boundary = now.replace(
        minute=(now.minute // 30) * 30, second=0, microsecond=0
    ) + timedelta(minutes=30)
    print(
        f"Fast forecast skipped at {now:%H:%M:%S}; next boundary is "
        f"{next_boundary:%H:%M:%S}, outside the dispatch window."
    )
    return None


def run_fast_forecast():
    """Публікує прогноз окремо від повного циклу, синхронізуючись із :00/:30."""
    started = datetime.now(KYIV)
    aligned = wait_for_forecast_boundary()
    if aligned is None:
        return {
            "ok": True,
            "skipped": "outside half-hour dispatch window",
            "startedAt": started.isoformat(),
        }

    # Restore the newest cached schedule only after the boundary wait. The
    # full worker gets time to refresh today's schedule while this worker waits.
    started = aligned
    dates = [started.date().isoformat(), (started.date() + timedelta(days=1)).isoformat()]
    restored = restore_schedule_cache(dates)
    today_schedule = SCHEDULE_DIR / (dates[0] + ".json")
    if not today_schedule.exists():
        raise RuntimeError("Немає кешованого графіка на сьогодні; швидкий прогноз пропущено")
    admin = load_module("telegram_admin_fast_forecast", "telegram-admin.py")
    if not module_enabled(admin, "schedules"):
        return {"ok": True, "skipped": "schedules module disabled", "cacheRestored": restored}
    previous_status_state = os.environ.get("TELEGRAM_STATUS_ONLY_STATE")
    os.environ["TELEGRAM_STATUS_ONLY_STATE"] = "1"
    try:
        call_script("telegram_schedules_fast_forecast", "telegram-schedules.py", ["--status-only"])
    finally:
        if previous_status_state is None:
            os.environ.pop("TELEGRAM_STATUS_ONLY_STATE", None)
        else:
            os.environ["TELEGRAM_STATUS_ONLY_STATE"] = previous_status_state
    completed = datetime.now(KYIV)
    result = {
        "ok": True,
        "startedAt": started.isoformat(),
        "completedAt": completed.isoformat(),
        "cacheRestored": restored,
    }
    bot_db().save_runtime_state("vercel-fast-forecast-heartbeat", result)
    return result


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            heartbeat = bot_db().load_runtime_state("vercel-scheduler-heartbeat", None)
            json_response(self, 200, {"ok": True, "service": "poltava-light-scheduler", "lastRun": heartbeat})
        except Exception as error:
            json_response(self, 503, {"ok": False, "error": str(error)[:300]})

    def do_POST(self):
        secret = os.environ.get("CRON_SECRET", "")
        if not secret or self.headers.get("Authorization") != "Bearer " + secret:
            json_response(self, 401, {"ok": False, "error": "Unauthorized"})
            return
        try:
            mode = self.headers.get("X-Scheduler-Mode", "full")
            lock_keys = {"full": 742019261, "forecast": 742019262}
            lock_key = lock_keys.get(mode)
            if lock_key is None:
                json_response(self, 400, {"ok": False, "error": "Unsupported scheduler mode"})
                return

            import psycopg
            database_url = os.environ.get("NEON_DATABASE_URL", "")
            if not database_url:
                raise RuntimeError("NEON_DATABASE_URL is required")
            with psycopg.connect(database_url, connect_timeout=5) as lock_conn:
                locked = lock_conn.execute(
                    "SELECT pg_try_advisory_lock(%s)",
                    (lock_key,),
                ).fetchone()[0]
                if not locked:
                    json_response(self, 202, {
                        "ok": True,
                        "mode": mode,
                        "skipped": "another run of this mode is still running",
                    })
                    return

                try:
                    result = run_fast_forecast() if mode == "forecast" else run_cycle()
                finally:
                    lock_conn.execute("SELECT pg_advisory_unlock(%s)", (lock_key,))
            json_response(self, 200 if result["ok"] else 207, result)
        except Exception as error:
            print("Fatal scheduler error:", traceback.format_exc())
            json_response(self, 500, {"ok": False, "error": str(error)[:500]})

    def log_message(self, fmt, *args):
        print("[telegram-cron]", fmt % args)

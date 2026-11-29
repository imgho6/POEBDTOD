"""Direct Telegram webhook receiver; admin updates are handled inside Vercel."""
import hashlib
import importlib.util
import json
import os
import sys
import traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
ADMIN_ID = 1234960363


def respond(handler, status, value):
    body = json.dumps(value, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def load_userbot():
    spec = importlib.util.spec_from_file_location("telegram_userbot", SCRIPTS / "telegram-userbot.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_admin():
    spec = importlib.util.spec_from_file_location("telegram_admin", SCRIPTS / "telegram-admin.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        respond(self, 200, {"ok": True, "service": "telegram-admin-webhook"})

    def do_POST(self):
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        if not token:
            respond(self, 503, {"ok": False, "error": "Telegram bot is not configured"})
            return
        expected = hashlib.sha256(
            (token + ":poltava-light-telegram-webhook-v1").encode("utf-8")
        ).hexdigest()
        if self.headers.get("X-Telegram-Bot-Api-Secret-Token") != expected:
            respond(self, 401, {"ok": False, "error": "Unauthorized"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 1024 * 1024:
                respond(self, 400, {"ok": False, "error": "Invalid update size"})
                return
            update = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(update, dict):
                respond(self, 400, {"ok": False, "error": "Invalid Telegram update"})
                return
            sender = (
                (update.get("callback_query") or {}).get("from", {}).get("id")
                or (update.get("message") or {}).get("from", {}).get("id")
            )
            if sender == ADMIN_ID:
                os.environ["TELEGRAM_UPDATE_JSON"] = json.dumps(update, ensure_ascii=False)
                old_argv = sys.argv
                try:
                    sys.argv = ["telegram-admin.py"]
                    load_admin().main()
                finally:
                    sys.argv = old_argv
                    os.environ.pop("TELEGRAM_UPDATE_JSON", None)
                respond(self, 200, {"ok": True, "route": "admin"})
                return
            result = load_userbot().main(update)
            respond(self, 200, {"ok": True, **(result or {}), "route": "users"})
        except Exception as error:
            print("Telegram admin webhook failed:", traceback.format_exc())
            respond(self, 500, {"ok": False, "error": str(error)[:400]})

    def log_message(self, fmt, *args):
        print("[telegram-admin-webhook]", fmt % args)

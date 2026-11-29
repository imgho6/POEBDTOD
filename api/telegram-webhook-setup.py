"""Idempotently point the Telegram bot webhook at the Vercel-native admin handler."""
import hashlib
import json
import os
import urllib.request
from http.server import BaseHTTPRequestHandler

WEBHOOK_URL = "https://poltava-light-scheduler-lake.vercel.app/api/telegram-admin"


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        if not token:
            self.send_response(503)
            self.end_headers()
            self.wfile.write(b"TELEGRAM_BOT_TOKEN is not configured")
            return
        secret = hashlib.sha256(
            (token + ":poltava-light-telegram-webhook-v1").encode("utf-8")
        ).hexdigest()
        payload = json.dumps({
            "url": WEBHOOK_URL,
            "secret_token": secret,
            "allowed_updates": ["message", "callback_query"],
            "drop_pending_updates": False,
        }).encode("utf-8")
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/setWebhook",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                result = json.loads(response.read().decode("utf-8"))
            if not result.get("ok"):
                raise RuntimeError(str(result.get("description", "Telegram rejected setWebhook")))
            body = json.dumps({
                "ok": True,
                "webhook": WEBHOOK_URL,
                "description": result.get("description", "Webhook was configured"),
            }).encode("utf-8")
            self.send_response(200)
        except Exception as error:
            body = json.dumps({"ok": False, "error": str(error)[:300]}).encode("utf-8")
            self.send_response(502)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        print("[telegram-webhook-setup]", fmt % args)

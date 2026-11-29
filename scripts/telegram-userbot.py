"""Public PoltavaLight Telegram bot for personal outage schedules."""
import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import bot_db

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
KYIV = ZoneInfo("Europe/Kyiv")
SITE_URL = "https://prosvitlo.pp.ua/poltava"
API_URL = "https://prosvitlo.pp.ua/api/schedule"
ADMIN_ID = 1234960363


def telegram(method, payload):
    if not TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured")
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{TOKEN}/{method}",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram API {method}: HTTP {error.code}: {detail[:300]}") from error
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API {method}: {result}")
    return result.get("result")


def ensure_user_schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS bot_user_profiles (
            telegram_user_id BIGINT PRIMARY KEY,
            chat_id BIGINT NOT NULL,
            username TEXT,
            first_name TEXT,
            queue TEXT,
            active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS bot_user_updates (
            update_id BIGINT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'processing',
            received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            processed_at TIMESTAMPTZ
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS bot_user_profiles_queue_idx ON bot_user_profiles(queue) WHERE active = TRUE")


def queue_keyboard():
    rows = []
    for group in range(1, 7):
        rows.append([
            {"text": f"{group}.1", "callback_data": f"queue:{group}.1"},
            {"text": f"{group}.2", "callback_data": f"queue:{group}.2"},
        ])
    rows.append([{"text": "🌐 Сайт Світло.ua", "url": SITE_URL}])
    return {"inline_keyboard": rows}


def main_keyboard():
    return {"inline_keyboard": [
        [{"text": "📅 Сьогодні", "callback_data": "show:today"},
         {"text": "📅 Завтра", "callback_data": "show:tomorrow"}],
        [{"text": "⏱ Найближчий інтервал", "callback_data": "show:next"}],
        [{"text": "🔁 Змінити підчергу", "callback_data": "choose_queue"},
         {"text": "⚙️ Мої налаштування", "callback_data": "settings"}],
        [{"text": "🌐 Відкрити сайт", "url": SITE_URL}],
    ]}


def profile(conn, user, chat_id):
    conn.execute("""
        INSERT INTO bot_user_profiles
          (telegram_user_id, chat_id, username, first_name, updated_at)
        VALUES (%s, %s, %s, %s, NOW())
        ON CONFLICT (telegram_user_id) DO UPDATE SET
          chat_id = EXCLUDED.chat_id,
          username = EXCLUDED.username,
          first_name = EXCLUDED.first_name,
          active = TRUE,
          updated_at = NOW()
    """, (int(user["id"]), int(chat_id), user.get("username"), user.get("first_name")))


def get_queue(conn, user_id):
    row = conn.execute(
        "SELECT queue FROM bot_user_profiles WHERE telegram_user_id=%s AND active=TRUE",
        (int(user_id),),
    ).fetchone()
    return row[0] if row else None


def schedule_for(date_key):
    # Prefer the canonical public API, then fall back to the durable Neon cache.
    try:
        query = urllib.parse.urlencode({"date": date_key})
        request = urllib.request.Request(
            f"{API_URL}?{query}",
            headers={"User-Agent": "PoltavaLightTelegramBot/1.0"},
        )
        with urllib.request.urlopen(request, timeout=8) as response:
            data = json.loads(response.read().decode("utf-8"))
        if data.get("date") == date_key and isinstance(data.get("queues"), dict):
            return data
    except Exception as error:
        print(f"Public schedule API unavailable for {date_key}: {error}")
    try:
        cached = bot_db.load_runtime_state("schedule:" + date_key, None)
        if isinstance(cached, dict) and cached.get("date") == date_key:
            return cached
    except Exception as error:
        print(f"Neon schedule cache unavailable for {date_key}: {error}")
    return None


def status_label(value):
    return {"on": "🟢 Є світло", "off": "🔴 Немає світла", "switching": "🟡 Перехідний період"}.get(value, "⚪ Невідомо")


def ranges_for(values):
    ranges = []
    start = 0
    for index in range(1, len(values) + 1):
        if index == len(values) or values[index] != values[start]:
            ranges.append((start, index, values[start]))
            start = index
    return ranges


def slot_time(index):
    hour, half = divmod(index, 2)
    return f"{hour:02d}:{'30' if half else '00'}"


def show_schedule(chat_id, queue, day):
    now = datetime.now(KYIV)
    date = now.date() + (timedelta(days=1) if day == "tomorrow" else timedelta())
    date_key = date.isoformat()
    schedule = schedule_for(date_key)
    if not schedule:
        telegram("sendMessage", {
            "chat_id": chat_id,
            "text": f"Графік на {date:%d.%m.%Y} поки недоступний. Спробуй трохи пізніше або відкрий сайт.",
            "reply_markup": main_keyboard(),
        })
        return
    values = schedule.get("queues", {}).get(queue)
    if not isinstance(values, list) or len(values) != 48:
        telegram("sendMessage", {"chat_id": chat_id, "text": f"У кеші немає коректного графіка для підчерги {queue}.", "reply_markup": main_keyboard()})
        return
    lines = [f"📅 <b>Графік {queue} на {date:%d.%m.%Y}</b>", ""]
    for start, end, value in ranges_for(values):
        lines.append(f"{slot_time(start)}–{slot_time(end)}  {status_label(value)}")
    lines.extend(["", f"Дані: <i>{html.escape(str(schedule.get('fetchedAt') or 'час оновлення невідомий'))}</i>"])
    telegram("sendMessage", {
        "chat_id": chat_id,
        "text": "\n".join(lines),
        "parse_mode": "HTML",
        "reply_markup": main_keyboard(),
        "disable_web_page_preview": True,
    })


def show_next(chat_id, queue):
    now = datetime.now(KYIV)
    boundary_minute = (now.minute // 30) * 30
    index = (now.hour * 2) + (1 if boundary_minute == 30 else 0)
    current_start = now.replace(minute=boundary_minute, second=0, microsecond=0)
    date_key = now.date().isoformat()
    if index >= 48:
        date_key = (now.date() + timedelta(days=1)).isoformat()
        index = 0
        current_start = current_start + timedelta(minutes=30)
    schedule = schedule_for(date_key)
    values = (schedule or {}).get("queues", {}).get(queue)
    if not isinstance(values, list) or len(values) != 48:
        telegram("sendMessage", {"chat_id": chat_id, "text": "Не вдалося отримати найближчий інтервал. Спробуй пізніше.", "reply_markup": main_keyboard()})
        return
    value = values[index]
    end_index = index + 1
    while end_index < 48 and values[end_index] == value:
        end_index += 1
    end_time = current_start + timedelta(minutes=30 * (end_index - index))
    telegram("sendMessage", {
        "chat_id": chat_id,
        "text": (
            f"⏱ <b>Підчерга {queue}</b>\n\n"
            f"Зараз: {status_label(value)}\n"
            f"Інтервал: {current_start:%H:%M}–{end_time:%H:%M}\n"
            f"Дата: {current_start:%d.%m.%Y}"
        ),
        "parse_mode": "HTML",
        "reply_markup": main_keyboard(),
    })


def send_home(chat_id, queue=None):
    if queue:
        text = (
            f"Твоя підчерга: <b>{html.escape(queue)}</b>\n\n"
            "Можеш переглянути графік на сьогодні або завтра, "
            "дізнатися найближчий інтервал чи змінити підчергу."
        )
    else:
        text = (
            "👋 <b>Вітаю у боті Світло.ua!</b>\n\n"
            "Обери свою підчергу, щоб отримувати графік саме для неї. "
            "Після вибору зможеш запитувати графік на сьогодні й завтра."
        )
    telegram("sendMessage", {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "reply_markup": main_keyboard() if queue else queue_keyboard(),
    })


def handle_callback(update):
    query = update.get("callback_query") or {}
    user = query.get("from") or {}
    message = query.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    data = str(query.get("data") or "")
    if not user.get("id") or not chat_id:
        return
    telegram("answerCallbackQuery", {"callback_query_id": query.get("id")})
    with bot_db.connection() as conn:
        if conn is None:
            raise RuntimeError("Neon database unavailable")
        ensure_user_schema(conn)
        profile(conn, user, chat_id)
        if data == "choose_queue":
            telegram("sendMessage", {"chat_id": chat_id, "text": "Обери свою підчергу:", "reply_markup": queue_keyboard()})
        elif data.startswith("queue:"):
            queue = data.split(":", 1)[1]
            if not re.fullmatch(r"[1-6]\.[12]", queue):
                return
            conn.execute("UPDATE bot_user_profiles SET queue=%s, updated_at=NOW() WHERE telegram_user_id=%s", (queue, int(user["id"])))
            send_home(chat_id, queue)
        elif data == "settings":
            queue = get_queue(conn, user["id"])
            telegram("sendMessage", {
                "chat_id": chat_id,
                "text": (
                    "<b>⚙️ Мої налаштування</b>\n\n"
                    f"Підчерга: <b>{html.escape(queue or 'не вибрана')}</b>\n"
                    "Керування сповіщеннями додамо окремо після перевірки базових команд."
                ),
                "parse_mode": "HTML",
                "reply_markup": main_keyboard(),
            })
        elif data.startswith("show:"):
            queue = get_queue(conn, user["id"])
            if not queue:
                send_home(chat_id)
            elif data == "show:today":
                show_schedule(chat_id, queue, "today")
            elif data == "show:tomorrow":
                show_schedule(chat_id, queue, "tomorrow")
            elif data == "show:next":
                show_next(chat_id, queue)


def handle_message(update):
    message = update.get("message") or {}
    chat = message.get("chat") or {}
    user = message.get("from") or {}
    if chat.get("type") != "private" or not user.get("id"):
        return
    chat_id = chat.get("id")
    text = (message.get("text") or "").strip()
    command = (text.split()[0].split("@")[0].lower() if text.startswith("/") else "")
    with bot_db.connection() as conn:
        if conn is None:
            raise RuntimeError("Neon database unavailable")
        ensure_user_schema(conn)
        profile(conn, user, chat_id)
        queue = get_queue(conn, user["id"])
        if command in ("/start", "/help"):
            send_home(chat_id, queue)
        elif command == "/queue":
            telegram("sendMessage", {"chat_id": chat_id, "text": "Обери підчергу:", "reply_markup": queue_keyboard()})
        elif command == "/myqueue":
            telegram("sendMessage", {"chat_id": chat_id, "text": f"Твоя підчерга: {queue or 'ще не вибрана'}", "reply_markup": main_keyboard() if queue else queue_keyboard()})
        elif command == "/today":
            show_schedule(chat_id, queue, "today") if queue else send_home(chat_id)
        elif command == "/tomorrow":
            show_schedule(chat_id, queue, "tomorrow") if queue else send_home(chat_id)
        elif command == "/next":
            show_next(chat_id, queue) if queue else send_home(chat_id)
        elif command == "/settings":
            telegram("sendMessage", {"chat_id": chat_id, "text": f"Поточна підчерга: {queue or 'не вибрана'}", "reply_markup": main_keyboard()})
        elif command == "/stop":
            conn.execute("UPDATE bot_user_profiles SET active=FALSE, updated_at=NOW() WHERE telegram_user_id=%s", (int(user["id"]),))
            telegram("sendMessage", {"chat_id": chat_id, "text": "Ти вимкнув персональні функції бота. Щоб повернутися, надішли /start."})
        elif command:
            telegram("sendMessage", {"chat_id": chat_id, "text": "Команди: /start, /today, /tomorrow, /next, /myqueue, /queue, /settings, /stop"})
        elif not queue:
            send_home(chat_id)


def main(update):
    update_id = update.get("update_id")
    if update_id is None:
        raise ValueError("Telegram update_id is missing")
    with bot_db.connection() as conn:
        if conn is None:
            raise RuntimeError("Neon database unavailable")
        ensure_user_schema(conn)
        claimed = conn.execute("""
            INSERT INTO bot_user_updates(update_id, status)
            VALUES (%s, 'processing')
            ON CONFLICT (update_id) DO UPDATE
              SET status='processing', received_at=NOW(), processed_at=NULL
              WHERE bot_user_updates.status='failed'
                 OR bot_user_updates.received_at < NOW() - INTERVAL '2 minutes'
            RETURNING update_id
        """, (int(update_id),)).fetchone()
        if not claimed:
            return {"duplicate": True}
    try:
        if "callback_query" in update:
            handle_callback(update)
        elif "message" in update:
            handle_message(update)
        with bot_db.connection() as conn:
            if conn is not None:
                conn.execute("UPDATE bot_user_updates SET status='processed', processed_at=NOW() WHERE update_id=%s", (int(update_id),))
        return {"processed": True}
    except Exception:
        with bot_db.connection() as conn:
            if conn is not None:
                conn.execute("UPDATE bot_user_updates SET status='failed' WHERE update_id=%s", (int(update_id),))
        raise

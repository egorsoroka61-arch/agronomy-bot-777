import asyncio
import html
import logging
import os
import re
import sqlite3
from datetime import datetime, time, timedelta, timezone
from typing import Dict, List, Optional

import aiohttp
from aiogram import BaseMiddleware, Bot, Dispatcher, F, types
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest, TelegramUnauthorizedError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    MessageOriginUser,
    ReplyKeyboardMarkup,
)

from excel_sync import export_schedule_template, import_schedule_excel

# --- 1. КОНФІГУРАЦІЯ ---
DB_PATH = os.getenv("MULTIBOT_DB_PATH", "/app/data/multibot.db").strip()
SUPERADMINS = {1604690472}

INIT_GROUP_NAME = os.getenv("INIT_GROUP_NAME", "").strip().strip('"').strip("'")
INIT_BOT_TOKEN = os.getenv("INIT_BOT_TOKEN", "").strip().strip('"').strip("'")

N8N_WEBHOOK_URL = os.getenv("N8N_WEBHOOK_URL", "https://h56569l.app.n8n.cloud/webhook/student-assistant").strip()
N8N_WEBHOOK_SECRET = os.getenv("N8N_WEBHOOK_SECRET", "anna_123458210").strip()
N8N_TIMEOUT_SEC = int(os.getenv("N8N_TIMEOUT_SEC", "35"))

UA_TZ = timezone(timedelta(hours=2))
DAYS_UA = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"]

LESSON_TIMES = [
    (time(8, 30), time(9, 50), 1),
    (time(10, 10), time(11, 30), 2),
    (time(11, 50), time(13, 10), 3),
    (time(13, 30), time(14, 50), 4),
    (time(15, 10), time(16, 30), 5),
    (time(16, 50), time(18, 10), 6),
]

URL_RE = re.compile(r"https?://[^\s<>\"']+")

# --- 2. IN-MEMORY КЕШ ДЛЯ ПІКОВИХ НАВАНТАЖЕНЬ ---
BOT_CACHE: Dict[int, dict] = {}         # bot_id -> {"group_id": int, "group_name": str, "is_active": bool}
ADMIN_CACHE: Dict[int, set] = {}        # group_id -> {user_id, ...}
SCHEDULE_CACHE: Dict[int, list] = {}    # group_id -> [row_dict, ...]

dp = Dispatcher()
stop_event = asyncio.Event()
_reload_scheduled = False


class MultiStates(StatesGroup):
    # Суперадмін
    sa_add_bot_group = State()
    sa_add_bot_token = State()
    sa_assign_starosta_user = State()
    sa_wait_excel = State()
    sa_global_broadcast = State()
    # Староста групи
    st_wait_hw_text = State()
    st_wait_link_url = State()
    st_wait_broadcast = State()
    st_wait_ban_id = State()
    st_wait_unban_id = State()
    # Студент
    stud_wait_report = State()
    stud_wait_ai = State()


def esc(text: Optional[str]) -> str:
    if text is None:
        return ""
    return html.escape(str(text), quote=False)


def extract_valid_url(raw: Optional[str]) -> str:
    if not raw:
        return ""
    match = URL_RE.search(raw.strip())
    if not match:
        return ""
    url = match.group(0).rstrip(".,;)")
    return url if len(url) >= 10 else ""


# --- 3. БАЗА ДАНИХ ТА КЕШУВАННЯ ---
def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA cache_size=-4000;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    return conn


def init_db():
    db_dir = os.path.dirname(DB_PATH)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = get_conn()
    cur = conn.cursor()

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS groups (
            group_id INTEGER PRIMARY KEY AUTOINCREMENT,
            group_name TEXT UNIQUE NOT NULL,
            bot_token TEXT UNIQUE NOT NULL,
            bot_id INTEGER UNIQUE NOT NULL,
            bot_username TEXT DEFAULT '',
            is_active INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS group_admins (
            group_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            full_name TEXT DEFAULT '',
            PRIMARY KEY (group_id, user_id)
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS schedule_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id INTEGER NOT NULL,
            day_name TEXT NOT NULL,
            week_type TEXT NOT NULL,
            pair_num INTEGER NOT NULL,
            subject TEXT NOT NULL,
            lesson_type TEXT NOT NULL,
            teacher TEXT DEFAULT 'Не вказано',
            link TEXT DEFAULT ''
        )
        """
    )
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sched_group ON schedule_items(group_id)")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS saved_links (
            subject_key TEXT NOT NULL,
            lesson_type TEXT NOT NULL,
            teacher_key TEXT NOT NULL,
            link TEXT NOT NULL,
            PRIMARY KEY (subject_key, lesson_type, teacher_key)
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            group_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            name TEXT,
            PRIMARY KEY (group_id, user_id)
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS banned (
            group_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            PRIMARY KEY (group_id, user_id)
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS homework (
            group_id INTEGER NOT NULL,
            subject TEXT NOT NULL,
            task TEXT NOT NULL,
            PRIMARY KEY (group_id, subject)
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS user_hw_status (
            group_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            subject TEXT NOT NULL,
            PRIMARY KEY (group_id, user_id, subject)
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS roll_call (
            group_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            name TEXT,
            PRIMARY KEY (group_id, user_id)
        )
        """
    )

    if INIT_BOT_TOKEN and INIT_GROUP_NAME and ":" in INIT_BOT_TOKEN:
        try:
            b_id = int(INIT_BOT_TOKEN.split(":", 1)[0])
            cur.execute(
                """
                INSERT OR IGNORE INTO groups (group_name, bot_token, bot_id, is_active)
                VALUES (?, ?, ?, 1)
                """,
                (INIT_GROUP_NAME, INIT_BOT_TOKEN, b_id),
            )
        except ValueError:
            logging.error("Некоректний формат INIT_BOT_TOKEN.")

    conn.commit()
    conn.close()
    reload_all_caches()


def reload_all_caches():
    conn = get_conn()
    BOT_CACHE.clear()
    ADMIN_CACHE.clear()
    SCHEDULE_CACHE.clear()

    for gid, gname, bid, active in conn.execute(
        "SELECT group_id, group_name, bot_id, is_active FROM groups"
    ).fetchall():
        BOT_CACHE[bid] = {
            "group_id": gid,
            "group_name": gname,
            "is_active": bool(active),
        }
        ADMIN_CACHE[gid] = set()
        SCHEDULE_CACHE[gid] = []

    for gid, uid in conn.execute("SELECT group_id, user_id FROM group_admins").fetchall():
        ADMIN_CACHE.setdefault(gid, set()).add(uid)

    for row in conn.execute(
        """
        SELECT id, group_id, day_name, week_type, pair_num, subject, lesson_type, teacher, link
        FROM schedule_items
        ORDER BY pair_num ASC, id ASC
        """
    ).fetchall():
        item = {
            "id": row[0],
            "group_id": row[1],
            "day_name": row[2],
            "week_type": row[3],
            "pair_num": row[4],
            "subject": row[5] or "",
            "lesson_type": row[6] or "",
            "teacher": row[7] or "Не вказано",
            "link": row[8] or "",
        }
        SCHEDULE_CACHE.setdefault(row[1], []).append(item)

    conn.close()


def is_superadmin(user_id: int) -> bool:
    return user_id in SUPERADMINS


def is_group_staff(user_id: int, group_id: int) -> bool:
    return user_id in SUPERADMINS or user_id in ADMIN_CACHE.get(group_id, set())


def get_now_ua() -> datetime:
    return datetime.now(UA_TZ)


def get_week_type() -> str:
    week_num = get_now_ua().isocalendar()[1]
    return "Знаменник" if week_num % 2 != 0 else "Чисельник"


def get_day_lessons(group_id: int, day_name: str, week_type: str) -> List[dict]:
    items = SCHEDULE_CACHE.get(group_id, [])
    return [
        x
        for x in items
        if x["day_name"] == day_name and x["week_type"] in ("Обидва", week_type)
    ]


# --- 4. MIDDLEWARE МАРШРУТИЗАЦІЇ ГРУПИ ---
class GroupContextMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        bot_obj: Bot = data["bot"]
        ctx = BOT_CACHE.get(bot_obj.id)
        if not ctx:
            reload_all_caches()
            ctx = BOT_CACHE.get(bot_obj.id)
        if not ctx:
            logging.warning(f"Отримано подію для невідомого bot_id={bot_obj.id}. Перевірте таблицю groups.")
            return

        group_id = ctx["group_id"]
        data["group_id"] = group_id
        data["group_name"] = ctx["group_name"]

        user = getattr(event, "from_user", None)
        if user is None:
            return await handler(event, data)

        conn = get_conn()
        banned = conn.execute(
            "SELECT 1 FROM banned WHERE group_id = ? AND user_id = ?", (group_id, user.id)
        ).fetchone()
        if not banned:
            conn.execute(
                """
                INSERT INTO users (group_id, user_id, name) VALUES (?, ?, ?)
                ON CONFLICT(group_id, user_id) DO UPDATE SET name = excluded.name
                """,
                (group_id, user.id, user.full_name),
            )
            conn.commit()
        conn.close()

        if is_group_staff(user.id, group_id):
            return await handler(event, data)

        if banned:
            if isinstance(event, types.CallbackQuery):
                await event.answer("❌ Ви заблоковані у цій групі.", show_alert=True)
            return

        if not ctx["is_active"]:
            if (
                isinstance(event, types.Message)
                and event.text
                and event.text.split(maxsplit=1)[0].split("@", 1)[0] == "/start"
            ):
                return await handler(event, data)

            if isinstance(event, types.CallbackQuery):
                await event.answer("⚠️ Бот групи тимчасово деактивований старостою.", show_alert=True)
            elif isinstance(event, types.Message):
                await event.answer("⚠️ Бот групи тимчасово деактивований. Звертайтесь до старости.")
            return

        return await handler(event, data)


dp.message.outer_middleware(GroupContextMiddleware())
dp.callback_query.outer_middleware(GroupContextMiddleware())


# --- 5. КЛАВІАТУРИ ТА ДОПОМІЖНІ ФУНКЦІЇ ---
def build_main_keyboard(user_id: int, group_id: int) -> ReplyKeyboardMarkup:
    kb = [
        [KeyboardButton(text="🏫 Очний розклад"), KeyboardButton(text="🌐 Онлайн заняття")],
        [KeyboardButton(text="🔎 Що зараз?"), KeyboardButton(text="📝 Домашнє завдання")],
        [KeyboardButton(text="📢 Повідомити про зміни"), KeyboardButton(text="📅 Який тиждень?")],
        [KeyboardButton(text="🤖 ШІ-помічник")],
    ]
    admin_row = []
    if is_group_staff(user_id, group_id):
        admin_row.append(KeyboardButton(text="⚙️ Адмінка групи"))
    if is_superadmin(user_id):
        admin_row.append(KeyboardButton(text="👑 Суперадмінка"))
    if admin_row:
        kb.append(admin_row)
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)


def build_group_admin_keyboard(is_active: bool) -> InlineKeyboardMarkup:
    status_btn = "✅ Бот групи активний" if is_active else "⛔ Бот групи вимкнений"
    kb = [
        [InlineKeyboardButton(text="📝 Редагувати ДЗ групи", callback_data="st_edit_hw")],
        [InlineKeyboardButton(text="🔗 Змінити посилання на пару", callback_data="st_edit_link")],
        [InlineKeyboardButton(text="📢 Розсилка групі", callback_data="st_broadcast")],
        [InlineKeyboardButton(text="🙋‍♂️ Почати перекличку", callback_data="st_roll_start")],
        [InlineKeyboardButton(text="📊 Звіт переклички", callback_data="st_roll_report")],
        [InlineKeyboardButton(text="👥 Студенти групи", callback_data="st_users")],
        [
            InlineKeyboardButton(text="🚫 Бан", callback_data="st_ban"),
            InlineKeyboardButton(text="🔓 Розбан", callback_data="st_unban"),
        ],
        [InlineKeyboardButton(text=status_btn, callback_data="st_toggle_active")],
        [InlineKeyboardButton(text="🧪 Діагностика розкладу", callback_data="st_diag")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=kb)


def build_hw_payload(group_id: int, user_id: int):
    conn = get_conn()
    hws = conn.execute(
        "SELECT subject, task FROM homework WHERE group_id = ? ORDER BY subject", (group_id,)
    ).fetchall()
    done = {
        r[0]
        for r in conn.execute(
            "SELECT subject FROM user_hw_status WHERE group_id = ? AND user_id = ?",
            (group_id, user_id),
        ).fetchall()
    }
    conn.close()

    if not hws:
        return "Завдань для вашої групи поки немає! 🌴", None

    res = "📝 <b>АКТУАЛЬНЕ ДОМАШНЄ ЗАВДАННЯ:</b>\n<i>Натисніть на предмет, щоб відмітити виконання</i>\n\n"
    kb = []
    for idx, (subj, task) in enumerate(hws):
        is_done = subj in done
        icon = "✅" if is_done else "⬜️"
        safe_s = esc(subj)
        safe_t = esc(task)
        if is_done:
            res += f"✅ <b>{safe_s}</b>: <s>{safe_t}</s>\n\n"
        else:
            res += f"🔹 <b>{safe_s}</b>:\n{safe_t}\n\n"
        kb.append([InlineKeyboardButton(text=f"{icon} {subj[:45]}", callback_data=f"hw_t:{idx}")])

    return res, InlineKeyboardMarkup(inline_keyboard=kb)


def build_ai_context_payload(group_id: int) -> dict:
    now = get_now_ua()
    week_type = get_week_type()
    today_name = DAYS_UA[now.weekday()]

    def format_day_brief(d_name: str, w_type: str) -> str:
        if d_name == "Неділя":
            return "Неділя (вихідний)"
        lessons = get_day_lessons(group_id, d_name, w_type)
        if not lessons:
            return f"{d_name}: пар немає"
        rows = []
        for x in lessons:
            t_range = next(((s, e) for s, e, n in LESSON_TIMES if n == x["pair_num"]), None)
            t_str = f"{t_range[0].strftime('%H:%M')}-{t_range[1].strftime('%H:%M')}" if t_range else ""
            link_str = f" | посилання: {x['link']}" if x.get("link") else ""
            rows.append(
                f"{x['pair_num']} пара ({t_str}): {x['subject']} ({x['lesson_type']}) - {x['teacher']}{link_str}"
            )
        return f"{d_name}:\n" + "\n".join(rows)

    tomorrow_dt = now + timedelta(days=1)
    tmr_week_num = tomorrow_dt.isocalendar()[1]
    tmr_week_type = "Знаменник" if tmr_week_num % 2 != 0 else "Чисельник"
    tmr_name = DAYS_UA[tomorrow_dt.weekday()]

    week_lines = []
    for d_name in DAYS_UA[:6]:
        lessons = get_day_lessons(group_id, d_name, week_type)
        if lessons:
            week_lines.append(format_day_brief(d_name, week_type))
    schedule_week = "\n\n".join(week_lines) if week_lines else "Розклад на тиждень порожній."

    conn = get_conn()
    hw_rows = conn.execute(
        "SELECT subject, task FROM homework WHERE group_id = ? ORDER BY subject", (group_id,)
    ).fetchall()
    conn.close()

    hw_text = (
        "\n".join(f"- {subj}: {task}" for subj, task in hw_rows)
        if hw_rows
        else "Актуальних домашніх завдань у базі немає."
    )

    return {
        "current_datetime": now.strftime("%Y-%m-%d %H:%M"),
        "day_of_week": today_name,
        "week_type": week_type,
        "schedule_today": format_day_brief(today_name, week_type),
        "schedule_tomorrow": format_day_brief(tmr_name, tmr_week_type),
        "schedule_week": schedule_week,
        "homework": hw_text,
    }


async def ask_n8n_assistant(
    user_id: int,
    user_name: str,
    group_id: int,
    group_name: str,
    question: str,
) -> str:
    if not N8N_WEBHOOK_URL:
        return "⚠️ ШІ-помічник ще не підключений (не задано змінну N8N_WEBHOOK_URL)."

    payload = {
        "session_id": f"{group_id}_{user_id}",
        "user_id": user_id,
        "user_name": user_name,
        "group_id": group_id,
        "group_name": group_name,
        "question": question,
        "context": build_ai_context_payload(group_id),
    }
    headers = {"Content-Type": "application/json"}
    if N8N_WEBHOOK_SECRET:
        headers["X-Webhook-Secret"] = N8N_WEBHOOK_SECRET

    timeout = aiohttp.ClientTimeout(total=N8N_TIMEOUT_SEC)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(N8N_WEBHOOK_URL, json=payload, headers=headers) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    logging.error(f"n8n HTTP {resp.status}: {body[:300]}")
                    return "⚠️ ШІ-помічник тимчасово недоступний. Спробуйте трохи пізніше."
                data = await resp.json(content_type=None)
                if isinstance(data, list) and data:
                    data = data[0]
                if isinstance(data, dict):
                    reply = data.get("reply") or data.get("output") or data.get("text")
                    if reply:
                        return str(reply).strip()
                return "⚠️ ШІ-помічник повернув порожню відповідь."
    except asyncio.TimeoutError:
        return "⏳ ШІ-помічник занадто довго формує відповідь. Спробуйте поставити питання коротше."
    except Exception as exc:
        logging.error(f"Помилка звернення до n8n: {exc}")
        return "⚠️ Не вдалося зв'язатися з ШІ-помічником."


async def _delayed_stop_polling():
    global _reload_scheduled
    await asyncio.sleep(0.5)
    try:
        await dp.stop_polling()
    except RuntimeError:
        pass
    finally:
        _reload_scheduled = False


def trigger_bots_reload():
    global _reload_scheduled
    reload_all_caches()
    if not _reload_scheduled:
        _reload_scheduled = True
        asyncio.create_task(_delayed_stop_polling())


# --- 6. СТУДЕНТСЬКІ ХЕНДЛЕРИ ---
@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext, group_id: int, group_name: str):
    await state.clear()
    await message.answer(
        f"Вітаємо у боті групи <b>{esc(group_name)}</b>! 🌾\nОберіть потрібний розділ у меню нижче.",
        reply_markup=build_main_keyboard(message.from_user.id, group_id),
        parse_mode="HTML",
    )


@dp.message(Command("cancel"))
async def cmd_cancel(message: types.Message, state: FSMContext, group_id: int):
    await state.clear()
    await message.answer(
        "Дію скасовано.",
        reply_markup=build_main_keyboard(message.from_user.id, group_id),
    )


@dp.message(F.text == "📅 Який тиждень?")
async def cmd_week(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(f"Зараз: <b>{get_week_type()}</b>", parse_mode="HTML")


@dp.message(F.text == "🏫 Очний розклад")
async def show_offline(message: types.Message, state: FSMContext, group_id: int, group_name: str):
    await state.clear()
    now = get_now_ua()
    if now.weekday() == 6:
        return await message.answer("Вихідний! 😊")

    week = get_week_type()
    day = DAYS_UA[now.weekday()]
    lessons = get_day_lessons(group_id, day, week)
    safe_g = esc(group_name)

    if not lessons:
        return await message.answer(
            f"🏫 <b>ОЧНИЙ РОЗКЛАД | {safe_g} ({week})</b>\n📅 {day}\n────────────────────\nЗанять немає! 🎉",
            parse_mode="HTML",
        )

    res = f"🏫 <b>ОЧНИЙ РОЗКЛАД | {safe_g} ({week})</b>\n📅 {day}\n────────────────────\n"
    for item in lessons:
        t_range = next(((s, e) for s, e, n in LESSON_TIMES if n == item["pair_num"]), None)
        time_str = f"{t_range[0].strftime('%H:%M')} " if t_range else ""
        lt_str = f" — <i>{esc(item['lesson_type']).upper()}</i>" if item["lesson_type"].strip() else ""
        res += (
            f"📘 <b>{item['pair_num']}. {time_str}{esc(item['subject'])}</b>{lt_str}\n"
            f"👨‍🏫 {esc(item['teacher'])}\n\n"
        )
    await message.answer(res, parse_mode="HTML")


@dp.message(F.text == "🌐 Онлайн заняття")
async def show_online(message: types.Message, state: FSMContext, group_id: int, group_name: str):
    await state.clear()
    now = get_now_ua()
    if now.weekday() == 6:
        return await message.answer("Вихідний! 😊")

    week = get_week_type()
    day = DAYS_UA[now.weekday()]
    lessons = get_day_lessons(group_id, day, week)
    safe_g = esc(group_name)

    if not lessons:
        return await message.answer(
            f"🌐 <b>ОНЛАЙН РОЗКЛАД | {safe_g} ({week})</b>\n📅 {day}\n────────────────────\nСьогодні пар немає! 🎉",
            parse_mode="HTML",
        )

    res = f"🌐 <b>ОНЛАЙН РОЗКЛАД | {safe_g} ({week})</b>\n📅 {day}\n────────────────────\n"
    kb = []
    for item in lessons:
        lt_part = f" ({esc(item['lesson_type'])})" if item["lesson_type"].strip() else ""
        res += (
            f"📘 <b>{item['pair_num']}. {esc(item['subject'])}</b>{lt_part}\n"
            f"👨‍🏫 {esc(item['teacher'])}\n\n"
        )
        valid_url = extract_valid_url(item["link"])
        if valid_url:
            kb.append(
                [InlineKeyboardButton(text=f"🔗 {item['pair_num']}. {item['subject'][:22]}", url=valid_url)]
            )

    await message.answer(
        res,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb) if kb else None,
        parse_mode="HTML",
    )


@dp.message(F.text == "🔎 Що зараз?")
async def what_is_now(message: types.Message, state: FSMContext, group_id: int, group_name: str):
    await state.clear()
    now_dt = get_now_ua()
    if now_dt.weekday() == 6:
        return await message.answer("Вихідний! Відпочивайте. 😊")

    now = now_dt.time()
    week = get_week_type()
    day = DAYS_UA[now_dt.weekday()]
    lessons = get_day_lessons(group_id, day, week)

    curr_num = next((num for s, e, num in LESSON_TIMES if s <= now <= e), None)
    next_num = next((num for s, e, num in LESSON_TIMES if now < s), None)

    curr_item = next((x for x in lessons if x["pair_num"] == curr_num), None)
    next_item = next((x for x in lessons if x["pair_num"] == next_num), None)

    c_text = (
        f"{curr_item['pair_num']}. {esc(curr_item['subject'])} ({esc(curr_item['lesson_type'])})"
        if curr_item
        else "Зараз перерва або пар немає."
    )
    n_text = (
        f"{next_item['pair_num']}. {esc(next_item['subject'])} ({esc(next_item['lesson_type'])})"
        if next_item
        else "На сьогодні все!"
    )

    res = (
        f"🕒 <b>Зараз: {now.strftime('%H:%M')}</b> | {esc(group_name)}\n"
        f"📅 {day} ({week})\n\n"
        f"📘 <b>Йде пара:</b>\n{c_text}\n\n"
        f"⏭ <b>Наступна пара:</b>\n{n_text}"
    )
    await message.answer(res, parse_mode="HTML")


@dp.message(F.text == "📝 Домашнє завдання")
async def show_hw(message: types.Message, state: FSMContext, group_id: int):
    await state.clear()
    text, markup = build_hw_payload(group_id, message.from_user.id)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@dp.callback_query(F.data.startswith("hw_t:"))
async def toggle_hw(cb: types.CallbackQuery, group_id: int):
    try:
        idx = int(cb.data.split(":", 1)[1])
    except (IndexError, ValueError):
        return await cb.answer("Некоректний запит.")

    conn = get_conn()
    subjects = [
        r[0]
        for r in conn.execute(
            "SELECT subject FROM homework WHERE group_id = ? ORDER BY subject", (group_id,)
        ).fetchall()
    ]
    if idx < 0 or idx >= len(subjects):
        conn.close()
        return await cb.answer("Предмет не знайдено.")

    subj = subjects[idx]
    uid = cb.from_user.id
    exists = conn.execute(
        "SELECT 1 FROM user_hw_status WHERE group_id = ? AND user_id = ? AND subject = ?",
        (group_id, uid, subj),
    ).fetchone()

    if exists:
        conn.execute(
            "DELETE FROM user_hw_status WHERE group_id = ? AND user_id = ? AND subject = ?",
            (group_id, uid, subj),
        )
        ans = f"Позначено як невиконане: {subj}"
    else:
        conn.execute(
            "INSERT OR REPLACE INTO user_hw_status (group_id, user_id, subject) VALUES (?, ?, ?)",
            (group_id, uid, subj),
        )
        ans = f"Виконано: {subj}! 🎉"

    conn.commit()
    conn.close()
    await cb.answer(ans)

    text, markup = build_hw_payload(group_id, uid)
    try:
        await cb.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    except TelegramBadRequest:
        pass


@dp.message(F.text == "📢 Повідомити про зміни")
async def report_start(message: types.Message, state: FSMContext):
    await state.set_state(MultiStates.stud_wait_report)
    await message.answer("Напишіть про зміну в розкладі або нове посилання — я передам це старості вашої групи (або /cancel для скасування).")


@dp.message(MultiStates.stud_wait_report)
async def report_send(message: types.Message, state: FSMContext, bot: Bot, group_id: int, group_name: str):
    if not message.text:
        return await message.answer("Надішліть текстове повідомлення або /cancel.")
    recipients = set(ADMIN_CACHE.get(group_id, set())) or set(SUPERADMINS)
    for adm_id in recipients:
        try:
            await bot.send_message(
                adm_id,
                f"⚠️ <b>ПОВІДОМЛЕННЯ ВІД СТУДЕНТА ({esc(group_name)})</b>\n"
                f"Від: {esc(message.from_user.full_name)} (<code>{message.from_user.id}</code>)\n"
                f"Текст: {esc(message.text)}",
                parse_mode="HTML",
            )
        except Exception:
            continue
    await state.clear()
    await message.answer("Дякую, староста отримав повідомлення! ✅")


@dp.message(F.text == "🤖 ШІ-помічник")
async def ai_helper_start(message: types.Message, state: FSMContext, group_name: str):
    await state.set_state(MultiStates.stud_wait_ai)
    exit_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="🔙 Вийти з ШІ-помічника")]],
        resize_keyboard=True,
    )
    await message.answer(
        f"🤖 <b>ШІ-помічник групи {esc(group_name)} активований.</b>\n\n"
        "Запитуй про пари на сьогодні, завтра чи весь тиждень, посилання, домашку, довідки в деканаті, гуртожиток або оплату навчання.\n\n"
        "Щоб повернутися до звичайного меню, натисни кнопку нижче або /cancel.",
        reply_markup=exit_kb,
        parse_mode="HTML",
    )


@dp.message(MultiStates.stud_wait_ai, F.text == "🔙 Вийти з ШІ-помічника")
async def ai_helper_exit(message: types.Message, state: FSMContext, group_id: int):
    await state.clear()
    await message.answer(
        "Повернулися до головного меню.",
        reply_markup=build_main_keyboard(message.from_user.id, group_id),
    )


@dp.message(MultiStates.stud_wait_ai)
async def ai_helper_message(message: types.Message, bot: Bot, group_id: int, group_name: str):
    if not message.text:
        return await message.answer("Напиши запитання текстом або натисни «🔙 Вийти з ШІ-помічника».")

    await bot.send_chat_action(chat_id=message.chat.id, action=ChatAction.TYPING)
    answer = await ask_n8n_assistant(
        user_id=message.from_user.id,
        user_name=message.from_user.full_name,
        group_id=group_id,
        group_name=group_name,
        question=message.text.strip(),
    )
    await message.answer(esc(answer), parse_mode="HTML", disable_web_page_preview=True)


# --- 7. ПАНЕЛЬ СТАРОСТИ ГРУПИ ---
@dp.message(F.text == "⚙️ Адмінка групи")
async def group_admin_menu(message: types.Message, state: FSMContext, group_id: int, group_name: str):
    if not is_group_staff(message.from_user.id, group_id):
        return
    await state.clear()

    active = BOT_CACHE.get(message.bot.id, {}).get("is_active", True)
    await message.answer(
        f"⚙️ <b>ПАНЕЛЬ СТАРОСТИ | {esc(group_name)}</b>",
        reply_markup=build_group_admin_keyboard(active),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "st_toggle_active")
async def st_toggle_active(cb: types.CallbackQuery, group_id: int):
    if not is_group_staff(cb.from_user.id, group_id):
        return await cb.answer("❌ Немає прав.", show_alert=True)

    curr = BOT_CACHE[cb.bot.id]["is_active"]
    new_val = not curr
    conn = get_conn()
    conn.execute("UPDATE groups SET is_active = ? WHERE group_id = ?", (1 if new_val else 0, group_id))
    conn.commit()
    conn.close()
    BOT_CACHE[cb.bot.id]["is_active"] = new_val
    try:
        await cb.message.edit_reply_markup(reply_markup=build_group_admin_keyboard(new_val))
    except TelegramBadRequest:
        pass
    await cb.answer("✅ Бот групи активовано." if new_val else "⛔ Бот групи деактивовано.")


@dp.callback_query(F.data == "st_diag")
async def st_diag(cb: types.CallbackQuery, group_id: int, group_name: str):
    if not is_group_staff(cb.from_user.id, group_id):
        return await cb.answer("❌ Немає прав.", show_alert=True)

    items = SCHEDULE_CACHE.get(group_id, [])
    if not items:
        await cb.message.answer(f"⚠️ Для групи <b>{esc(group_name)}</b> розклад у базі порожній.", parse_mode="HTML")
        return await cb.answer()

    lines = [f"🧪 <b>ДІАГНОСТИКА РОЗКЛАДУ | {esc(group_name)}</b> (всього записів: {len(items)})\n"]
    for day in DAYS_UA[:6]:
        day_items = [x for x in items if x["day_name"] == day]
        if not day_items:
            continue
        lines.append(f"📅 <b>{day}:</b>")
        for x in day_items:
            has_url = "🔗" if extract_valid_url(x["link"]) else "➖"
            lines.append(
                f"  {x['pair_num']}. [{esc(x['week_type'])}] {esc(x['subject'])} ({esc(x['lesson_type'])}) {has_url}"
            )
    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:3950] + "\n..."
    await cb.message.answer(text, parse_mode="HTML")
    await cb.answer()


@dp.callback_query(F.data == "st_edit_hw")
async def st_edit_hw_list(cb: types.CallbackQuery, group_id: int):
    if not is_group_staff(cb.from_user.id, group_id):
        return await cb.answer("❌ Немає прав.", show_alert=True)

    subjects = sorted({x["subject"] for x in SCHEDULE_CACHE.get(group_id, []) if x["subject"]})
    if not subjects:
        await cb.message.answer("⚠️ У розкладі цієї групи ще немає предметів. Спочатку завантажте Excel у суперадмінці.")
        return await cb.answer()

    kb = [[InlineKeyboardButton(text=s[:45], callback_data=f"st_hw_s:{i}")] for i, s in enumerate(subjects)]
    await cb.message.edit_text("Оберіть предмет для зміни ДЗ:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await cb.answer()


@dp.callback_query(F.data.startswith("st_hw_s:"))
async def st_edit_hw_ask(cb: types.CallbackQuery, state: FSMContext, group_id: int):
    if not is_group_staff(cb.from_user.id, group_id):
        return await cb.answer("❌ Немає прав.", show_alert=True)

    idx = int(cb.data.split(":", 1)[1])
    subjects = sorted({x["subject"] for x in SCHEDULE_CACHE.get(group_id, []) if x["subject"]})
    if idx < 0 or idx >= len(subjects):
        return await cb.answer("Предмет не знайдено.")

    subj = subjects[idx]
    await state.update_data(st_hw_subj=subj)
    await state.set_state(MultiStates.st_wait_hw_text)
    await cb.message.answer(
        f"Введіть текст ДЗ для <b>{esc(subj)}</b> (або <code>-</code> щоб видалити завдання):",
        parse_mode="HTML",
    )
    await cb.answer()


@dp.message(MultiStates.st_wait_hw_text)
async def st_edit_hw_save(message: types.Message, state: FSMContext, group_id: int):
    if not message.text:
        return await message.answer("Введіть текст завдання або <code>-</code> для видалення.", parse_mode="HTML")
    data = await state.get_data()
    subj = data.get("st_hw_subj")
    conn = get_conn()
    if message.text.strip() == "-":
        conn.execute("DELETE FROM homework WHERE group_id = ? AND subject = ?", (group_id, subj))
        conn.execute("DELETE FROM user_hw_status WHERE group_id = ? AND subject = ?", (group_id, subj))
        msg = f"🗑 ДЗ з предмета <b>{esc(subj)}</b> видалено."
    else:
        conn.execute(
            "INSERT OR REPLACE INTO homework (group_id, subject, task) VALUES (?, ?, ?)",
            (group_id, subj, message.text.strip()),
        )
        msg = f"✅ ДЗ з предмета <b>{esc(subj)}</b> оновлено!"
    conn.commit()
    conn.close()
    await state.clear()
    await message.answer(msg, parse_mode="HTML")


@dp.callback_query(F.data == "st_edit_link")
async def st_edit_link_list(cb: types.CallbackQuery, group_id: int):
    if not is_group_staff(cb.from_user.id, group_id):
        return await cb.answer("❌ Немає прав.", show_alert=True)

    pairs = sorted({(x["subject"], x["lesson_type"], x["teacher"]) for x in SCHEDULE_CACHE.get(group_id, []) if x["subject"]})
    if not pairs:
        await cb.message.answer("⚠️ Розклад групи порожній.")
        return await cb.answer()

    kb = [
        [InlineKeyboardButton(text=f"{s} ({lt})"[:45], callback_data=f"st_lk_s:{i}")]
        for i, (s, lt, _) in enumerate(pairs)
    ]
    await cb.message.edit_text("Оберіть предмет для зміни посилання:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await cb.answer()


@dp.callback_query(F.data.startswith("st_lk_s:"))
async def st_edit_link_ask(cb: types.CallbackQuery, state: FSMContext, group_id: int):
    if not is_group_staff(cb.from_user.id, group_id):
        return await cb.answer("❌ Немає прав.", show_alert=True)

    idx = int(cb.data.split(":", 1)[1])
    pairs = sorted({(x["subject"], x["lesson_type"], x["teacher"]) for x in SCHEDULE_CACHE.get(group_id, []) if x["subject"]})
    if idx < 0 or idx >= len(pairs):
        return await cb.answer("Не знайдено.")

    subj, lt, teach = pairs[idx]
    await state.update_data(st_lk_item=(subj, lt, teach))
    await state.set_state(MultiStates.st_wait_link_url)
    await cb.message.answer(
        f"Надішліть нове посилання (https://...) для <b>{esc(subj)} ({esc(lt)})</b> або <code>-</code> щоб прибрати:",
        parse_mode="HTML",
    )
    await cb.answer()


@dp.message(MultiStates.st_wait_link_url)
async def st_edit_link_save(message: types.Message, state: FSMContext, group_id: int):
    if not message.text:
        return await message.answer("Надішліть посилання текстом або <code>-</code>.", parse_mode="HTML")
    data = await state.get_data()
    subj, lt, teach = data["st_lk_item"]
    raw = message.text.strip()
    new_link = "" if raw == "-" else extract_valid_url(raw)

    if raw != "-" and not new_link:
        return await message.answer("⚠️ Посилання має починатися з http:// або https://")

    conn = get_conn()
    conn.execute(
        "UPDATE schedule_items SET link = ? WHERE group_id = ? AND subject = ? AND lesson_type = ?",
        (new_link, group_id, subj, lt),
    )
    if new_link:
        conn.execute(
            """
            INSERT OR REPLACE INTO saved_links (subject_key, lesson_type, teacher_key, link)
            VALUES (?, ?, ?, ?)
            """,
            (subj.lower(), lt, teach.lower(), new_link),
        )
    else:
        conn.execute(
            "DELETE FROM saved_links WHERE subject_key = ? AND lesson_type = ? AND teacher_key = ?",
            (subj.lower(), lt, teach.lower()),
        )
    conn.commit()
    conn.close()

    reload_all_caches()
    await state.clear()
    await message.answer(f"✅ Посилання для <b>{esc(subj)} ({esc(lt)})</b> оновлено!", parse_mode="HTML")


@dp.callback_query(F.data == "st_roll_start")
async def st_roll_start(cb: types.CallbackQuery, bot: Bot, group_id: int):
    if not is_group_staff(cb.from_user.id, group_id):
        return await cb.answer("❌ Немає прав.", show_alert=True)

    conn = get_conn()
    conn.execute("DELETE FROM roll_call WHERE group_id = ?", (group_id,))
    conn.commit()
    users = conn.execute("SELECT user_id FROM users WHERE group_id = ?", (group_id,)).fetchall()
    conn.close()

    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🙋‍♂️ Я ТУТ!", callback_data="st_mark_here")]]
    )
    sent = 0
    for (uid,) in users:
        try:
            await bot.send_message(
                uid,
                "🔔 <b>ПОЧАЛАСЯ ПЕРЕКЛИЧКА!</b>\nНатисніть кнопку нижче, щоб відмітитися.",
                reply_markup=kb,
                parse_mode="HTML",
            )
            sent += 1
            await asyncio.sleep(0.04)
        except Exception:
            continue

    await cb.message.answer(f"🚀 Перекличку запущено (надіслано {sent} студентам)!")
    await cb.answer()


@dp.callback_query(F.data == "st_mark_here")
async def st_mark_here(cb: types.CallbackQuery, group_id: int):
    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO roll_call (group_id, user_id, name) VALUES (?, ?, ?)",
        (group_id, cb.from_user.id, cb.from_user.full_name),
    )
    conn.commit()
    conn.close()
    await cb.answer("✅ Відмічено!")
    try:
        await cb.message.edit_text("✅ Ви відмітилися на занятті.")
    except TelegramBadRequest:
        pass


@dp.callback_query(F.data == "st_roll_report")
async def st_roll_report(cb: types.CallbackQuery, group_id: int, group_name: str):
    if not is_group_staff(cb.from_user.id, group_id):
        return await cb.answer("❌ Немає прав.", show_alert=True)

    conn = get_conn()
    all_u = conn.execute("SELECT user_id, name FROM users WHERE group_id = ?", (group_id,)).fetchall()
    pres_u = conn.execute("SELECT user_id, name FROM roll_call WHERE group_id = ?", (group_id,)).fetchall()
    conn.close()

    if not all_u:
        await cb.message.answer("База студентів групи порожня.")
        return await cb.answer()

    p_ids = {u[0] for u in pres_u}
    absent = [esc(u[1] or f"ID {u[0]}") for u in all_u if u[0] not in p_ids]
    res = (
        f"📊 <b>ЗВІТ ПЕРЕКЛИЧКИ ({esc(group_name)})</b>\n"
        f"✅ Присутні: {len(pres_u)}\n"
        f"❌ Відсутні: {len(absent)}\n\n"
        f"<b>ВІДСУТНІ:</b>\n"
        + ("\n".join(f"{i+1}. {name}" for i, name in enumerate(absent)) if absent else "<i>Усі присутні!</i>")
    )
    await cb.message.answer(res, parse_mode="HTML")
    await cb.answer()


@dp.callback_query(F.data == "st_users")
async def st_list_users(cb: types.CallbackQuery, group_id: int, group_name: str):
    if not is_group_staff(cb.from_user.id, group_id):
        return await cb.answer("❌ Немає прав.", show_alert=True)

    conn = get_conn()
    us = conn.execute("SELECT user_id, name FROM users WHERE group_id = ?", (group_id,)).fetchall()
    conn.close()
    if not us:
        await cb.message.answer("У групі ще немає зареєстрованих студентів.")
        return await cb.answer()

    res = f"👥 <b>СТУДЕНТИ ГРУПИ {esc(group_name)}:</b>\n\n" + "\n".join(
        f"{i+1}. {esc(u[1] or 'Без імені')} — <code>{u[0]}</code>" for i, u in enumerate(us)
    )
    await cb.message.answer(res, parse_mode="HTML")
    await cb.answer()


@dp.callback_query(F.data == "st_broadcast")
async def st_bc_ask(cb: types.CallbackQuery, state: FSMContext, group_id: int):
    if not is_group_staff(cb.from_user.id, group_id):
        return await cb.answer("❌ Немає прав.", show_alert=True)
    await state.set_state(MultiStates.st_wait_broadcast)
    await cb.message.answer("Введіть текст оголошення для вашої групи (або /cancel):")
    await cb.answer()


@dp.message(MultiStates.st_wait_broadcast)
async def st_bc_send(message: types.Message, state: FSMContext, bot: Bot, group_id: int):
    if not message.text:
        return await message.answer("Введіть текст оголошення або /cancel.")
    conn = get_conn()
    us = conn.execute("SELECT user_id FROM users WHERE group_id = ?", (group_id,)).fetchall()
    conn.close()
    c = 0
    for (uid,) in us:
        try:
            await bot.send_message(uid, f"📢 <b>ОГОЛОШЕННЯ СТАРОСТИ:</b>\n\n{esc(message.text)}", parse_mode="HTML")
            c += 1
            await asyncio.sleep(0.04)
        except Exception:
            continue
    await state.clear()
    await message.answer(f"✅ Надіслано {c} студентам групи.")


@dp.callback_query(F.data == "st_ban")
async def st_ban_ask(cb: types.CallbackQuery, state: FSMContext, group_id: int):
    if not is_group_staff(cb.from_user.id, group_id):
        return await cb.answer("❌ Немає прав.", show_alert=True)
    await state.set_state(MultiStates.st_wait_ban_id)
    await cb.message.answer("Введіть Telegram ID студента для блокування в групі:")
    await cb.answer()


@dp.message(MultiStates.st_wait_ban_id)
async def st_ban_save(message: types.Message, state: FSMContext, group_id: int):
    if not message.text or not message.text.strip().isdigit():
        return await message.answer("Введіть числовий ID.")
    tid = int(message.text.strip())
    if is_group_staff(tid, group_id):
        return await message.answer("❌ Не можна заблокувати старосту або суперадміна.")
    conn = get_conn()
    conn.execute("INSERT OR IGNORE INTO banned (group_id, user_id) VALUES (?, ?)", (group_id, tid))
    conn.commit()
    conn.close()
    await state.clear()
    await message.answer(f"✅ Користувача <code>{tid}</code> заблоковано в цій групі.", parse_mode="HTML")


@dp.callback_query(F.data == "st_unban")
async def st_unban_ask(cb: types.CallbackQuery, state: FSMContext, group_id: int):
    if not is_group_staff(cb.from_user.id, group_id):
        return await cb.answer("❌ Немає прав.", show_alert=True)
    await state.set_state(MultiStates.st_wait_unban_id)
    await cb.message.answer("Введіть Telegram ID для розблокування:")
    await cb.answer()


@dp.message(MultiStates.st_wait_unban_id)
async def st_unban_save(message: types.Message, state: FSMContext, group_id: int):
    if not message.text or not message.text.strip().isdigit():
        return await message.answer("Введіть числовий ID.")
    conn = get_conn()
    conn.execute("DELETE FROM banned WHERE group_id = ? AND user_id = ?", (group_id, int(message.text.strip())))
    conn.commit()
    conn.close()
    await state.clear()
    await message.answer("✅ Користувача розблоковано.")


# --- 8. ПАНЕЛЬ СУПЕРАДМІНА (КЕРУВАННЯ БОТАМИ, СТАРОСТАМИ, EXCEL) ---
@dp.message(F.text == "👑 Суперадмінка")
async def superadmin_menu(message: types.Message, state: FSMContext):
    if not is_superadmin(message.from_user.id):
        return
    await state.clear()

    kb = [
        [InlineKeyboardButton(text="➕ Підключити нового бота", callback_data="sa_add_bot")],
        [InlineKeyboardButton(text="🤖 Керування ботами (список)", callback_data="sa_list_bots")],
        [InlineKeyboardButton(text="👑 Призначити старосту", callback_data="sa_add_starosta")],
        [InlineKeyboardButton(text="❌ Зняти старосту", callback_data="sa_del_starosta")],
        [InlineKeyboardButton(text="📥 Завантажити шаблон Excel", callback_data="sa_export_xls")],
        [InlineKeyboardButton(text="📤 Оновити розклад з Excel", callback_data="sa_import_xls")],
        [InlineKeyboardButton(text="📣 Глобальна розсилка всім групам", callback_data="sa_global_bc")],
    ]
    await message.answer(
        f"👑 <b>ЦЕНТР КЕРУВАННЯ МУЛЬТИБОТОМ</b>\nПідключено ботів у пам'яті: <b>{len(BOT_CACHE)}</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="HTML",
    )


# 8.1. Підключення та вимкнення ботів
@dp.callback_query(F.data == "sa_add_bot")
async def sa_add_bot_step1(cb: types.CallbackQuery, state: FSMContext):
    if not is_superadmin(cb.from_user.id):
        return await cb.answer("❌ Доступ заборонено.", show_alert=True)
    await state.set_state(MultiStates.sa_add_bot_group)
    await cb.message.answer("1/2. Введіть назву нової групи (наприклад: <code>2 група</code> або <code>Агро-3</code>):", parse_mode="HTML")
    await cb.answer()


@dp.message(MultiStates.sa_add_bot_group)
async def sa_add_bot_step2(message: types.Message, state: FSMContext):
    if not is_superadmin(message.from_user.id):
        return
    if not message.text:
        return await message.answer("Введіть назву групи текстом.")
    await state.update_data(new_group_name=message.text.strip())
    await state.set_state(MultiStates.sa_add_bot_token)
    await message.answer("2/2. Надішліть API-токен нового бота від @BotFather:")


@dp.message(MultiStates.sa_add_bot_token)
async def sa_add_bot_finish(message: types.Message, state: FSMContext):
    if not is_superadmin(message.from_user.id):
        return
    if not message.text:
        return await message.answer("Надішліть API-токен текстом.")

    token = message.text.strip()
    data = await state.get_data()
    g_name = data["new_group_name"]

    test_bot = Bot(token=token)
    try:
        me = await test_bot.get_me()
    except TelegramUnauthorizedError:
        return await message.answer("❌ Невірний токен Telegram. Перевірте рядок і надішліть ще раз:")
    except Exception as exc:
        return await message.answer(f"❌ Помилка перевірки токена: {esc(str(exc))}", parse_mode="HTML")
    finally:
        await test_bot.session.close()

    conn = get_conn()
    try:
        conn.execute(
            """
            INSERT INTO groups (group_name, bot_token, bot_id, bot_username, is_active)
            VALUES (?, ?, ?, ?, 1)
            """,
            (g_name, token, me.id, me.username or ""),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        await state.clear()
        return await message.answer("⚠️ Така група або бот уже додані в систему.")
    conn.close()

    await state.clear()
    await message.answer(
        f"✅ Бота @{esc(me.username or str(me.id))} прив'язано до групи <b>{esc(g_name)}</b>!\n"
        f"Активую нового бота за 1 секунду — після цього відкрийте його в Telegram і натисніть /start.",
        parse_mode="HTML",
    )
    trigger_bots_reload()


@dp.callback_query(F.data == "sa_list_bots")
async def sa_list_bots(cb: types.CallbackQuery):
    if not is_superadmin(cb.from_user.id):
        return await cb.answer("❌ Доступ заборонено.", show_alert=True)

    conn = get_conn()
    rows = conn.execute(
        "SELECT group_id, group_name, bot_username, is_active FROM groups ORDER BY group_name"
    ).fetchall()
    conn.close()

    if not rows:
        await cb.message.answer("Список ботів порожній.")
        return await cb.answer()

    kb = []
    for gid, gname, uname, active in rows:
        st = "🟢" if active else "🔴"
        tag = f"@{uname}" if uname else f"ID:{gid}"
        kb.append(
            [
                InlineKeyboardButton(text=f"{st} {gname} ({tag})", callback_data=f"sa_tog_b:{gid}"),
                InlineKeyboardButton(text="🗑 Видалити", callback_data=f"sa_del_b:{gid}"),
            ]
        )
    try:
        await cb.message.edit_text(
            "Натисніть на бота, щоб увімкнути/вимкнути його, або 🗑 щоб видалити з мультибота:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        )
    except TelegramBadRequest:
        pass
    await cb.answer()


@dp.callback_query(F.data.startswith("sa_tog_b:"))
async def sa_toggle_bot(cb: types.CallbackQuery):
    if not is_superadmin(cb.from_user.id):
        return await cb.answer("❌ Доступ заборонено.", show_alert=True)
    gid = int(cb.data.split(":", 1)[1])
    conn = get_conn()
    row = conn.execute("SELECT is_active FROM groups WHERE group_id = ?", (gid,)).fetchone()
    if row:
        new_st = 0 if row[0] else 1
        conn.execute("UPDATE groups SET is_active = ? WHERE group_id = ?", (new_st, gid))
        conn.commit()
    conn.close()
    reload_all_caches()
    await sa_list_bots(cb)


@dp.callback_query(F.data.startswith("sa_del_b:"))
async def sa_delete_bot(cb: types.CallbackQuery):
    if not is_superadmin(cb.from_user.id):
        return await cb.answer("❌ Доступ заборонено.", show_alert=True)
    gid = int(cb.data.split(":", 1)[1])
    conn = get_conn()
    conn.execute("DELETE FROM groups WHERE group_id = ?", (gid,))
    conn.execute("DELETE FROM group_admins WHERE group_id = ?", (gid,))
    conn.commit()
    conn.close()
    await cb.answer("🗑 Бота видалено.")
    await cb.message.edit_text("🗑 Бота видалено з реєстру. Оновлюю активні сесії...")
    trigger_bots_reload()


# 8.2. Призначення та зняття старост
@dp.callback_query(F.data == "sa_add_starosta")
async def sa_add_starosta_choose_group(cb: types.CallbackQuery):
    if not is_superadmin(cb.from_user.id):
        return await cb.answer("❌ Доступ заборонено.", show_alert=True)

    conn = get_conn()
    groups = conn.execute("SELECT group_id, group_name FROM groups ORDER BY group_name").fetchall()
    conn.close()
    if not groups:
        await cb.message.answer("Спочатку підключіть хоча б один груповий бот.")
        return await cb.answer()

    kb = [[InlineKeyboardButton(text=gname, callback_data=f"sa_st_grp:{gid}")] for gid, gname in groups]
    await cb.message.edit_text(
        "Оберіть групу, для якої призначаємо старосту:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
    )
    await cb.answer()


@dp.callback_query(F.data.startswith("sa_st_grp:"))
async def sa_add_starosta_ask_user(cb: types.CallbackQuery, state: FSMContext):
    if not is_superadmin(cb.from_user.id):
        return await cb.answer("❌ Доступ заборонено.", show_alert=True)
    gid = int(cb.data.split(":", 1)[1])
    await state.update_data(target_starosta_gid=gid)
    await state.set_state(MultiStates.sa_assign_starosta_user)
    await cb.message.answer(
        "Надішліть <b>Telegram ID</b> студента (цифрами) або просто <b>перешліть сюди будь-яке його повідомлення</b>:",
        parse_mode="HTML",
    )
    await cb.answer()


@dp.message(MultiStates.sa_assign_starosta_user)
async def sa_add_starosta_save(message: types.Message, state: FSMContext):
    if not is_superadmin(message.from_user.id):
        return

    data = await state.get_data()
    gid = data["target_starosta_gid"]

    target_id: Optional[int] = None
    target_name = ""

    if isinstance(message.forward_origin, MessageOriginUser):
        target_id = message.forward_origin.sender_user.id
        target_name = message.forward_origin.sender_user.full_name
    elif message.forward_from:
        target_id = message.forward_from.id
        target_name = message.forward_from.full_name
    elif message.text and message.text.strip().isdigit():
        target_id = int(message.text.strip())
        conn = get_conn()
        row = conn.execute(
            "SELECT name FROM users WHERE group_id = ? AND user_id = ?", (gid, target_id)
        ).fetchone()
        conn.close()
        target_name = row[0] if row else f"ID {target_id}"
    else:
        return await message.answer(
            "⚠️ Не вдалося визначити ID (можливо, у студента прихований профіль при пересиланні). "
            "Введіть його числовий Telegram ID вручну:"
        )

    conn = get_conn()
    g_row = conn.execute("SELECT group_name, bot_token FROM groups WHERE group_id = ?", (gid,)).fetchone()
    if not g_row:
        conn.close()
        await state.clear()
        return await message.answer("❌ Групу не знайдено.")

    g_name, g_token = g_row
    conn.execute(
        "INSERT OR REPLACE INTO group_admins (group_id, user_id, full_name) VALUES (?, ?, ?)",
        (gid, target_id, target_name),
    )
    conn.commit()
    conn.close()

    reload_all_caches()
    await state.clear()

    notify_ok = False
    grp_bot = Bot(token=g_token)
    try:
        await grp_bot.send_message(
            target_id,
            f"👑 Вас призначено <b>старостою групи {esc(g_name)}</b>!\nНатисніть /start, щоб відкрити кнопку «⚙️ Адмінка групи».",
            parse_mode="HTML",
        )
        notify_ok = True
    except Exception:
        pass
    finally:
        await grp_bot.session.close()

    note = (
        "Студент отримав сповіщення у боті групи."
        if notify_ok
        else "Сповіщення прийде, щойно студент натисне /start у своєму боті."
    )
    await message.answer(
        f"✅ <b>{esc(target_name)}</b> (<code>{target_id}</code>) призначений старостою групи <b>{esc(g_name)}</b>.\n{note}",
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "sa_del_starosta")
async def sa_del_starosta_list(cb: types.CallbackQuery):
    if not is_superadmin(cb.from_user.id):
        return await cb.answer("❌ Доступ заборонено.", show_alert=True)

    conn = get_conn()
    rows = conn.execute(
        """
        SELECT ga.group_id, g.group_name, ga.user_id, ga.full_name
        FROM group_admins ga
        JOIN groups g ON g.group_id = ga.group_id
        ORDER BY g.group_name
        """
    ).fetchall()
    conn.close()

    if not rows:
        await cb.message.answer("Призначених старост поки немає.")
        return await cb.answer()

    kb = [
        [
            InlineKeyboardButton(
                text=f"❌ {gname}: {fname or uid}",
                callback_data=f"sa_rm_st:{gid}:{uid}",
            )
        ]
        for gid, gname, uid, fname in rows
    ]
    await cb.message.edit_text(
        "Натисніть на старосту, щоб зняти повноваження:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
    )
    await cb.answer()


@dp.callback_query(F.data.startswith("sa_rm_st:"))
async def sa_del_starosta_exec(cb: types.CallbackQuery):
    if not is_superadmin(cb.from_user.id):
        return await cb.answer("❌ Доступ заборонено.", show_alert=True)
    _, gid_s, uid_s = cb.data.split(":")
    conn = get_conn()
    conn.execute("DELETE FROM group_admins WHERE group_id = ? AND user_id = ?", (int(gid_s), int(uid_s)))
    conn.commit()
    conn.close()
    reload_all_caches()
    await cb.answer("✅ Повноваження старости знято.")
    await sa_del_starosta_list(cb)


# 8.3. Експорт та імпорт розкладу Excel
@dp.callback_query(F.data == "sa_export_xls")
async def sa_export_excel(cb: types.CallbackQuery):
    if not is_superadmin(cb.from_user.id):
        return await cb.answer("❌ Доступ заборонено.", show_alert=True)

    tmp_path = "/tmp/schedule_template.xlsx"
    try:
        export_schedule_template(DB_PATH, tmp_path)
        await cb.message.answer_document(
            FSInputFile(tmp_path),
            caption="📥 Актуальний шаблон розкладу. Відредагуйте потрібні групи та завантажте файл назад через «📤 Оновити розклад з Excel».",
        )
    except Exception as exc:
        logging.exception("Помилка експорту Excel:")
        await cb.message.answer(f"❌ Не вдалося сформувати шаблон Excel: {esc(str(exc))}", parse_mode="HTML")
    await cb.answer()


@dp.callback_query(F.data == "sa_import_xls")
async def sa_import_excel_ask(cb: types.CallbackQuery, state: FSMContext):
    if not is_superadmin(cb.from_user.id):
        return await cb.answer("❌ Доступ заборонено.", show_alert=True)
    await state.set_state(MultiStates.sa_wait_excel)
    await cb.message.answer("Надішліть заповнений файл <code>.xlsx</code> у цей чат (або /cancel):", parse_mode="HTML")
    await cb.answer()


@dp.message(MultiStates.sa_wait_excel, F.document)
async def sa_import_excel_process(message: types.Message, state: FSMContext, bot: Bot):
    if not is_superadmin(message.from_user.id):
        return

    doc = message.document
    if not doc.file_name or not doc.file_name.lower().endswith(".xlsx"):
        return await message.answer("⚠️ Потрібен файл формату <code>.xlsx</code>.", parse_mode="HTML")

    tmp_in = f"/tmp/import_{doc.file_unique_id}.xlsx"
    try:
        await bot.download(doc, destination=tmp_in)
        ok, report = import_schedule_excel(DB_PATH, tmp_in)
        if ok:
            reload_all_caches()
        await state.clear()
        await message.answer(report)
    except Exception as exc:
        logging.exception("Помилка імпорту Excel:")
        await state.clear()
        await message.answer(f"❌ Помилка обробки Excel-файлу: {esc(str(exc))}", parse_mode="HTML")
    finally:
        try:
            if os.path.exists(tmp_in):
                os.remove(tmp_in)
        except OSError:
            pass


@dp.message(MultiStates.sa_wait_excel)
async def sa_import_excel_invalid(message: types.Message):
    if not is_superadmin(message.from_user.id):
        return
    await message.answer("⚠️ Надішліть саме документ формату <code>.xlsx</code> або натисніть /cancel.", parse_mode="HTML")


# 8.4. Глобальна розсилка по всіх підключених ботах
@dp.callback_query(F.data == "sa_global_bc")
async def sa_global_bc_ask(cb: types.CallbackQuery, state: FSMContext):
    if not is_superadmin(cb.from_user.id):
        return await cb.answer("❌ Доступ заборонено.", show_alert=True)
    await state.set_state(MultiStates.sa_global_broadcast)
    await cb.message.answer("Введіть текст оголошення, яке отримають студенти <b>всіх активних груп</b>:", parse_mode="HTML")
    await cb.answer()


@dp.message(MultiStates.sa_global_broadcast)
async def sa_global_bc_send(message: types.Message, state: FSMContext):
    if not is_superadmin(message.from_user.id):
        return
    if not message.text:
        return await message.answer("Введіть текст оголошення або /cancel.")

    conn = get_conn()
    groups = conn.execute("SELECT group_id, bot_token FROM groups WHERE is_active = 1").fetchall()
    total_sent = 0

    for gid, token in groups:
        users = conn.execute("SELECT user_id FROM users WHERE group_id = ?", (gid,)).fetchall()
        if not users:
            continue
        g_bot = Bot(token=token)
        try:
            for (uid,) in users:
                try:
                    await g_bot.send_message(
                        uid,
                        f"📣 <b>ЗАГАЛЬНЕ ОГОЛОШЕННЯ:</b>\n\n{esc(message.text)}",
                        parse_mode="HTML",
                    )
                    total_sent += 1
                    await asyncio.sleep(0.04)
                except Exception:
                    continue
        finally:
            await g_bot.session.close()

    conn.close()
    await state.clear()
    await message.answer(f"✅ Глобальну розсилку завершено. Доставлено: {total_sent} повідомлень.")


# --- 9. ЗАПУСК ЦИКЛУ МУЛЬТИБОТА ---
async def load_valid_bots() -> List[Bot]:
    conn = get_conn()
    rows = conn.execute("SELECT group_id, group_name, bot_token, bot_id FROM groups").fetchall()
    valid_bots: List[Bot] = []
    active_names: List[str] = []

    for gid, g_name, token, saved_bid in rows:
        candidate = Bot(token=token)
        try:
            me = await candidate.get_me()
            if saved_bid != me.id:
                conn.execute(
                    "UPDATE groups SET bot_id = ?, bot_username = ? WHERE group_id = ?",
                    (me.id, me.username or "", gid),
                )
                conn.commit()
            valid_bots.append(candidate)
            active_names.append(f"{g_name} (@{me.username})")
        except Exception as exc:
            logging.error(f"Не вдалося запустити бота для групи '{g_name}': {exc}")
            await candidate.session.close()

    conn.close()
    reload_all_caches()

    if active_names:
        logging.info(f"Активні боти ({len(valid_bots)}): {', '.join(active_names)}")
    return valid_bots


async def main():
    init_db()
    while not stop_event.is_set():
        bots = await load_valid_bots()
        if not bots:
            logging.warning("Немає валідних підключених ботів. Перевірте INIT_GROUP_NAME та INIT_BOT_TOKEN.")
            await asyncio.sleep(5)
            continue

        try:
            await dp.start_polling(*bots, handle_signals=False)
        finally:
            for b in bots:
                await b.session.close()
            await asyncio.sleep(1)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())

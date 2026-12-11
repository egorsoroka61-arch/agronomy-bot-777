import asyncio
import html
import logging
import os
import re
import sqlite3
from datetime import datetime, time, timedelta, timezone
from typing import List, Optional
from zoneinfo import ZoneInfo

from aiogram import BaseMiddleware, Bot, Dispatcher, F, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

# --- 1. НАЛАШТУВАННЯ ---
API_TOKEN = os.getenv("BOT_TOKEN", "").strip("8693802279:AAHnOOrz1TCsPGnGcho8oRsNyq3HUPwJoAw").strip('"').strip("'")
ADMINS = {1604690472}
DB_PATH = os.getenv("DB_PATH", "/app/data/group_bot.db").strip()

try:
    UA_TZ = ZoneInfo("Europe/Kyiv")
except Exception:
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

dp = Dispatcher()


class States(StatesGroup):
    waiting_for_hw_text = State()
    waiting_for_report = State()
    waiting_for_broadcast = State()
    waiting_for_ban_id = State()
    waiting_for_unban_id = State()


def esc(text: Optional[str]) -> str:
    if text is None:
        return ""
    return html.escape(str(text), quote=False)


def join_lines_safe(lines: List[str], limit: int = 3950) -> str:
    out = []
    total = 0
    for line in lines:
        add_len = len(line) + (1 if out else 0)
        if total + add_len > limit:
            out.append("...")
            break
        out.append(line)
        total += add_len
    return "\n".join(out).strip()


# --- 2. БАЗА ДАНИХ ТА ЧАС ---
def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=15000;")
    return conn


def init_db():
    db_dir = os.path.dirname(DB_PATH)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = get_conn()
    cursor = conn.cursor()
    cursor.execute("CREATE TABLE IF NOT EXISTS homework (subject TEXT PRIMARY KEY, task TEXT)")
    cursor.execute("CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, name TEXT)")
    cursor.execute("CREATE TABLE IF NOT EXISTS banned (user_id INTEGER PRIMARY KEY)")
    cursor.execute("CREATE TABLE IF NOT EXISTS roll_call (user_id INTEGER PRIMARY KEY, name TEXT)")
    cursor.execute(
        "CREATE TABLE IF NOT EXISTS user_hw_status (user_id INTEGER, subject TEXT, PRIMARY KEY (user_id, subject))"
    )
    cursor.execute(
        "CREATE TABLE IF NOT EXISTS bot_status (id INTEGER PRIMARY KEY CHECK (id = 1), active INTEGER NOT NULL DEFAULT 1)"
    )
    cursor.execute("INSERT OR IGNORE INTO bot_status (id, active) VALUES (1, 1)")
    conn.commit()
    conn.close()


def is_bot_active() -> bool:
    conn = get_conn()
    active = conn.execute("SELECT active FROM bot_status WHERE id = 1").fetchone()
    conn.close()
    return bool(active and active[0])


def set_bot_active(active: bool):
    conn = get_conn()
    conn.execute("UPDATE bot_status SET active = ? WHERE id = 1", (1 if active else 0,))
    conn.commit()
    conn.close()


def can_use_bot(user_id: int) -> bool:
    return user_id in ADMINS or is_bot_active()


def get_now_ua() -> datetime:
    return datetime.now(UA_TZ)


def get_week_type(target_dt: Optional[datetime] = None) -> str:
    dt = target_dt or get_now_ua()
    week_num = dt.isocalendar()[1]
    return "Знаменник" if week_num % 2 != 0 else "Чисельник"


class BotAccessMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if user is None:
            return await handler(event, data)

        conn = get_conn()
        banned = conn.execute("SELECT 1 FROM banned WHERE user_id = ?", (user.id,)).fetchone()
        if not banned:
            conn.execute(
                """
                INSERT INTO users (user_id, name) VALUES (?, ?)
                ON CONFLICT(user_id) DO UPDATE SET name = excluded.name
                """,
                (user.id, user.full_name),
            )
            conn.commit()
        conn.close()

        if user.id in ADMINS:
            return await handler(event, data)

        if banned:
            if isinstance(event, types.CallbackQuery):
                await event.answer("❌ Ви заблоковані.", show_alert=True)
            return

        if not is_bot_active():
            if isinstance(event, types.Message) and event.text:
                cmd_word = event.text.split(maxsplit=1)[0].split("@", 1)[0]
                if cmd_word == "/start" or event.text == "🔄 Старт":
                    return await handler(event, data)

            if isinstance(event, types.CallbackQuery):
                await event.answer(
                    "⚠️ Бот тимчасово деактивований. Звертайтесь до адміністратора.",
                    show_alert=True,
                )
            elif isinstance(event, types.Message):
                await event.answer(
                    "⚠️ Бот тимчасово деактивований.\n"
                    "Зараз питання приймає адміністратор.\n\n"
                    "Якщо потрібно - звертайтесь до адміністратора особисто."
                )
            return

        return await handler(event, data)


dp.message.outer_middleware(BotAccessMiddleware())
dp.callback_query.outer_middleware(BotAccessMiddleware())


# --- 3. РОЗКЛАД СЕМЕСТРУ (2 ГРУПА) ---
SCHEDULE = {
    "Понеділок": {
        "Чисельник": "1. 08:30 — Землеробство практика\n2. 10:10 — Фізіологія рослин з основами біохімії лекція\n3. 11:50 — Безпека праці і життєдіяльності практика\n4. 13:30 — Безпека праці і життєдіяльності практика",
        "Знаменник": "1. 08:30 — Землеробство практика\n2. 10:10 — Фізіологія рослин з основами біохімії лекція\n3. 11:50 — ґрунтознавство з основами геології практика\n4. 13:30 — ґрунтознавство з основами геології практика",
    },
    "Вівторок": {
        "Чисельник": "1. 08:30 — Землеробство лекція\n2. 10:10 — ґрунтознавство з основами геології лекція\n3. 11:50 — Технології тваринництва пасіка практика",
        "Знаменник": "1. 08:30 — Землеробство лекція\n2. 10:10 — ґрунтознавство з основами геології лекція\n3. 11:50 — Безпека праці і життєдіяльності практика",
    },
    "Середа": {
        "Чисельник": "1. 08:30 — Технології тваринництва пасіка практика",
        "Знаменник": "Занять немає",
    },
    "Четвер": {
        "Чисельник": "1. 08:30 — Генетика практика\n2. 10:10 — Сільськогосподарська ентомологія практика\n3. 11:50 — Фізіологія рослин з основами біохімії практика",
        "Знаменник": "1. 08:30 — Генетика практика\n2. 10:10 — Сільськогосподарська ентомологія практика\n3. 11:50 — Фізіологія рослин з основами біохімії практика",
    },
    "П'ятниця": {
        "Чисельник": "2. 10:10 — Генетика лекція\n3. 11:50 — Сільськогосподарська ентомологія лекція",
        "Знаменник": "2. 10:10 — Генетика лекція\n3. 11:50 — Сільськогосподарська ентомологія лекція\n4. 13:30 — Безпека праці і життєдіяльності практика",
    },
    "Субота": {
        "Чисельник": "1. 08:30 — Основи національного спротиву\n2. 10:10 — Основи національного спротиву",
        "Знаменник": "1. 08:30 — Основи національного спротиву\n2. 10:10 — Основи національного спротиву",
    },
}

TEACHERS_DATA = {
    "Землеробство": {
        "Лекція": {"Чисельник": "Танчик Семен Петрович", "Знаменник": "Танчик Семен Петрович"},
        "Практика": {"Чисельник": "Іванюк М.Ф.", "Знаменник": "Іванюк М.Ф."},
    },
    "Фізіологія рослин з основами біохімії": {
        "Лекція": {"Чисельник": "Андрій Бабицький", "Знаменник": "Андрій Бабицький"},
        "Практика": {"Чисельник": "Несторова Наталія Георгіївна", "Знаменник": "Несторова Наталія Георгіївна"},
    },
    "Безпека праці і життєдіяльності": {
        "Практика": {
            "Чисельник": "Бондарь Валерія Іванівна",
            "Знаменник": "Бондарь Валерія Іванівна",
        }
    },
    "ґрунтознавство з основами геології": {
        "Лекція": {"Чисельник": "Забалуєв Віктор Олексійович", "Знаменник": "Забалуєв Віктор Олексійович"},
        "Практика": {"Чисельник": "Забалуєв В.О.", "Знаменник": "Забалуєв В.О."},
    },
    "Технології тваринництва пасіка": {
        "Практика": {
            "Чисельник": "Викладач кафедри конярства і бджільництва",
            "Знаменник": "Викладач кафедри конярства і бджільництва",
        }
    },
    "Генетика": {
        "Лекція": {"Чисельник": "Башкірова Н.В.", "Знаменник": "Башкірова Н.В."},
        "Практика": {"Чисельник": "Дмитренко Ю.М.", "Знаменник": "Дмитренко Ю.М."},
    },
    "Сільськогосподарська ентомологія": {
        "Лекція": {"Чисельник": "Пасічник Олена Петрівна", "Знаменник": "Пасічник Олена Петрівна"},
        "Практика": {"Чисельник": "Пасічник Лариса Петрівна", "Знаменник": "Пасічник Лариса Петрівна"},
    },
    "Основи національного спротиву": {
        "Лекція": {"Чисельник": "Корнєєв Юрій Валентинович", "Знаменник": "Корнєєв Юрій Валентинович"}
    },
}

ONLINE_LINKS = {
    "Землеробство": {
        "Лекція": "https://us04web.zoom.us/j/88442918096?pwd=ZkR6VW5rbEUwcXBVVFlXZE93aXBQUT09",
        "Практика": "https://us04web.zoom.us/j/78441875391?pwd=RUJ2RjVoVXlyZFVhNEltOVBjcjRTUT09",
    },
    "Фізіологія рослин з основами біохімії": {
        "Лекція": "https://meet.google.com/ogk-spgc-hfc",
        "Практика": "https://meet.google.com/gxu-vzxu-ing",
    },
    "Безпека праці і життєдіяльності": {
        "Практика": "https://us04web.zoom.us/j/5970256096?pwd=bXhyYVBMcTVOaFA1YXc3Q2J4dTJyZz09"
    },
    "ґрунтознавство з основами геології": {
        "Лекція": "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFl0blFzekZkQmNxOHVCMDY5UT09",
        "Практика": "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFl0blFzekZkQmNxOHVCMDY5UT09",
    },
    "Технології тваринництва пасіка": {
        "Практика": "https://nubip-edu-ua.zoom.us/j/8127633515?pwd=QTEzRXQ0YWFyalZPUTZJbGlMbTMrdz09&omn=85477024245"
    },
    "Генетика": {
        "Лекція": "https://us05web.zoom.us/j/5817763423?pwd=EwPy3tEsBaMag6Sf6h94AACWTv16EY.1",
        "Практика": "https://us05web.zoom.us/j/2503982715?pwd=WXlJdU0vdzh4QWZiYXJqTjVZMkxZdz09",
    },
    "Сільськогосподарська ентомологія": {
        "Лекція": "https://meet.google.com/boj-ojhk-qhr",
        "Практика": "https://meet.google.com/boj-ojhk-qhr",
    },
    "Основи національного спротиву": {
        "Лекція": "https://nubip-edu-ua.zoom.us/j/8220982428?pwd=bmM3bjlvWXgzZFdvZmJCVUVBQlBWUT09"
    },
}

SPECIFIC_LINKS = {
    "Безпека праці і життєдіяльності_Понеділок_4_Чисельник": "https://us04web.zoom.us/j/78884478787?pwd=btcN5rcwnkcIRjVlHSGEsql9zXhDN3.1",
    "Технології тваринництва пасіка_Середа_1_Чисельник": "https://nubip-edu-ua.zoom.us/j/9024639615?pwd=VDVXbWZ3RlIzQ1F4TmZJVW9XZnA5QT09",
    "Безпека праці і життєдіяльності_Вівторок_3_Знаменник": "https://us04web.zoom.us/j/78884478787?pwd=btcN5rcwnkcIRjVlHSGEsql9zXhDN3.1",
}


# --- 4. ДОПОМІЖНІ ФУНКЦІЇ ТА КЛАВІАТУРИ ---
def get_v(d: dict, k: str, lt: str, w: str) -> str:
    x = d.get(k)
    if not x:
        return "Не вказано"
    if isinstance(x, str):
        return x
    y = x.get(lt)
    if not y:
        return "Не вказано"
    if isinstance(y, str):
        return y
    return y.get(w, "Не вказано")


def build_main_kb(user_id: int) -> ReplyKeyboardMarkup:
    kb = [
        [KeyboardButton(text="🏫 Очний розклад"), KeyboardButton(text="🌐 Онлайн заняття")],
        [KeyboardButton(text="🔎 Що зараз?"), KeyboardButton(text="📝 Домашнє завдання")],
        [KeyboardButton(text="📢 Повідомити про зміни"), KeyboardButton(text="📅 Який тиждень?")],
    ]
    bottom_row = [KeyboardButton(text="🔄 Старт")]
    if user_id in ADMINS:
        bottom_row.append(KeyboardButton(text="⚙️ Адмінка"))
    kb.append(bottom_row)
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)


def build_admin_kb() -> InlineKeyboardMarkup:
    status_text = "✅ Бот активний" if is_bot_active() else "⛔ Бот деактивований"
    kb = [
        [InlineKeyboardButton(text="📝 Редагувати ДЗ", callback_data="admin_edit_hw")],
        [InlineKeyboardButton(text="📢 Розсилка групі", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="🙋‍♂️ Почати перекличку", callback_data="admin_start_roll")],
        [InlineKeyboardButton(text="📊 Присутні / Відсутні", callback_data="admin_show_roll")],
        [InlineKeyboardButton(text="👥 Список студентів", callback_data="admin_list_users")],
        [
            InlineKeyboardButton(text="🚫 Бан", callback_data="admin_ban"),
            InlineKeyboardButton(text="🔓 Розбан", callback_data="admin_unban"),
        ],
        [InlineKeyboardButton(text=status_text, callback_data="admin_toggle_bot_status")],
        [InlineKeyboardButton(text="🧪 Діагностика", callback_data="admin_diag")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=kb)


async def notify_users_about_bot_status(bot: Bot, active: bool):
    conn = get_conn()
    users = conn.execute("SELECT user_id FROM users").fetchall()
    conn.close()
    message = (
        "✅ Бот активований. Можете звертатися до бота у будь-який час, коли є питання.\n\n"
        "Якщо бот не відповідає - звертайтеся до адміністратора."
        if active
        else "⚠️ Бот тимчасово деактивований.\n\n"
        "Зараз питання приймає адміністратор.\n"
        "Якщо потрібна допомога - звертайтесь особисто до адміністратора."
    )
    for (user_id,) in users:
        try:
            await bot.send_message(user_id, message)
            await asyncio.sleep(0.04)
        except Exception:
            continue


def parse_day_entries(day_name: str, week_type: str) -> List[dict]:
    day_data = SCHEDULE.get(day_name, {}).get(week_type, "")
    if not day_data or "занять немає" in day_data.lower():
        return []

    entries = []
    for raw_line in day_data.split("\n"):
        lesson = raw_line.strip()
        if not lesson or "немає" in lesson.lower():
            continue

        low = lesson.lower()
        if "лекція" in low or "основи національного спротиву" in low:
            l_type = "Лекція"
        elif "семінар" in low:
            l_type = "Семінар"
        else:
            l_type = "Практика"

        clean = re.sub(r"(?i)\s*(лекція|практика|семінар)", "", lesson).strip()
        pair_match = re.match(r"^(\d+)\.", clean)
        pair_num = pair_match.group(1) if pair_match else ""

        teacher, link, matched_key = "Не вказано", "", ""
        for key in TEACHERS_DATA:
            if key.lower() in clean.lower():
                matched_key = key
                teacher = get_v(TEACHERS_DATA, key, l_type, week_type)
                link = get_v(ONLINE_LINKS, key, l_type, week_type)
                break

        specific_key = f"{matched_key}_{day_name}_{pair_num}_{week_type}"
        if specific_key in SPECIFIC_LINKS:
            link = SPECIFIC_LINKS[specific_key]

        valid_link = link.strip() if isinstance(link, str) and link.strip().startswith("http") else ""
        entries.append(
            {
                "clean": clean,
                "pair_num": pair_num,
                "lesson_type": l_type,
                "teacher": teacher,
                "link": valid_link,
            }
        )
    return entries


def build_schedule_view(mode: str, scope: str, week_override: Optional[str] = None):
    now = get_now_ua()

    def build_nav_rows(
        active_scope: str, active_week: Optional[str] = None
    ) -> List[List[InlineKeyboardButton]]:
        rows = [
            [
                InlineKeyboardButton(
                    text="• Сьогодні •" if active_scope == "today" else "📅 Сьогодні",
                    callback_data=f"sch:{mode}:today",
                ),
                InlineKeyboardButton(
                    text="• Завтра •" if active_scope == "tomorrow" else "➡️ Завтра",
                    callback_data=f"sch:{mode}:tomorrow",
                ),
                InlineKeyboardButton(
                    text="• Тиждень •" if active_scope == "week" else "📆 Тиждень",
                    callback_data=f"sch:{mode}:week",
                ),
            ]
        ]

        controls = []
        if active_scope == "week" and active_week:
            other_code = "z" if active_week == "Чисельник" else "c"
            other_label = "Знаменник" if active_week == "Чисельник" else "Чисельник"
            controls.append(
                InlineKeyboardButton(
                    text=f"🔄 Показати {other_label}",
                    callback_data=f"sch:{mode}:week:{other_code}",
                )
            )

        other_mode = "on" if mode == "off" else "off"
        mode_label = "🌐 Онлайн" if mode == "off" else "🏫 Очний"
        week_suffix = ""
        if active_scope == "week" and active_week:
            week_suffix = ":c" if active_week == "Чисельник" else ":z"
        controls.append(
            InlineKeyboardButton(
                text=mode_label,
                callback_data=f"sch:{other_mode}:{active_scope}{week_suffix}",
            )
        )
        rows.append(controls)
        return rows

    if scope == "week":
        base_dt = now + timedelta(days=1) if now.weekday() == 6 else now
        if week_override == "c":
            week = "Чисельник"
        elif week_override == "z":
            week = "Знаменник"
        else:
            week = get_week_type(base_dt)

        icon = "🏫" if mode == "off" else "🌐"
        title = "ОЧНИЙ РОЗКЛАД НА ТИЖДЕНЬ" if mode == "off" else "ОНЛАЙН РОЗКЛАД НА ТИЖДЕНЬ"
        lines = [f"{icon} <b>{title}</b>\nТиждень: <b>{week}</b>\n"]
        has_any = False

        for d_name in DAYS_UA[:6]:
            entries = parse_day_entries(d_name, week)
            if not entries:
                continue
            has_any = True
            lines.append(f"📌 <b>{d_name}:</b>")
            for item in entries:
                c_esc = esc(item["clean"])
                t_esc = esc(item["teacher"])
                lt_esc = esc(item["lesson_type"])
                if mode == "on" and item["link"]:
                    href = html.escape(item["link"], quote=True)
                    lines.append(f'  • <a href="{href}">{c_esc}</a> ({lt_esc}) - {t_esc}')
                else:
                    lines.append(f"  • <b>{c_esc}</b> ({lt_esc}) - {t_esc}")
            lines.append("")

        if not has_any:
            lines.append("Пар на цей тиждень немає.")

        return join_lines_safe(lines), InlineKeyboardMarkup(inline_keyboard=build_nav_rows("week", week))

    target_dt = now if scope == "today" else now + timedelta(days=1)
    label_day = "Сьогодні" if scope == "today" else "Завтра"
    day_idx = target_dt.weekday()
    week = get_week_type(target_dt)

    if day_idx == 6:
        text = (
            f"📅 <b>{label_day} - Неділя</b> ({target_dt.strftime('%d.%m')})\n"
            "Вихідний! Пар немає 😊"
        )
        return text, InlineKeyboardMarkup(inline_keyboard=build_nav_rows(scope))

    day_name = DAYS_UA[day_idx]
    entries = parse_day_entries(day_name, week)

    if not entries:
        text = (
            f"📅 <b>{label_day}: {day_name}</b> ({target_dt.strftime('%d.%m')}, {week})\n"
            "Занять немає! 🎉"
        )
        return text, InlineKeyboardMarkup(inline_keyboard=build_nav_rows(scope))

    if mode == "off":
        lines = [
            f"🏫 <b>ОЧНИЙ РОЗКЛАД ({week})</b>\n"
            f"📅 {label_day}: <b>{day_name}</b> ({target_dt.strftime('%d.%m')})\n"
            "────────────────────"
        ]
        for item in entries:
            lines.append(
                f"📘 <b>{esc(item['clean'])}</b> - <i>{esc(item['lesson_type']).upper()}</i>\n"
                f"👨‍🏫 {esc(item['teacher'])}\n"
            )
        return join_lines_safe(lines), InlineKeyboardMarkup(inline_keyboard=build_nav_rows(scope))

    lines = [
        f"🌐 <b>ОНЛАЙН РОЗКЛАД ({week})</b>\n"
        f"📅 {label_day}: <b>{day_name}</b> ({target_dt.strftime('%d.%m')})\n"
        "────────────────────"
    ]
    kb_rows = []
    for item in entries:
        lines.append(
            f"📘 <b>{esc(item['clean'])}</b> ({esc(item['lesson_type'])})\n"
            f"👨‍🏫 {esc(item['teacher'])}\n"
        )
        if item["link"]:
            kb_rows.append(
                [InlineKeyboardButton(text=f"🔗 {item['clean'][:26]}", url=item["link"])]
            )
    kb_rows.extend(build_nav_rows(scope))
    return join_lines_safe(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)


def build_hw_payload(user_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT subject, task FROM homework ORDER BY subject")
    hws = cur.fetchall()

    cur.execute("SELECT subject FROM user_hw_status WHERE user_id = ?", (user_id,))
    completed_subjects = {row[0] for row in cur.fetchall()}
    conn.close()

    if not hws:
        return "Завдань немає! 🌴", None

    lines = [
        "📝 <b>АКТУАЛЬНЕ ДОМАШНЄ ЗАВДАННЯ:</b>",
        "<i>Натискайте на кнопку предмета, щоб позначити як виконане</i>\n",
    ]

    kb = []
    for idx, (s, t) in enumerate(hws):
        is_done = s in completed_subjects
        status_icon = "✅" if is_done else "⬜️"
        safe_s = esc(s)
        safe_t = esc(t)

        if is_done:
            lines.append(f"✅ <b>{safe_s}</b>: <s>{safe_t}</s>\n")
        else:
            lines.append(f"🔹 <b>{safe_s}</b>:\n{safe_t}\n")

        kb.append([InlineKeyboardButton(text=f"{status_icon} {s[:40]}", callback_data=f"toggle_hw:{idx}")])

    return join_lines_safe(lines), InlineKeyboardMarkup(inline_keyboard=kb)


# --- 5. СТАРТ ТА ОСНОВНІ ХЕНДЛЕРИ РОЗКЛАДУ ---
@dp.message(Command("start"))
@dp.message(F.text == "🔄 Старт")
async def start_cmd(message: types.Message, state: FSMContext):
    await state.clear()
    if not can_use_bot(message.from_user.id):
        await message.answer(
            "⚠️ Бот тимчасово деактивований.\n"
            "Зараз питання приймає адміністратор.\n\n"
            "Якщо потрібно - звертайтесь до адміністратора особисто."
        )
        return

    welcome_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🚀 Початок роботи", callback_data="begin_work")]
        ]
    )
    await message.answer(
        f"Вітаю, <b>{esc(message.from_user.first_name)}</b>! 👋\n\n"
        "Це бот розкладу та навчальних матеріалів 2 групи.\n"
        "Тут є очний і онлайн-розклад по чисельнику та знаменнику, посилання на пари, домашні завдання і перекличка.\n\n"
        "Натисніть кнопку нижче, щоб відкрити меню:",
        reply_markup=welcome_kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "begin_work")
async def cb_begin_work(cb: types.CallbackQuery, state: FSMContext):
    await state.clear()
    try:
        await cb.message.edit_text(
            "✅ Меню активовано. Оберіть потрібний розділ на клавіатурі нижче:",
            parse_mode="HTML",
        )
    except TelegramBadRequest:
        pass
    await cb.message.answer(
        "Головне меню готове до роботи 🌾",
        reply_markup=build_main_kb(cb.from_user.id),
    )
    await cb.answer()


@dp.message(Command("cancel"))
async def cancel_cmd(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("❌ Дію скасовано.", reply_markup=build_main_kb(message.from_user.id))


@dp.message(F.text == "📅 Який тиждень?")
async def week_cmd(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(f"Зараз: <b>{get_week_type()}</b>", parse_mode="HTML")


@dp.message(F.text == "🏫 Очний розклад")
async def show_offline(message: types.Message, state: FSMContext):
    await state.clear()
    text, kb = build_schedule_view(mode="off", scope="today")
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@dp.message(F.text == "🌐 Онлайн заняття")
async def show_online(message: types.Message, state: FSMContext):
    await state.clear()
    text, kb = build_schedule_view(mode="on", scope="today")
    await message.answer(text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)


@dp.callback_query(F.data.startswith("sch:"))
async def cb_switch_schedule(cb: types.CallbackQuery):
    parts = cb.data.split(":")
    if len(parts) < 3:
        return await cb.answer("Оновіть розклад через меню.")
    mode = parts[1]
    scope = parts[2]
    week_override = parts[3] if len(parts) > 3 else None

    text, kb = build_schedule_view(mode=mode, scope=scope, week_override=week_override)
    try:
        await cb.message.edit_text(
            text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True
        )
    except TelegramBadRequest:
        pass
    await cb.answer()


# --- 6. ДИНАМІКА ---
@dp.message(F.text == "🔎 Що зараз?")
async def what_is_now(message: types.Message, state: FSMContext):
    await state.clear()
    now_dt = get_now_ua()
    if now_dt.weekday() == 6:
        return await message.answer("Вихідний! Відпочивайте. 😊")

    now = now_dt.time()
    week = get_week_type(now_dt)
    day_name = DAYS_UA[now_dt.weekday()]
    day_data = SCHEDULE.get(day_name, {}).get(week, "")

    curr_num = next((num for s, e, num in LESSON_TIMES if s <= now <= e), None)
    next_num = next((num for s, e, num in LESSON_TIMES if now < s), None)

    found_c = next(
        (l.strip() for l in day_data.split("\n") if curr_num and l.strip().startswith(f"{curr_num}.")),
        None,
    )
    found_n = next(
        (l.strip() for l in day_data.split("\n") if next_num and l.strip().startswith(f"{next_num}.")),
        None,
    )

    res = (
        f"🕒 <b>Зараз: {now.strftime('%H:%M')}</b>\n"
        f"📅 {day_name} ({week})\n\n"
        f"📘 <b>Йде пара:</b>\n{esc(found_c) if found_c else 'Зараз перерва або пар немає.'}\n\n"
        f"⏭ <b>Наступна пара:</b>\n{esc(found_n) if found_n else 'На сьогодні все!'}"
    )
    await message.answer(res, parse_mode="HTML")


# --- 7. ФІДБЕК ТА АДМІНКА ---
@dp.message(F.text == "📢 Повідомити про зміни")
async def report_start(message: types.Message, state: FSMContext):
    await state.set_state(States.waiting_for_report)
    await message.answer("Напишіть про зміну в розкладі - я передам це адміну (або /cancel для скасування).")


@dp.message(States.waiting_for_report)
async def report_send(message: types.Message, state: FSMContext, bot: Bot):
    if not message.text:
        return await message.answer("Надішліть текстове повідомлення або /cancel.")
    for adm in ADMINS:
        try:
            await bot.send_message(
                adm,
                f"⚠️ <b>ЗМІНА В РОЗКЛАДІ!</b>\n"
                f"Від: {esc(message.from_user.full_name)} (<code>{message.from_user.id}</code>)\n"
                f"Текст: {esc(message.text)}",
                parse_mode="HTML",
            )
        except Exception:
            continue
    await state.clear()
    await message.answer("Дякую, адмін отримав повідомлення! ✅")


@dp.message(F.text == "⚙️ Адмінка")
async def admin_panel(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMINS:
        return
    await state.clear()
    await message.answer("⚙️ <b>ПАНЕЛЬ КЕРУВАННЯ</b>", reply_markup=build_admin_kb(), parse_mode="HTML")


@dp.callback_query(F.data == "admin_toggle_bot_status")
async def toggle_bot_status_cb(cb: types.CallbackQuery, bot: Bot):
    if cb.from_user.id not in ADMINS:
        return await cb.answer("❌ Доступ обмежено.", show_alert=True)

    new_status = not is_bot_active()
    set_bot_active(new_status)
    try:
        await cb.message.edit_reply_markup(reply_markup=build_admin_kb())
    except TelegramBadRequest:
        pass
    await notify_users_about_bot_status(bot, new_status)
    await cb.message.answer("✅ Бот активовано" if new_status else "⛔ Бот деактивовано")
    await cb.answer()


@dp.callback_query(F.data == "admin_show_roll")
async def show_roll_report(cb: types.CallbackQuery):
    if cb.from_user.id not in ADMINS:
        return await cb.answer("❌ Доступ обмежено.", show_alert=True)

    conn = get_conn()
    all_users = conn.execute("SELECT user_id, name FROM users ORDER BY name").fetchall()
    present_users = conn.execute("SELECT user_id, name FROM roll_call ORDER BY name").fetchall()
    conn.close()

    if not all_users:
        await cb.message.answer("База студентів порожня.")
        return await cb.answer()

    p_ids = {u[0] for u in present_users}
    absent = [esc(u[1] or f"ID {u[0]}") for u in all_users if u[0] not in p_ids]
    lines = [
        "📊 <b>ЗВІТ ПЕРЕКЛИЧКИ</b>",
        f"✅ Присутні: <b>{len(present_users)}</b>",
        f"❌ Відсутні: <b>{len(absent)}</b>\n",
        "<b>ВІДСУТНІ:</b>",
    ]
    if absent:
        lines.extend(f"{i + 1}. {name}" for i, name in enumerate(absent))
    else:
        lines.append("<i>Всі є!</i>")

    await cb.message.answer(join_lines_safe(lines), parse_mode="HTML")
    await cb.answer()


@dp.callback_query(F.data == "admin_list_users")
async def list_us_cb(cb: types.CallbackQuery):
    if cb.from_user.id not in ADMINS:
        return await cb.answer("❌ Доступ обмежено.", show_alert=True)

    conn = get_conn()
    us = conn.execute("SELECT user_id, name FROM users ORDER BY name").fetchall()
    conn.close()
    if not us:
        await cb.message.answer("База порожня.")
        return await cb.answer()

    lines = [f"👥 <b>СТУДЕНТИ В БОТІ ({len(us)}):</b>\n"]
    lines.extend(
        f"{i + 1}. {esc(u[1] or 'Без імені')} - ID: <code>{u[0]}</code>" for i, u in enumerate(us)
    )
    await cb.message.answer(join_lines_safe(lines), parse_mode="HTML")
    await cb.answer()


@dp.callback_query(F.data == "admin_broadcast")
async def bc_start(cb: types.CallbackQuery, state: FSMContext):
    if cb.from_user.id not in ADMINS:
        return await cb.answer("❌ Доступ обмежено.", show_alert=True)
    await cb.message.answer("Введіть текст оголошення для всієї групи (або /cancel):")
    await state.set_state(States.waiting_for_broadcast)
    await cb.answer()


@dp.message(States.waiting_for_broadcast)
async def bc_send(message: types.Message, state: FSMContext, bot: Bot):
    if message.from_user.id not in ADMINS:
        return
    if not message.text:
        return await message.answer("Надішліть текстове оголошення або /cancel.")

    conn = get_conn()
    us = conn.execute("SELECT user_id FROM users").fetchall()
    conn.close()
    c = 0
    body = f"📢 <b>ВАЖЛИВЕ ОГОЛОШЕННЯ:</b>\n\n{esc(message.text)}"
    for (uid,) in us:
        try:
            await bot.send_message(uid, body, parse_mode="HTML")
            c += 1
            await asyncio.sleep(0.04)
        except Exception:
            continue
    await state.clear()
    await message.answer(f"✅ Відправлено {c} студентам.")


@dp.callback_query(F.data == "admin_ban")
async def ban_start(cb: types.CallbackQuery, state: FSMContext):
    if cb.from_user.id not in ADMINS:
        return await cb.answer("❌ Доступ обмежено.", show_alert=True)
    await cb.message.answer("Введіть Telegram ID для блокування (або /cancel):")
    await state.set_state(States.waiting_for_ban_id)
    await cb.answer()


@dp.message(States.waiting_for_ban_id)
async def ban_proc(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMINS:
        return
    raw = (message.text or "").strip()
    if not raw.isdigit():
        return await message.answer("Введіть коректний числовий ID або /cancel.")
    tid = int(raw)
    if tid in ADMINS:
        return await message.answer("❌ Адміністратора заблокувати не можна.")
    conn = get_conn()
    conn.execute("INSERT OR IGNORE INTO banned (user_id) VALUES (?)", (tid,))
    conn.commit()
    conn.close()
    await state.clear()
    await message.answer(f"✅ Користувача <code>{tid}</code> заблоковано.", parse_mode="HTML")


@dp.callback_query(F.data == "admin_unban")
async def unban_start(cb: types.CallbackQuery, state: FSMContext):
    if cb.from_user.id not in ADMINS:
        return await cb.answer("❌ Доступ обмежено.", show_alert=True)
    await cb.message.answer("Введіть ID для розблокування (або /cancel):")
    await state.set_state(States.waiting_for_unban_id)
    await cb.answer()


@dp.message(States.waiting_for_unban_id)
async def unban_proc(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMINS:
        return
    raw = (message.text or "").strip()
    if not raw.isdigit():
        return await message.answer("Введіть коректний числовий ID або /cancel.")
    conn = get_conn()
    conn.execute("DELETE FROM banned WHERE user_id = ?", (int(raw),))
    conn.commit()
    conn.close()
    await state.clear()
    await message.answer("✅ Користувача розблоковано.")


@dp.callback_query(F.data == "admin_start_roll")
async def roll_start_cb(cb: types.CallbackQuery, bot: Bot):
    if cb.from_user.id not in ADMINS:
        return await cb.answer("❌ Доступ обмежено.", show_alert=True)

    conn = get_conn()
    conn.execute("DELETE FROM roll_call")
    conn.commit()
    us = conn.execute("SELECT user_id FROM users").fetchall()
    conn.close()

    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🙋‍♂️ Я ТУТ!", callback_data="mark_present")]]
    )
    sent = 0
    for (uid,) in us:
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


@dp.callback_query(F.data == "mark_present")
async def mark_pr_cb(cb: types.CallbackQuery):
    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO roll_call (user_id, name) VALUES (?, ?)",
        (cb.from_user.id, cb.from_user.full_name),
    )
    conn.commit()
    conn.close()
    await cb.answer("✅ Відмічено!")
    try:
        await cb.message.edit_text("✅ Ви відмітилися на занятті.")
    except TelegramBadRequest:
        pass


@dp.callback_query(F.data == "admin_diag")
async def diag_cb(cb: types.CallbackQuery):
    if cb.from_user.id not in ADMINS:
        return await cb.answer("❌ Доступ обмежено.", show_alert=True)

    lines = ["🧪 <b>ДІАГНОСТИКА НОВОГО РОЗКЛАДУ</b>\n"]
    for day, week_map in SCHEDULE.items():
        lines.append(f"📅 <b>{day.upper()}</b>")
        for week_name, txt in week_map.items():
            if not txt or txt == "Занять немає":
                lines.append(f"🔹 <i>{week_name}:</i> Занять немає")
            else:
                lines.append(f"🔹 <i>{week_name}:</i>\n{esc(txt)}")
        lines.append("───────────────")
    await cb.message.answer(join_lines_safe(lines), parse_mode="HTML")
    await cb.answer()


# --- 8. ДОМАШНЄ ЗАВДАННЯ З ПЕРСОНАЛЬНИМИ ГАЛОЧКАМИ ---
@dp.message(F.text == "📝 Домашнє завдання")
async def show_hw(message: types.Message, state: FSMContext):
    await state.clear()
    text, reply_markup = build_hw_payload(message.from_user.id)
    await message.answer(text, reply_markup=reply_markup, parse_mode="HTML")


@dp.callback_query(F.data.startswith("toggle_hw:"))
async def toggle_hw_status(cb: types.CallbackQuery):
    try:
        idx = int(cb.data.split(":", 1)[1])
    except (IndexError, ValueError):
        return await cb.answer("Некоректний предмет.")

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT subject FROM homework ORDER BY subject")
    subjects = [row[0] for row in cur.fetchall()]

    if idx < 0 or idx >= len(subjects):
        conn.close()
        return await cb.answer("Предмет не знайдено.")

    subject = subjects[idx]
    user_id = cb.from_user.id

    cur.execute("SELECT 1 FROM user_hw_status WHERE user_id = ? AND subject = ?", (user_id, subject))
    exists = cur.fetchone()

    if exists:
        cur.execute("DELETE FROM user_hw_status WHERE user_id = ? AND subject = ?", (user_id, subject))
        ans = f"Позначено як невиконане: {subject}"
    else:
        cur.execute("INSERT OR REPLACE INTO user_hw_status (user_id, subject) VALUES (?, ?)", (user_id, subject))
        ans = f"Виконано: {subject}! 🎉"

    conn.commit()
    conn.close()
    await cb.answer(ans)

    text, reply_markup = build_hw_payload(user_id)
    try:
        await cb.message.edit_text(text, reply_markup=reply_markup, parse_mode="HTML")
    except TelegramBadRequest:
        pass


@dp.callback_query(F.data == "admin_edit_hw")
async def edit_hw_start(cb: types.CallbackQuery):
    if cb.from_user.id not in ADMINS:
        return await cb.answer("❌ Доступ обмежено.", show_alert=True)

    subs = list(TEACHERS_DATA.keys())
    kb = [[InlineKeyboardButton(text=s[:45], callback_data=f"edit_hw:{i}")] for i, s in enumerate(subs)]
    try:
        await cb.message.edit_text(
            "Оберіть предмет для редагування ДЗ:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb)
        )
    except TelegramBadRequest:
        pass
    await cb.answer()


@dp.callback_query(F.data.startswith("edit_hw:"))
async def edit_hw_get(cb: types.CallbackQuery, state: FSMContext):
    if cb.from_user.id not in ADMINS:
        return await cb.answer("❌ Доступ обмежено.", show_alert=True)

    try:
        idx = int(cb.data.split(":", 1)[1])
    except (IndexError, ValueError):
        return await cb.answer("Некоректний предмет.")

    subs = list(TEACHERS_DATA.keys())
    if idx < 0 or idx >= len(subs):
        return await cb.answer("Предмет не знайдено.")

    s = subs[idx]
    await state.update_data(hw_subject=s)
    await state.set_state(States.waiting_for_hw_text)
    await cb.message.answer(
        f"Введіть ДЗ для <b>{esc(s)}</b> (або <code>-</code> щоб видалити завдання):",
        parse_mode="HTML",
    )
    await cb.answer()


@dp.message(States.waiting_for_hw_text)
async def hw_save(message: types.Message, state: FSMContext):
    if message.from_user.id not in ADMINS:
        return
    if not message.text:
        return await message.answer("Надішліть текст завдання або <code>-</code> для видалення.", parse_mode="HTML")

    data = await state.get_data()
    s = data.get("hw_subject")
    if not s:
        await state.clear()
        return await message.answer("⚠️ Спочатку виберіть предмет для редагування.")

    conn = get_conn()
    if message.text.strip() == "-":
        conn.execute("DELETE FROM homework WHERE subject = ?", (s,))
        conn.execute("DELETE FROM user_hw_status WHERE subject = ?", (s,))
        msg = f"🗑 ДЗ з предмета <b>{esc(s)}</b> видалено."
    else:
        conn.execute("INSERT OR REPLACE INTO homework (subject, task) VALUES (?, ?)", (s, message.text.strip()))
        conn.execute("DELETE FROM user_hw_status WHERE subject = ?", (s,))
        msg = f"✅ Домашнє завдання з <b>{esc(s)}</b> оновлено!"
    conn.commit()
    conn.close()

    await state.clear()
    await message.answer(msg, parse_mode="HTML")


# --- 9. ЗАПУСК ---
async def main():
    if not API_TOKEN:
        raise RuntimeError("Не задано змінну оточення BOT_TOKEN!")

    init_db()
    bot = Bot(token=API_TOKEN)
    await bot.delete_webhook(drop_pending_updates=True)
    try:
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Почати роботу / оновити меню"),
                BotCommand(command="cancel", description="Скасувати поточну дію"),
            ]
        )
        await bot.set_my_description(
            "Бот 2 групи: актуальний розклад за чисельником і знаменником, швидкі посилання на Zoom/Meet, домашні завдання з відмітками виконання та перекличка."
        )
    except Exception:
        pass

    try:
        await dp.start_polling(bot, polling_timeout=30)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    asyncio.run(main())

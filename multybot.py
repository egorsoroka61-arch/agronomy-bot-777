import asyncio
import logging
import os
import sqlite3
import time as time_mod
from datetime import datetime, time, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from aiogram import BaseMiddleware, Bot, Dispatcher, F, types
from aiogram.exceptions import TelegramNetworkError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

# --- 1. КОНФІГУРАЦІЯ ТА ІЗОЛЯЦІЯ МУЛЬТИБОТА ---
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip().strip('"').strip("'")
BOT_ID = BOT_TOKEN.split(":")[0] if ":" in BOT_TOKEN else "default"

# Автоматична ізоляція бази даних для кожного бота, якщо DB_PATH не задано індивідуально
DEFAULT_DB_PATH = f"/app/data/group_{BOT_ID}.db"
DB_PATH = os.getenv("DB_PATH", DEFAULT_DB_PATH).strip()
GROUP_NAME = os.getenv("GROUP_NAME", "Група").strip()

SUPERADMINS = {1604690472}
DEFAULT_ADMINS = {1604690472}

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

REMINDER_LEAD_MINUTES = 10
START_MONOTONIC = time_mod.monotonic()

INITIAL_SCHEDULE = [
    ("Понеділок", "Обидва", 1, "Землеробство", "Практика", "Іванюк М.Ф.", "https://us04web.zoom.us/j/78441875391?pwd=RUJ2RjVoVXlyZFVhNEltOVBjcjRTUT09"),
    ("Понеділок", "Чисельник", 2, "Фізіологія рослин з основами біохімії", "Практика", "Несторова Наталія Георгіївна", "https://meet.google.com/gxu-vzxu-ing"),
    ("Понеділок", "Знаменник", 2, "Землеробство", "Практика", "Іванюк М.Ф.", "https://us04web.zoom.us/j/78441875391?pwd=RUJ2RjVoVXlyZFVhNEltOVBjcjRTUT09"),
    ("Понеділок", "Чисельник", 3, "Безпека праці і життєдіяльності", "Практика", "Бондарь Валерія Іванівна", "https://us04web.zoom.us/j/5970256096?pwd=bXhyYVBMcTVOaFA1YXc3Q2J4dTJyZz09"),
    ("Вівторок", "Чисельник", 1, "Грунтознавство з основами геології", "Практика", "Забалуєв В.О.", "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFl0blFzekZkQmNxOHVCMDY5UT09"),
    ("Вівторок", "Знаменник", 1, "Технології тваринництва пасіка", "Практика", "Викладач кафедри конярства і бджільництва", "https://nubip-edu-ua.zoom.us/j/8127633515?pwd=QTEzRXQ0YWFyalZPUTZJbGlMbTMrdz09&omn=85477024245"),
    ("Вівторок", "Обидва", 2, "Фізіологія рослин з основами біохімії", "Лекція", "Андрій Бабицький", "https://meet.google.com/ogk-spgc-hfc"),
    ("Вівторок", "Обидва", 3, "Землеробство", "Лекція", "Танчик Семен Петрович", "https://us04web.zoom.us/j/88442918096?pwd=ZkR6VW5rbEUwcXBVVFlXZE93aXBQUT09"),
    ("Середа", "Обидва", 1, "Генетика", "Лекція", "Башкірова Н.В.", "https://us05web.zoom.us/j/5817763423?pwd=EwPy3tEsBaMag6Sf6h94AACWTv16EY.1"),
    ("Середа", "Чисельник", 2, "Генетика", "Практика", "Дмитренко Ю.М.", "https://us05web.zoom.us/j/2503982715?pwd=WXlJdU0vdzh4QWZiYXJqTjVZMkxZdz09"),
    ("Середа", "Знаменник", 2, "Грунтознавство з основами геології", "Практика", "Забалуєв В.О.", "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFl0blFzekZkQmNxOHVCMDY5UT09"),
    ("Середа", "Обидва", 3, "Сільськогосподарська ентомологія", "Лекція", "Пасічник Олена Петрівна", "https://meet.google.com/boj-ojhk-qhr"),
    ("Четвер", "Обидва", 1, "Грунтознавство з основами геології", "Лекція", "Забалуєв Віктор Олексійович", "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFl0blFzekZkQmNxOHVCMDY5UT09"),
    ("Четвер", "Чисельник", 2, "Сільськогосподарська ентомологія", "Практика", "Пасічник Лариса Петрівна", "https://meet.google.com/boj-ojhk-qhr"),
    ("Четвер", "Знаменник", 2, "Генетика", "Практика", "Дмитренко Ю.М.", "https://us05web.zoom.us/j/2503982715?pwd=WXlJdU0vdzh4QWZiYXJqTjVZMkxZdz09"),
    ("П'ятниця", "Обидва", 1, "Основи національного спротиву", "Лекція", "Корнєєв Юрій Валентинович", "https://nubip-edu-ua.zoom.us/j/8220982428?pwd=bmM3bjlvWXgzZFdvZmJCVUVBQlBWUT09"),
]

dp = Dispatcher()
stop_event = asyncio.Event()


class NetworkNoiseFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        noisy_markers = (
            "Failed to fetch updates",
            "Sleep for",
            "ClientConnectorError",
            "ServerDisconnectedError",
            "ClientOSError",
        )
        if record.levelno < logging.ERROR and any(m in msg for m in noisy_markers):
            return False
        if record.exc_info and record.exc_info[0] is TelegramNetworkError:
            return False
        return True


class GroupStates(StatesGroup):
    st_wait_hw_text = State()
    st_wait_link_url = State()
    st_wait_teacher_name = State()
    st_wait_broadcast = State()
    st_wait_ban_id = State()
    st_wait_unban_id = State()
    st_wait_add_admin = State()
    stud_wait_report = State()


def esc_md(text: str) -> str:
    if not text:
        return ""
    for ch in ("\\", "_", "*", "`", "["):
        text = text.replace(ch, f"\\{ch}")
    return text


# --- 2. НАДІЙНА РОБОТА З БАЗОЮ ДАНИХ ---
def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=20)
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
        CREATE TABLE IF NOT EXISTS schedule_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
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
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS admins (
            user_id INTEGER PRIMARY KEY,
            full_name TEXT DEFAULT ''
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            name TEXT,
            reminders_enabled INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    user_cols = {row[1] for row in cur.execute("PRAGMA table_info(users)").fetchall()}
    if "reminders_enabled" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN reminders_enabled INTEGER NOT NULL DEFAULT 1")

    cur.execute("CREATE TABLE IF NOT EXISTS banned (user_id INTEGER PRIMARY KEY)")
    cur.execute("CREATE TABLE IF NOT EXISTS homework (subject TEXT PRIMARY KEY, task TEXT NOT NULL)")
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS user_hw_status (
            user_id INTEGER NOT NULL,
            subject TEXT NOT NULL,
            PRIMARY KEY (user_id, subject)
        )
        """
    )
    cur.execute("CREATE TABLE IF NOT EXISTS roll_call (user_id INTEGER PRIMARY KEY, name TEXT)")

    for uid in DEFAULT_ADMINS:
        cur.execute("INSERT OR IGNORE INTO admins (user_id, full_name) VALUES (?, ?)", (uid, "Адміністратор"))

    sched_count = cur.execute("SELECT COUNT(*) FROM schedule_items").fetchone()[0]
    if sched_count == 0:
        cur.executemany(
            """
            INSERT INTO schedule_items (day_name, week_type, pair_num, subject, lesson_type, teacher, link)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            INITIAL_SCHEDULE,
        )

    conn.commit()
    conn.close()


def get_admin_set() -> set:
    conn = get_conn()
    rows = conn.execute("SELECT user_id FROM admins").fetchall()
    conn.close()
    return {r[0] for r in rows} | SUPERADMINS


def is_admin(user_id: int) -> bool:
    return user_id in get_admin_set()


def is_superadmin(user_id: int) -> bool:
    return user_id in SUPERADMINS


def get_schedule_list() -> List[dict]:
    conn = get_conn()
    rows = conn.execute(
        """
        SELECT id, day_name, week_type, pair_num, subject, lesson_type, teacher, link
        FROM schedule_items
        ORDER BY pair_num ASC, id ASC
        """
    ).fetchall()
    conn.close()
    return [
        {
            "id": r[0],
            "day_name": r[1],
            "week_type": r[2],
            "pair_num": r[3],
            "subject": r[4],
            "lesson_type": r[5],
            "teacher": r[6],
            "link": r[7],
        }
        for r in rows
    ]


def create_db_backup(out_path: str) -> str:
    src = get_conn()
    dst = sqlite3.connect(out_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return out_path


def get_now_ua() -> datetime:
    return datetime.now(UA_TZ)


def get_week_type(target_dt: Optional[datetime] = None) -> str:
    dt = target_dt or get_now_ua()
    week_num = dt.isocalendar()[1]
    return "Знаменник" if week_num % 2 != 0 else "Чисельник"


def get_day_lessons(day_name: str, week_type: str) -> List[dict]:
    sched = get_schedule_list()
    return [
        x
        for x in sched
        if x["day_name"] == day_name and x["week_type"] in ("Обидва", week_type)
    ]


def get_server_status_text() -> str:
    uptime_sec = int(time_mod.monotonic() - START_MONOTONIC)
    days, rem = divmod(uptime_sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins, _ = divmod(rem, 60)
    uptime_str = f"{days}д {hours}г {mins}хв" if days else f"{hours}г {mins}хв"

    db_size_kb = os.path.getsize(DB_PATH) / 1024 if os.path.exists(DB_PATH) else 0.0

    mem_line = "Недоступно"
    if os.path.exists("/proc/meminfo"):
        try:
            mem_info = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.split(":")
                    if len(parts) == 2:
                        mem_info[parts[0].strip()] = int(parts[1].strip().split()[0])
            total_mb = mem_info.get("MemTotal", 0) // 1024
            avail_mb = mem_info.get("MemAvailable", 0) // 1024
            used_mb = max(0, total_mb - avail_mb)
            mem_line = f"{used_mb} / {total_mb} МБ (вільно {avail_mb} МБ)"
        except Exception:
            pass

    conn = get_conn()
    total_students = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    rem_on = conn.execute("SELECT COUNT(*) FROM users WHERE reminders_enabled = 1").fetchone()[0]
    total_pairs = conn.execute("SELECT COUNT(*) FROM schedule_items").fetchone()[0]
    conn.close()

    return (
        f"📊 *Статус бота ({esc_md(GROUP_NAME)})*\n\n"
        f"⏱ *Аптайм:* `{uptime_str}`\n"
        f"🧠 *Пам'ять (RAM):* `{mem_line}`\n"
        f"🗄 *Розмір БД:* `{db_size_kb:.1f} КБ`\n"
        f"👥 *Студентів у групі:* `{total_students}` (нагадування: `{rem_on}`)\n"
        f"📚 *Записів розкладу:* `{total_pairs}`"
    )


# --- 3. MIDDLEWARE ---
class BanCheckMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user and not is_admin(user.id):
            try:
                conn = get_conn()
                banned = conn.execute("SELECT 1 FROM banned WHERE user_id = ?", (user.id,)).fetchone()
                conn.close()
                if banned:
                    return
            except Exception:
                pass
        return await handler(event, data)


dp.message.middleware(BanCheckMiddleware())
dp.callback_query.middleware(BanCheckMiddleware())


# --- 4. КЛАВІАТУРИ ---
def get_main_kb(user_id: int) -> ReplyKeyboardMarkup:
    kb = [
        [KeyboardButton(text="🏫 Очний розклад"), KeyboardButton(text="🌐 Онлайн заняття")],
        [KeyboardButton(text="🔔 Дзвінки"), KeyboardButton(text="📝 Домашка")],
        [KeyboardButton(text="📋 Перекличка"), KeyboardButton(text="⚠️ Повідомити про помилку")],
    ]
    if is_admin(user_id):
        kb.append([KeyboardButton(text="⚙️ Адмінка групи")])
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)


def get_admin_kb(user_id: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="📢 Розсилка групі", callback_data="st_broadcast")],
        [
            InlineKeyboardButton(text="📝 Змінити ДЗ", callback_data="st_edit_hw"),
            InlineKeyboardButton(text="🗑 Очистити ДЗ", callback_data="st_clear_hw"),
        ],
        [
            InlineKeyboardButton(text="🔗 Змінити посилання", callback_data="st_edit_link"),
            InlineKeyboardButton(text="👨‍🏫 Змінити викладача", callback_data="st_edit_teacher"),
        ],
        [InlineKeyboardButton(text="📋 Список переклички", callback_data="st_roll_list")],
        [
            InlineKeyboardButton(text="🔨 Бан по ID", callback_data="st_ban"),
            InlineKeyboardButton(text="🔓 Розбан по ID", callback_data="st_unban"),
        ],
    ]
    if is_superadmin(user_id):
        rows.append([InlineKeyboardButton(text="👑 Додати старосту (ID)", callback_data="st_add_admin")])
        rows.append(
            [
                InlineKeyboardButton(text="📊 Статус бота", callback_data="st_status"),
                InlineKeyboardButton(text="💾 Бекап БД зараз", callback_data="st_backup_now"),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_schedule_view(mode: str, scope: str) -> tuple[str, InlineKeyboardMarkup]:
    now = get_now_ua()

    def nav_row(active_scope: str) -> List[InlineKeyboardButton]:
        return [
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

    if scope == "week":
        week = get_week_type(now)
        icon = "🏫" if mode == "off" else "🌐"
        title_mode = "Очний розклад на тиждень" if mode == "off" else "Онлайн розклад на тиждень"
        lines = [f"{icon} *{title_mode} ({esc_md(GROUP_NAME)})*\nТиждень: *{week}*\n"]
        has_any = False

        for d_name in DAYS_UA[:6]:
            lessons = get_day_lessons(d_name, week)
            if not lessons:
                continue
            has_any = True
            lines.append(f"📌 *{d_name}:*")
            for les in lessons:
                s_esc = esc_md(les["subject"])
                t_esc = esc_md(les["teacher"])
                if mode == "on" and les["link"] and les["link"].startswith("http"):
                    lines.append(
                        f"  {les['pair_num']}. [{s_esc}]({les['link']}) ({les['lesson_type']}) — {t_esc}"
                    )
                else:
                    lines.append(
                        f"  {les['pair_num']}. *{s_esc}* ({les['lesson_type']}) — {t_esc}"
                    )
            lines.append("")

        if not has_any:
            lines.append("Пар на цей тиждень ще не додано.")

        return "\n".join(lines).strip(), InlineKeyboardMarkup(inline_keyboard=[nav_row("week")])

    target_dt = now if scope == "today" else now + timedelta(days=1)
    label_day = "Сьогодні" if scope == "today" else "Завтра"
    day_idx = target_dt.weekday()
    week = get_week_type(target_dt)

    if day_idx == 6:
        text = (
            f"📅 *{label_day} — Неділя* ({target_dt.strftime('%d.%m')})\n"
            "Вихідний! Пар немає 😊"
        )
        return text, InlineKeyboardMarkup(inline_keyboard=[nav_row(scope)])

    day_name = DAYS_UA[day_idx]
    lessons = get_day_lessons(day_name, week)

    if not lessons:
        text = (
            f"📅 *{label_day}: {day_name}* ({target_dt.strftime('%d.%m')}, {week})\n"
            "Пар немає! 🎉"
        )
        return text, InlineKeyboardMarkup(inline_keyboard=[nav_row(scope)])

    if mode == "off":
        lines = [
            f"🏫 *Очний розклад ({esc_md(GROUP_NAME)})*\n"
            f"📅 {label_day}: *{day_name}* ({target_dt.strftime('%d.%m')}) | *{week}*\n"
        ]
        for les in lessons:
            lines.append(
                f"{les['pair_num']}️⃣ *{esc_md(les['subject'])}* ({les['lesson_type']})\n"
                f"👨‍🏫 {esc_md(les['teacher'])}\n"
            )
        return "\n".join(lines).strip(), InlineKeyboardMarkup(inline_keyboard=[nav_row(scope)])

    lines = [
        f"🌐 *Онлайн заняття ({esc_md(GROUP_NAME)})*\n"
        f"📅 {label_day}: *{day_name}* ({target_dt.strftime('%d.%m')}) | *{week}*\n"
    ]
    kb_rows = []
    for les in lessons:
        lines.append(
            f"{les['pair_num']}️⃣ *{esc_md(les['subject'])}* ({les['lesson_type']})\n"
            f"👨‍🏫 {esc_md(les['teacher'])}\n"
        )
        if les["link"] and les["link"].startswith("http"):
            kb_rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🔗 {les['pair_num']} пара: {les['subject'][:28]}",
                        url=les["link"],
                    )
                ]
            )
    kb_rows.append(nav_row(scope))
    return "\n".join(lines).strip(), InlineKeyboardMarkup(inline_keyboard=kb_rows)


# --- 5. ОСНОВНІ ХЕНДЛЕРИ ---
@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO users (user_id, name, reminders_enabled) VALUES (?, ?, 1)",
        (message.from_user.id, message.from_user.full_name),
    )
    conn.commit()
    conn.close()

    await message.answer(
        f"Вітаю, *{esc_md(message.from_user.first_name)}*! 👋\n"
        f"Ви підключені до бота групи *{esc_md(GROUP_NAME)}*.\n"
        f"Команда /reminders дозволяє вмикати або вимикати нагадування за 10 хв до пари.",
        reply_markup=get_main_kb(message.from_user.id),
        parse_mode="Markdown",
    )


@dp.message(Command("cancel"))
async def cmd_cancel(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("❌ Дію скасовано.")


@dp.message(Command("reminders"))
async def cmd_reminders(message: types.Message):
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO users (user_id, name, reminders_enabled) VALUES (?, ?, 1)",
        (message.from_user.id, message.from_user.full_name),
    )
    row = conn.execute(
        "SELECT reminders_enabled FROM users WHERE user_id = ?", (message.from_user.id,)
    ).fetchone()
    current = row[0] if row else 1
    new_val = 0 if current else 1
    conn.execute(
        "UPDATE users SET reminders_enabled = ? WHERE user_id = ?",
        (new_val, message.from_user.id),
    )
    conn.commit()
    conn.close()

    if new_val:
        await message.answer("🔔 Нагадування за 10 хвилин до початку пари *увімкнено*.", parse_mode="Markdown")
    else:
        await message.answer(
            "🔕 Нагадування перед парами *вимкнено*. Натисніть /reminders, щоб увімкнути знову.",
            parse_mode="Markdown",
        )


@dp.callback_query(F.data == "rem_off")
async def cb_rem_off(call: types.CallbackQuery):
    conn = get_conn()
    conn.execute("UPDATE users SET reminders_enabled = 0 WHERE user_id = ?", (call.from_user.id,))
    conn.commit()
    conn.close()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🔔 Увімкнути знову", callback_data="rem_on")]]
    )
    try:
        await call.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        pass
    await call.answer("🔕 Нагадування вимкнено")


@dp.callback_query(F.data == "rem_on")
async def cb_rem_on(call: types.CallbackQuery):
    conn = get_conn()
    conn.execute("UPDATE users SET reminders_enabled = 1 WHERE user_id = ?", (call.from_user.id,))
    conn.commit()
    conn.close()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🔕 Вимкнути нагадування", callback_data="rem_off")]]
    )
    try:
        await call.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        pass
    await call.answer("🔔 Нагадування увімкнено")


@dp.message(F.text == "🏫 Очний розклад")
async def show_offline(message: types.Message):
    text, kb = build_schedule_view(mode="off", scope="today")
    await message.answer(text, reply_markup=kb, parse_mode="Markdown")


@dp.message(F.text == "🌐 Онлайн заняття")
async def show_online(message: types.Message):
    text, kb = build_schedule_view(mode="on", scope="today")
    await message.answer(text, reply_markup=kb, parse_mode="Markdown", disable_web_page_preview=True)


@dp.callback_query(F.data.startswith("sch:"))
async def cb_switch_schedule(call: types.CallbackQuery):
    try:
        parts = call.data.split(":")
        if len(parts) < 3:
            return await call.answer("Оновіть меню", show_alert=True)
        _, mode, scope = parts
        text, kb = build_schedule_view(mode=mode, scope=scope)
        await call.message.edit_text(
            text, reply_markup=kb, parse_mode="Markdown", disable_web_page_preview=True
        )
    except Exception:
        pass
    await call.answer()


@dp.message(F.text == "🔔 Дзвінки")
async def show_bells(message: types.Message):
    now = get_now_ua().time()
    lines = ["🔔 *Розклад дзвінків та поточний статус:*\n"]
    found = False

    for i, (s, e, num) in enumerate(LESSON_TIMES):
        if s <= now <= e:
            rem = (e.hour * 60 + e.minute) - (now.hour * 60 + now.minute)
            lines.append(f"🟢 *{num} пара: {s.strftime('%H:%M')}–{e.strftime('%H:%M')}* (до кінця {rem} хв)")
            found = True
        else:
            lines.append(f"⚪️ {num} пара: {s.strftime('%H:%M')}–{e.strftime('%H:%M')}")
            if not found and i < len(LESSON_TIMES) - 1:
                ns = LESSON_TIMES[i + 1][0]
                if e < now < ns:
                    rem = (ns.hour * 60 + ns.minute) - (now.hour * 60 + now.minute)
                    lines.append(f"   ☕️ *Зараз перерва* (до {num + 1} пари {rem} хв)")
                    found = True

    await message.answer("\n".join(lines), parse_mode="Markdown")


# --- 6. ДОМАШНЄ ЗАВДАННЯ ---
@dp.message(F.text == "📝 Домашка")
async def show_hw(message: types.Message):
    conn = get_conn()
    rows = conn.execute("SELECT subject, task FROM homework").fetchall()
    done_rows = conn.execute(
        "SELECT subject FROM user_hw_status WHERE user_id = ?", (message.from_user.id,)
    ).fetchall()
    conn.close()

    if not rows:
        return await message.answer("🎉 Актуальних домашніх завдань поки немає!")

    done_set = {r[0] for r in done_rows}
    lines = ["📝 *Домашні завдання групи:*\n"]
    kb = []
    for idx, (subj, task) in enumerate(rows):
        is_done = subj in done_set
        mark = "✅" if is_done else "⬜️"
        lines.append(f"{mark} *{esc_md(subj)}:*\n└ {esc_md(task)}\n")
        kb.append(
            [
                InlineKeyboardButton(
                    text=f"{'Скасувати' if is_done else 'Виконано'}: {subj[:25]}",
                    callback_data=f"hw_tog:{idx}",
                )
            ]
        )

    await message.answer(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="Markdown",
    )


@dp.callback_query(F.data.startswith("hw_tog:"))
async def toggle_hw(call: types.CallbackQuery):
    try:
        idx = int(call.data.split(":")[1])
    except Exception:
        return await call.answer("Помилка даних")

    conn = get_conn()
    rows = conn.execute("SELECT subject, task FROM homework").fetchall()
    if idx >= len(rows):
        conn.close()
        return await call.answer("Список оновився, відкрийте знову.")

    subj = rows[idx][0]
    exists = conn.execute(
        "SELECT 1 FROM user_hw_status WHERE user_id = ? AND subject = ?",
        (call.from_user.id, subj),
    ).fetchone()
    if exists:
        conn.execute(
            "DELETE FROM user_hw_status WHERE user_id = ? AND subject = ?",
            (call.from_user.id, subj),
        )
    else:
        conn.execute(
            "INSERT INTO user_hw_status (user_id, subject) VALUES (?, ?)",
            (call.from_user.id, subj),
        )
    conn.commit()
    done_set = {
        r[0]
        for r in conn.execute(
            "SELECT subject FROM user_hw_status WHERE user_id = ?", (call.from_user.id,)
        ).fetchall()
    }
    conn.close()

    lines = ["📝 *Домашні завдання групи:*\n"]
    kb = []
    for i, (s, t) in enumerate(rows):
        is_done = s in done_set
        mark = "✅" if is_done else "⬜️"
        lines.append(f"{mark} *{esc_md(s)}:*\n└ {esc_md(t)}\n")
        kb.append(
            [
                InlineKeyboardButton(
                    text=f"{'Скасувати' if is_done else 'Виконано'}: {s[:25]}",
                    callback_data=f"hw_tog:{i}",
                )
            ]
        )
    try:
        await call.message.edit_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
            parse_mode="Markdown",
        )
    except Exception:
        pass
    await call.answer("Оновлено!")


# --- 7. ПЕРЕКЛИЧКА ТА ЗВ'ЯЗОК ЗІ СТАРОСТОЮ ---
@dp.message(F.text == "📋 Перекличка")
async def roll_call_msg(message: types.Message):
    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO roll_call (user_id, name) VALUES (?, ?)",
        (message.from_user.id, message.from_user.full_name),
    )
    count = conn.execute("SELECT COUNT(*) FROM roll_call").fetchone()[0]
    conn.commit()
    conn.close()
    await message.answer(f"🙋‍♂️ Ви відмітились на парі!\nЗагалом відмітилось у групі: *{count}*", parse_mode="Markdown")


@dp.message(F.text == "⚠️ Повідомити про помилку")
async def report_start(message: types.Message, state: FSMContext):
    await state.set_state(GroupStates.stud_wait_report)
    await message.answer("✍️ Опишіть проблему з посиланням або розкладом (або /cancel для скасування):")


@dp.message(GroupStates.stud_wait_report)
async def report_send(message: types.Message, state: FSMContext, bot: Bot):
    await state.clear()
    text = (
        f"⚠️ *Звернення від студента ({esc_md(GROUP_NAME)})*\n"
        f"Від: {esc_md(message.from_user.full_name)} (`{message.from_user.id}`)\n\n"
        f"{esc_md(message.text or '')}"
    )
    admin_set = get_admin_set()
    for uid in admin_set:
        try:
            await bot.send_message(uid, text, parse_mode="Markdown")
        except Exception:
            pass
    await message.answer("✅ Повідомлення надіслано адміністрації групи!")


# --- 8. АДМІНКА ГРУПИ ---
@dp.message(F.text == "⚙️ Адмінка групи")
async def open_admin_panel(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    await message.answer(
        f"⚙️ *Панель керування ({esc_md(GROUP_NAME)})*",
        reply_markup=get_admin_kb(message.from_user.id),
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "st_status")
async def st_status(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return
    await call.message.answer(get_server_status_text(), parse_mode="Markdown")
    await call.answer()


@dp.callback_query(F.data == "st_backup_now")
async def st_backup_now(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return
    ts = get_now_ua().strftime("%Y%m%d_%H%M")
    tmp_path = f"/tmp/group_backup_{BOT_ID}_{ts}.db"
    try:
        create_db_backup(tmp_path)
        await call.message.answer_document(
            FSInputFile(tmp_path),
            caption=f"💾 Резервна копія БД `{esc_md(GROUP_NAME)}` (`{get_now_ua().strftime('%d.%m.%Y %H:%M')}`)",
            parse_mode="Markdown",
        )
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
    await call.answer("Бекап створено!")


@dp.callback_query(F.data == "st_add_admin")
async def st_add_admin_prompt(call: types.CallbackQuery, state: FSMContext):
    if not is_superadmin(call.from_user.id):
        return
    await state.set_state(GroupStates.st_wait_add_admin)
    await call.message.answer("👑 Введіть Telegram ID нового старости (або /cancel):")
    await call.answer()


@dp.message(GroupStates.st_wait_add_admin)
async def st_add_admin_save(message: types.Message, state: FSMContext):
    if not is_superadmin(message.from_user.id):
        return
    if not (message.text or "").strip().isdigit():
        return await message.answer("❌ ID має складатися лише з цифр.")
    uid = int(message.text.strip())
    await state.clear()
    conn = get_conn()
    conn.execute("INSERT OR REPLACE INTO admins (user_id, full_name) VALUES (?, ?)", (uid, f"ID {uid}"))
    conn.commit()
    conn.close()
    await message.answer(f"✅ Користувача `{uid}` додано до списку адміністраторів групи.", parse_mode="Markdown")


@dp.callback_query(F.data == "st_roll_list")
async def st_roll_list(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    conn = get_conn()
    rows = conn.execute("SELECT name FROM roll_call").fetchall()
    conn.close()
    names = "\n".join([f"{i + 1}. {esc_md(r[0])}" for i, r in enumerate(rows)]) or "Список порожній"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🗑 Очистити список", callback_data="st_roll_clear")]]
    )
    await call.message.answer(f"📋 *Відмітились сьогодні ({len(rows)}):*\n\n{names}", reply_markup=kb, parse_mode="Markdown")
    await call.answer()


@dp.callback_query(F.data == "st_roll_clear")
async def st_roll_clear(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    conn = get_conn()
    conn.execute("DELETE FROM roll_call")
    conn.commit()
    conn.close()
    try:
        await call.message.edit_text("🗑 Список переклички очищено.")
    except Exception:
        pass
    await call.answer()


@dp.callback_query(F.data == "st_broadcast")
async def st_broadcast_start(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(GroupStates.st_wait_broadcast)
    await call.message.answer("📢 Введіть текст оголошення для студентів групи (або /cancel):")
    await call.answer()


@dp.message(GroupStates.st_wait_broadcast)
async def st_broadcast_send(message: types.Message, state: FSMContext, bot: Bot):
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    conn = get_conn()
    users = [r[0] for r in conn.execute("SELECT user_id FROM users").fetchall()]
    conn.close()
    sent = 0
    for uid in users:
        try:
            await bot.send_message(uid, f"📢 *Оголошення від старости:*\n\n{message.text}", parse_mode="Markdown")
            sent += 1
        except Exception:
            pass
    await message.answer(f"✅ Оголошення надіслано {sent} студентам.")


@dp.callback_query(F.data == "st_edit_hw")
async def st_edit_hw_choose(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    sched = get_schedule_list()
    subjects = sorted({x["subject"] for x in sched})
    kb = [[InlineKeyboardButton(text=s, callback_data=f"st_hw_s:{i}")] for i, s in enumerate(subjects)]
    await call.message.answer("Оберіть предмет для зміни ДЗ:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await call.answer()


@dp.callback_query(F.data.startswith("st_hw_s:"))
async def st_edit_hw_prompt(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    try:
        idx = int(call.data.split(":")[1])
    except Exception:
        return await call.answer("Помилка даних")
    sched = get_schedule_list()
    subjects = sorted({x["subject"] for x in sched})
    if idx >= len(subjects):
        return await call.answer("Помилка вибору.")
    subj = subjects[idx]
    await state.update_data(st_hw_subj=subj)
    await state.set_state(GroupStates.st_wait_hw_text)
    await call.message.answer(f"✍️ Введіть нове ДЗ для предмета *{esc_md(subj)}*:", parse_mode="Markdown")
    await call.answer()


@dp.message(GroupStates.st_wait_hw_text)
async def st_edit_hw_save(message: types.Message, state: FSMContext):
    data = await state.get_data()
    subj = data.get("st_hw_subj")
    if not subj:
        await state.clear()
        return await message.answer("❌ Помилка стану. Почніть спочатку.")
    await state.clear()
    conn = get_conn()
    conn.execute("INSERT OR REPLACE INTO homework (subject, task) VALUES (?, ?)", (subj, message.text))
    conn.execute("DELETE FROM user_hw_status WHERE subject = ?", (subj,))
    conn.commit()
    conn.close()
    await message.answer(f"✅ ДЗ з предмета *{esc_md(subj)}* оновлено!", parse_mode="Markdown")


@dp.callback_query(F.data == "st_clear_hw")
async def st_clear_hw_menu(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    conn = get_conn()
    rows = conn.execute("SELECT subject FROM homework").fetchall()
    conn.close()
    if not rows:
        await call.message.answer("Список ДЗ порожній.")
        return await call.answer()
    kb = [[InlineKeyboardButton(text=f"🗑 {r[0]}", callback_data=f"st_hw_del:{i}")] for i, r in enumerate(rows)]
    await call.message.answer("Натисніть на предмет, щоб видалити ДЗ:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await call.answer()


@dp.callback_query(F.data.startswith("st_hw_del:"))
async def st_clear_hw_exec(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    try:
        idx = int(call.data.split(":")[1])
    except Exception:
        return await call.answer("Помилка даних")
    conn = get_conn()
    rows = conn.execute("SELECT subject FROM homework").fetchall()
    if idx < len(rows):
        subj = rows[idx][0]
        conn.execute("DELETE FROM homework WHERE subject = ?", (subj,))
        conn.execute("DELETE FROM user_hw_status WHERE subject = ?", (subj,))
        conn.commit()
    conn.close()
    try:
        await call.message.edit_text("✅ Завдання видалено.")
    except Exception:
        pass
    await call.answer()


@dp.callback_query(F.data == "st_edit_link")
async def st_edit_link_choose(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    sched = get_schedule_list()
    unique_pairs = sorted({(x["subject"], x["lesson_type"], x["teacher"]) for x in sched})
    kb = [
        [InlineKeyboardButton(text=f"{s[:24]} ({lt})", callback_data=f"st_lk_s:{i}")]
        for i, (s, lt, _) in enumerate(unique_pairs)
    ]
    await call.message.answer("Оберіть пару для зміни посилання:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await call.answer()


@dp.callback_query(F.data.startswith("st_lk_s:"))
async def st_edit_link_prompt(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    try:
        idx = int(call.data.split(":")[1])
    except Exception:
        return await call.answer("Помилка даних")
    sched = get_schedule_list()
    unique_pairs = sorted({(x["subject"], x["lesson_type"], x["teacher"]) for x in sched})
    if idx >= len(unique_pairs):
        return await call.answer("Помилка вибору.")
    item = unique_pairs[idx]
    await state.update_data(st_lk_item=item)
    await state.set_state(GroupStates.st_wait_link_url)
    await call.message.answer(
        f"🔗 Надішліть нове посилання для *{esc_md(item[0])} ({item[1]})*:",
        parse_mode="Markdown",
    )
    await call.answer()


@dp.message(GroupStates.st_wait_link_url)
async def st_edit_link_save(message: types.Message, state: FSMContext):
    url = (message.text or "").strip()
    if not url.startswith("http"):
        return await message.answer("❌ Посилання має починатися з `http://` або `https://`. Спробуйте ще раз або /cancel:")
    data = await state.get_data()
    item = data.get("st_lk_item")
    if not item:
        await state.clear()
        return await message.answer("❌ Помилка стану. Почніть спочатку.")
    subj, lt, _ = item
    await state.clear()

    conn = get_conn()
    conn.execute(
        "UPDATE schedule_items SET link = ? WHERE subject = ? AND lesson_type = ?",
        (url, subj, lt),
    )
    conn.commit()
    conn.close()
    await message.answer(f"✅ Посилання для *{esc_md(subj)} ({lt})* оновлено!", parse_mode="Markdown")


@dp.callback_query(F.data == "st_edit_teacher")
async def st_edit_teacher_choose(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    sched = get_schedule_list()
    unique_pairs = sorted({(x["subject"], x["lesson_type"], x["teacher"]) for x in sched})
    kb = [
        [InlineKeyboardButton(text=f"{s[:20]} ({lt[:3]}): {t[:16]}", callback_data=f"st_tc_s:{i}")]
        for i, (s, lt, t) in enumerate(unique_pairs)
    ]
    await call.message.answer("Оберіть предмет для зміни викладача:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await call.answer()


@dp.callback_query(F.data.startswith("st_tc_s:"))
async def st_edit_teacher_prompt(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    try:
        idx = int(call.data.split(":")[1])
    except Exception:
        return await call.answer("Помилка даних")
    sched = get_schedule_list()
    unique_pairs = sorted({(x["subject"], x["lesson_type"], x["teacher"]) for x in sched})
    if idx >= len(unique_pairs):
        return await call.answer("Помилка вибору.")
    item = unique_pairs[idx]
    await state.update_data(st_tc_item=item)
    await state.set_state(GroupStates.st_wait_teacher_name)
    await call.message.answer(
        f"👨‍🏫 Введіть ПІБ викладача для *{esc_md(item[0])} ({item[1]})*\n"
        f"(зараз: `{esc_md(item[2])}`):",
        parse_mode="Markdown",
    )
    await call.answer()


@dp.message(GroupStates.st_wait_teacher_name)
async def st_edit_teacher_save(message: types.Message, state: FSMContext):
    new_teacher = (message.text or "").strip()
    if len(new_teacher) < 3:
        return await message.answer("❌ Надто коротке ім'я. Введіть ПІБ викладача або /cancel:")
    data = await state.get_data()
    item = data.get("st_tc_item")
    if not item:
        await state.clear()
        return await message.answer("❌ Помилка стану. Почніть спочатку.")
    subj, lt, _ = item
    await state.clear()

    conn = get_conn()
    conn.execute(
        "UPDATE schedule_items SET teacher = ? WHERE subject = ? AND lesson_type = ?",
        (new_teacher, subj, lt),
    )
    conn.commit()
    conn.close()
    await message.answer(
        f"✅ Викладача для *{esc_md(subj)} ({lt})* змінено на *{esc_md(new_teacher)}*!",
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "st_ban")
async def st_ban_prompt(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(GroupStates.st_wait_ban_id)
    await call.message.answer("🔨 Введіть числовий Telegram ID користувача для бану:")
    await call.answer()


@dp.message(GroupStates.st_wait_ban_id)
async def st_ban_exec(message: types.Message, state: FSMContext):
    if not (message.text or "").isdigit():
        return await message.answer("❌ ID має складатися лише з цифр.")
    uid = int(message.text)
    if is_admin(uid):
        return await message.answer("❌ Неможливо заблокувати адміністратора.")
    await state.clear()
    conn = get_conn()
    conn.execute("INSERT OR IGNORE INTO banned (user_id) VALUES (?)", (uid,))
    conn.commit()
    conn.close()
    await message.answer(f"🔨 Користувача `{uid}` заблоковано.", parse_mode="Markdown")


@dp.callback_query(F.data == "st_unban")
async def st_unban_prompt(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(GroupStates.st_wait_unban_id)
    await call.message.answer("🔓 Введіть Telegram ID користувача для розблокування:")
    await call.answer()


@dp.message(GroupStates.st_wait_unban_id)
async def st_unban_exec(message: types.Message, state: FSMContext):
    if not (message.text or "").isdigit():
        return await message.answer("❌ ID має складатися лише з цифр.")
    uid = int(message.text)
    await state.clear()
    conn = get_conn()
    conn.execute("DELETE FROM banned WHERE user_id = ?", (uid,))
    conn.commit()
    conn.close()
    await message.answer(f"🔓 Користувача `{uid}` розблоковано.", parse_mode="Markdown")


# --- 9. ФОНОВІ ЗАДАЧІ ---
async def reminder_worker(bot: Bot):
    sent_keys = set()
    while not stop_event.is_set():
        try:
            now_dt = get_now_ua()
            today_str = now_dt.strftime("%Y-%m-%d")
            sent_keys = {k for k in sent_keys if k[0] == today_str}

            if now_dt.weekday() != 6:
                day_name = DAYS_UA[now_dt.weekday()]
                week_type = get_week_type(now_dt)

                for start_t, _, pair_num in LESSON_TIMES:
                    lesson_dt = datetime.combine(now_dt.date(), start_t, tzinfo=UA_TZ)
                    remind_dt = lesson_dt - timedelta(minutes=REMINDER_LEAD_MINUTES)
                    diff_sec = (now_dt - remind_dt).total_seconds()

                    if 0 <= diff_sec < 90:
                        r_key = (today_str, pair_num)
                        if r_key in sent_keys:
                            continue

                        lessons = [
                            x for x in get_day_lessons(day_name, week_type) if x["pair_num"] == pair_num
                        ]
                        if not lessons:
                            continue

                        sent_keys.add(r_key)
                        conn = get_conn()
                        users = [
                            r[0]
                            for r in conn.execute(
                                "SELECT user_id FROM users WHERE reminders_enabled = 1"
                            ).fetchall()
                        ]
                        conn.close()
                        if not users:
                            continue

                        for les in lessons:
                            text = (
                                f"⏰ *Через {REMINDER_LEAD_MINUTES} хв ({start_t.strftime('%H:%M')}) починається {pair_num} пара!*\n\n"
                                f"📚 *{esc_md(les['subject'])}* ({les['lesson_type']})\n"
                                f"👨‍🏫 {esc_md(les['teacher'])}"
                            )
                            kb_rows = []
                            if les["link"] and les["link"].startswith("http"):
                                kb_rows.append(
                                    [InlineKeyboardButton(text="🔗 Підключитися до пари", url=les["link"])]
                                )
                            kb_rows.append(
                                [InlineKeyboardButton(text="🔕 Вимкнути нагадування", callback_data="rem_off")]
                            )
                            kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)

                            for uid in users:
                                try:
                                    await bot.send_message(
                                        uid,
                                        text,
                                        reply_markup=kb,
                                        parse_mode="Markdown",
                                        disable_web_page_preview=True,
                                    )
                                except Exception:
                                    pass
        except Exception as exc:
            logging.error(f"Помилка reminder_worker: {exc}")

        await asyncio.sleep(30)


async def daily_backup_worker(bot: Bot):
    last_backup_date = ""
    while not stop_event.is_set():
        try:
            now_dt = get_now_ua()
            today_str = now_dt.strftime("%Y-%m-%d")
            if now_dt.hour == 3 and last_backup_date != today_str:
                last_backup_date = today_str
                tmp_path = f"/tmp/auto_group_{BOT_ID}_{now_dt.strftime('%Y%m%d')}.db"
                create_db_backup(tmp_path)
                for admin_id in SUPERADMINS:
                    try:
                        await bot.send_document(
                            admin_id,
                            FSInputFile(tmp_path),
                            caption=f"🛡 Щоденний автобекап БД `{esc_md(GROUP_NAME)}` (`{now_dt.strftime('%d.%m.%Y %H:%M')}`)",
                            parse_mode="Markdown",
                        )
                    except Exception as exc:
                        logging.error(f"Не вдалося надіслати автобекап {admin_id}: {exc}")
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
        except Exception as exc:
            logging.error(f"Помилка daily_backup_worker: {exc}")

        await asyncio.sleep(60)


# --- 10. ТОЧКА ВХОДУ ---
async def main():
    if not BOT_TOKEN:
        raise RuntimeError("Не задано змінну оточення BOT_TOKEN!")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
    )
    noise_filter = NetworkNoiseFilter()
    for logger_name in ("aiogram.dispatcher", "aiogram.event"):
        logging.getLogger(logger_name).addFilter(noise_filter)

    init_db()
    bot = Bot(token=BOT_TOKEN)
    await bot.delete_webhook(drop_pending_updates=True)

    asyncio.create_task(reminder_worker(bot))
    asyncio.create_task(daily_backup_worker(bot))

    logging.info(f"[{GROUP_NAME}] Бот успішно запущений.")
    try:
        await dp.start_polling(bot, polling_timeout=30)
    finally:
        stop_event.set()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        stop_event.set()

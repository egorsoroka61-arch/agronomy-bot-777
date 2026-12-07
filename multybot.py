import asyncio
import logging
import os
import sqlite3
import time as time_mod
from datetime import datetime, time, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from aiogram import BaseMiddleware, Bot, Dispatcher, F, types
from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError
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
BOTS_PER_PAGE = 8
START_MONOTONIC = time_mod.monotonic()

# --- 2. IN-MEMORY КЕШ ДЛЯ ПІКОВИХ НАВАНТАЖЕНЬ ---
BOT_CACHE: Dict[int, dict] = {}         # bot_id -> {"group_id": int, "group_name": str, "is_active": bool}
ADMIN_CACHE: Dict[int, set] = {}        # group_id -> {user_id, ...}
SCHEDULE_CACHE: Dict[int, list] = {}    # group_id -> [row_dict, ...]
ACTIVE_BOTS: Dict[int, Bot] = {}        # group_id -> Bot instance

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
    st_wait_teacher_name = State()
    st_wait_broadcast = State()
    st_wait_ban_id = State()
    st_wait_unban_id = State()
    # Студент
    stud_wait_report = State()


def esc_md(text: str) -> str:
    if not text:
        return ""
    for ch in ("\\", "_", "*", "`", "["):
        text = text.replace(ch, f"\\{ch}")
    return text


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
            reminders_enabled INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (group_id, user_id)
        )
        """
    )
    user_cols = {row[1] for row in cur.execute("PRAGMA table_info(users)").fetchall()}
    if "reminders_enabled" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN reminders_enabled INTEGER NOT NULL DEFAULT 1")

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
            "subject": row[5],
            "lesson_type": row[6],
            "teacher": row[7],
            "link": row[8],
        }
        SCHEDULE_CACHE.setdefault(row[1], []).append(item)

    conn.close()


def create_db_backup(out_path: str) -> str:
    src = get_conn()
    dst = sqlite3.connect(out_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return out_path


def is_superadmin(user_id: int) -> bool:
    return user_id in SUPERADMINS


def is_group_staff(user_id: int, group_id: int) -> bool:
    return user_id in SUPERADMINS or user_id in ADMIN_CACHE.get(group_id, set())


def get_now_ua() -> datetime:
    return datetime.now(UA_TZ)


def get_week_type(target_dt: Optional[datetime] = None) -> str:
    dt = target_dt or get_now_ua()
    week_num = dt.isocalendar()[1]
    return "Знаменник" if week_num % 2 != 0 else "Чисельник"


def get_day_lessons(group_id: int, day_name: str, week_type: str) -> List[dict]:
    items = SCHEDULE_CACHE.get(group_id, [])
    return [
        x
        for x in items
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
    total_groups = conn.execute("SELECT COUNT(*) FROM groups").fetchone()[0]
    active_groups = conn.execute("SELECT COUNT(*) FROM groups WHERE is_active = 1").fetchone()[0]
    total_students = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    rem_on_students = conn.execute("SELECT COUNT(*) FROM users WHERE reminders_enabled = 1").fetchone()[0]
    total_pairs = conn.execute("SELECT COUNT(*) FROM schedule_items").fetchone()[0]
    conn.close()

    return (
        "📊 *Статус сервера та системи*\n\n"
        f"⏱ *Аптайм:* `{uptime_str}`\n"
        f"🧠 *Пам'ять (RAM):* `{mem_line}`\n"
        f"🗄 *Розмір БД:* `{db_size_kb:.1f} КБ`\n"
        f"🤖 *Активні боти:* `{active_groups} / {total_groups}`\n"
        f"👥 *Студентів у базі:* `{total_students}` (нагадування: `{rem_on_students}`)\n"
        f"📚 *Записів розкладу:* `{total_pairs}`"
    )


# --- 4. MIDDLEWARE ---
class TenantContextMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        bot: Bot = data["bot"]
        ctx = BOT_CACHE.get(bot.id)
        if not ctx:
            return

        user = data.get("event_from_user")
        if user and not is_superadmin(user.id):
            if not ctx["is_active"]:
                if isinstance(event, types.Message):
                    await event.answer("⏸ Бот цієї групи тимчасово призупинений адміністратором.")
                elif isinstance(event, types.CallbackQuery):
                    await event.answer("⏸ Бот групи призупинений.", show_alert=True)
                return

            conn = get_conn()
            banned = conn.execute(
                "SELECT 1 FROM banned WHERE group_id = ? AND user_id = ?",
                (ctx["group_id"], user.id),
            ).fetchone()
            conn.close()
            if banned:
                return

        data["group_id"] = ctx["group_id"]
        data["group_name"] = ctx["group_name"]
        return await handler(event, data)


dp.message.middleware(TenantContextMiddleware())
dp.callback_query.middleware(TenantContextMiddleware())


# --- 5. КЛАВІАТУРИ ---
def get_main_kb(user_id: int, group_id: int) -> ReplyKeyboardMarkup:
    kb = [
        [KeyboardButton(text="🏫 Очний розклад"), KeyboardButton(text="🌐 Онлайн заняття")],
        [KeyboardButton(text="🔔 Дзвінки"), KeyboardButton(text="📝 Домашка")],
        [KeyboardButton(text="📋 Перекличка"), KeyboardButton(text="⚠️ Повідомити про помилку")],
    ]
    staff_row = []
    if is_group_staff(user_id, group_id):
        staff_row.append(KeyboardButton(text="⚙️ Адмінка групи"))
    if is_superadmin(user_id):
        staff_row.append(KeyboardButton(text="👑 Суперадмінка"))
    if staff_row:
        kb.append(staff_row)
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)


def get_starosta_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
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
    )


def get_superadmin_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ Підключити нового бота", callback_data="sa_add_bot")],
            [InlineKeyboardButton(text="🤖 Керування ботами (список)", callback_data="sa_bots_p:0")],
            [
                InlineKeyboardButton(text="👑 Призначити старосту", callback_data="sa_add_starosta"),
                InlineKeyboardButton(text="📋 Список старост", callback_data="sa_list_starostas"),
            ],
            [
                InlineKeyboardButton(text="📥 Шаблон Excel", callback_data="sa_dl_excel"),
                InlineKeyboardButton(text="📤 Завантажити Excel", callback_data="sa_ul_excel"),
            ],
            [
                InlineKeyboardButton(text="📊 Статус сервера", callback_data="sa_status"),
                InlineKeyboardButton(text="💾 Бекап БД зараз", callback_data="sa_backup_now"),
            ],
            [InlineKeyboardButton(text="📣 Глобальна розсилка (усім)", callback_data="sa_global_bc")],
        ]
    )


def build_bots_page_kb(page: int) -> tuple[str, InlineKeyboardMarkup]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT group_id, group_name, bot_username, is_active FROM groups ORDER BY group_id"
    ).fetchall()
    conn.close()

    total = len(rows)
    total_pages = max(1, (total + BOTS_PER_PAGE - 1) // BOTS_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    chunk = rows[page * BOTS_PER_PAGE : (page + 1) * BOTS_PER_PAGE]

    kb = []
    for gid, gname, uname, active in chunk:
        status = "🟢" if active else "🔴"
        tag = f" (@{uname})" if uname else ""
        kb.append(
            [
                InlineKeyboardButton(
                    text=f"{status} {gname}{tag}",
                    callback_data=f"sa_tog_bot:{gid}:{page}",
                ),
                InlineKeyboardButton(text="🗑", callback_data=f"sa_del_bot:{gid}:{page}"),
            ]
        )

    if total_pages > 1:
        prev_p = (page - 1) % total_pages
        next_p = (page + 1) % total_pages
        kb.append(
            [
                InlineKeyboardButton(text="⬅️", callback_data=f"sa_bots_p:{prev_p}"),
                InlineKeyboardButton(text=f"Стор. {page + 1}/{total_pages}", callback_data="noop"),
                InlineKeyboardButton(text="➡️", callback_data=f"sa_bots_p:{next_p}"),
            ]
        )

    text = f"🤖 *Керування підключеними ботами* (всього: {total})\nНатисніть на групу, щоб увімкнути або призупинити:"
    return text, InlineKeyboardMarkup(inline_keyboard=kb)


def build_schedule_view(
    group_id: int, group_name: str, mode: str, scope: str
) -> tuple[str, InlineKeyboardMarkup]:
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
        lines = [f"{icon} *{title_mode} ({esc_md(group_name)})*\nТиждень: *{week}*\n"]
        has_any = False

        for d_name in DAYS_UA[:6]:
            lessons = get_day_lessons(group_id, d_name, week)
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

        kb = InlineKeyboardMarkup(inline_keyboard=[nav_row("week")])
        return "\n".join(lines).strip(), kb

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
    lessons = get_day_lessons(group_id, day_name, week)

    if not lessons:
        text = (
            f"📅 *{label_day}: {day_name}* ({target_dt.strftime('%d.%m')}, {week})\n"
            "Пар немає! 🎉"
        )
        return text, InlineKeyboardMarkup(inline_keyboard=[nav_row(scope)])

    if mode == "off":
        lines = [
            f"🏫 *Очний розклад ({esc_md(group_name)})*\n"
            f"📅 {label_day}: *{day_name}* ({target_dt.strftime('%d.%m')}) | *{week}*\n"
        ]
        for les in lessons:
            lines.append(
                f"{les['pair_num']}️⃣ *{esc_md(les['subject'])}* ({les['lesson_type']})\n"
                f"👨‍🏫 {esc_md(les['teacher'])}\n"
            )
        return "\n".join(lines).strip(), InlineKeyboardMarkup(inline_keyboard=[nav_row(scope)])

    lines = [
        f"🌐 *Онлайн заняття ({esc_md(group_name)})*\n"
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


# --- 6. БАЗОВІ КОМАНДИ ТА РОЗКЛАД ---
@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext, group_id: int, group_name: str):
    await state.clear()
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO users (group_id, user_id, name, reminders_enabled) VALUES (?, ?, ?, 1)",
        (group_id, message.from_user.id, message.from_user.full_name),
    )
    conn.commit()
    conn.close()

    await message.answer(
        f"Вітаю, *{esc_md(message.from_user.first_name)}*! 👋\n"
        f"Ви підключені до бота групи *{esc_md(group_name)}*.\n"
        f"Команда /reminders дозволяє вмикати або вимикати нагадування за 10 хв до пари.",
        reply_markup=get_main_kb(message.from_user.id, group_id),
        parse_mode="Markdown",
    )


@dp.message(Command("cancel"))
async def cmd_cancel(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("❌ Дію скасовано.")


@dp.message(Command("reminders"))
async def cmd_reminders(message: types.Message, group_id: int):
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO users (group_id, user_id, name, reminders_enabled) VALUES (?, ?, ?, 1)",
        (group_id, message.from_user.id, message.from_user.full_name),
    )
    row = conn.execute(
        "SELECT reminders_enabled FROM users WHERE group_id = ? AND user_id = ?",
        (group_id, message.from_user.id),
    ).fetchone()
    current = row[0] if row else 1
    new_val = 0 if current else 1
    conn.execute(
        "UPDATE users SET reminders_enabled = ? WHERE group_id = ? AND user_id = ?",
        (new_val, group_id, message.from_user.id),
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
async def cb_rem_off(call: types.CallbackQuery, group_id: int):
    conn = get_conn()
    conn.execute(
        "UPDATE users SET reminders_enabled = 0 WHERE group_id = ? AND user_id = ?",
        (group_id, call.from_user.id),
    )
    conn.commit()
    conn.close()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🔔 Увімкнути знову", callback_data="rem_on")]]
    )
    await call.message.edit_reply_markup(reply_markup=kb)
    await call.answer("🔕 Нагадування вимкнено")


@dp.callback_query(F.data == "rem_on")
async def cb_rem_on(call: types.CallbackQuery, group_id: int):
    conn = get_conn()
    conn.execute(
        "UPDATE users SET reminders_enabled = 1 WHERE group_id = ? AND user_id = ?",
        (group_id, call.from_user.id),
    )
    conn.commit()
    conn.close()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🔕 Вимкнути нагадування", callback_data="rem_off")]]
    )
    await call.message.edit_reply_markup(reply_markup=kb)
    await call.answer("🔔 Нагадування увімкнено")


@dp.message(F.text == "🏫 Очний розклад")
async def show_offline(message: types.Message, group_id: int, group_name: str):
    text, kb = build_schedule_view(group_id, group_name, mode="off", scope="today")
    await message.answer(text, reply_markup=kb, parse_mode="Markdown")


@dp.message(F.text == "🌐 Онлайн заняття")
async def show_online(message: types.Message, group_id: int, group_name: str):
    text, kb = build_schedule_view(group_id, group_name, mode="on", scope="today")
    await message.answer(text, reply_markup=kb, parse_mode="Markdown", disable_web_page_preview=True)


@dp.callback_query(F.data.startswith("sch:"))
async def cb_switch_schedule(call: types.CallbackQuery, group_id: int, group_name: str):
    _, mode, scope = call.data.split(":", 2)
    text, kb = build_schedule_view(group_id, group_name, mode=mode, scope=scope)
    try:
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


# --- 7. ДОМАШНЄ ЗАВДАННЯ ---
@dp.message(F.text == "📝 Домашка")
async def show_hw(message: types.Message, group_id: int):
    conn = get_conn()
    rows = conn.execute(
        "SELECT subject, task FROM homework WHERE group_id = ?", (group_id,)
    ).fetchall()
    done_rows = conn.execute(
        "SELECT subject FROM user_hw_status WHERE group_id = ? AND user_id = ?",
        (group_id, message.from_user.id),
    ).fetchall()
    conn.close()

    if not rows:
        return await message.answer("🎉 Актуальних домашніх завдань для вашої групи поки немає!")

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
async def toggle_hw(call: types.CallbackQuery, group_id: int):
    idx = int(call.data.split(":")[1])
    conn = get_conn()
    rows = conn.execute(
        "SELECT subject, task FROM homework WHERE group_id = ?", (group_id,)
    ).fetchall()
    if idx >= len(rows):
        conn.close()
        return await call.answer("Список оновився, відкрийте знову.")

    subj = rows[idx][0]
    exists = conn.execute(
        "SELECT 1 FROM user_hw_status WHERE group_id = ? AND user_id = ? AND subject = ?",
        (group_id, call.from_user.id, subj),
    ).fetchone()
    if exists:
        conn.execute(
            "DELETE FROM user_hw_status WHERE group_id = ? AND user_id = ? AND subject = ?",
            (group_id, call.from_user.id, subj),
        )
    else:
        conn.execute(
            "INSERT INTO user_hw_status (group_id, user_id, subject) VALUES (?, ?, ?)",
            (group_id, call.from_user.id, subj),
        )
    conn.commit()
    done_set = {
        r[0]
        for r in conn.execute(
            "SELECT subject FROM user_hw_status WHERE group_id = ? AND user_id = ?",
            (group_id, call.from_user.id),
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
    await call.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="Markdown",
    )
    await call.answer("Оновлено!")


# --- 8. ПЕРЕКЛИЧКА ТА ЗВ'ЯЗОК ЗІ СТАРОСТОЮ ---
@dp.message(F.text == "📋 Перекличка")
async def roll_call_msg(message: types.Message, group_id: int):
    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO roll_call (group_id, user_id, name) VALUES (?, ?, ?)",
        (group_id, message.from_user.id, message.from_user.full_name),
    )
    count = conn.execute(
        "SELECT COUNT(*) FROM roll_call WHERE group_id = ?", (group_id,)
    ).fetchone()[0]
    conn.commit()
    conn.close()
    await message.answer(f"🙋‍♂️ Ви відмітились на парі!\nЗагалом відмітилось у групі: *{count}*", parse_mode="Markdown")


@dp.message(F.text == "⚠️ Повідомити про помилку")
async def report_start(message: types.Message, state: FSMContext):
    await state.set_state(MultiStates.stud_wait_report)
    await message.answer("✍️ Опишіть проблему з посиланням або розкладом (або /cancel для скасування):")


@dp.message(MultiStates.stud_wait_report)
async def report_send(message: types.Message, state: FSMContext, bot: Bot, group_id: int, group_name: str):
    await state.clear()
    recipients = set(ADMIN_CACHE.get(group_id, set())) | SUPERADMINS
    text = (
        f"⚠️ *Звернення від студента ({esc_md(group_name)})*\n"
        f"Від: {esc_md(message.from_user.full_name)} (`{message.from_user.id}`)\n\n"
        f"{esc_md(message.text or '')}"
    )
    for uid in recipients:
        try:
            await bot.send_message(uid, text, parse_mode="Markdown")
        except Exception:
            pass
    await message.answer("✅ Повідомлення надіслано старості групи!")


# --- 9. АДМІНКА СТАРОСТИ ГРУПИ ---
@dp.message(F.text == "⚙️ Адмінка групи")
async def open_starosta_panel(message: types.Message, group_id: int, group_name: str):
    if not is_group_staff(message.from_user.id, group_id):
        return
    await message.answer(
        f"⚙️ *Панель керування групою {esc_md(group_name)}*",
        reply_markup=get_starosta_kb(),
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "st_roll_list")
async def st_roll_list(call: types.CallbackQuery, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return
    conn = get_conn()
    rows = conn.execute("SELECT name FROM roll_call WHERE group_id = ?", (group_id,)).fetchall()
    conn.close()
    names = "\n".join([f"{i + 1}. {esc_md(r[0])}" for i, r in enumerate(rows)]) or "Список порожній"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🗑 Очистити список", callback_data="st_roll_clear")]]
    )
    await call.message.answer(f"📋 *Відмітились сьогодні ({len(rows)}):*\n\n{names}", reply_markup=kb, parse_mode="Markdown")
    await call.answer()


@dp.callback_query(F.data == "st_roll_clear")
async def st_roll_clear(call: types.CallbackQuery, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return
    conn = get_conn()
    conn.execute("DELETE FROM roll_call WHERE group_id = ?", (group_id,))
    conn.commit()
    conn.close()
    await call.message.edit_text("🗑 Список переклички очищено.")
    await call.answer()


@dp.callback_query(F.data == "st_broadcast")
async def st_broadcast_start(call: types.CallbackQuery, state: FSMContext, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return
    await state.set_state(MultiStates.st_wait_broadcast)
    await call.message.answer("📢 Введіть текст оголошення для студентів вашої групи (або /cancel):")
    await call.answer()


@dp.message(MultiStates.st_wait_broadcast)
async def st_broadcast_send(message: types.Message, state: FSMContext, bot: Bot, group_id: int):
    if not is_group_staff(message.from_user.id, group_id):
        return
    await state.clear()
    conn = get_conn()
    users = [r[0] for r in conn.execute("SELECT user_id FROM users WHERE group_id = ?", (group_id,)).fetchall()]
    conn.close()
    sent = 0
    for uid in users:
        try:
            await bot.send_message(uid, f"📢 *Оголошення від старости:*\n\n{message.text}", parse_mode="Markdown")
            sent += 1
        except Exception:
            pass
    await message.answer(f"✅ Оголошення надіслано {sent} студентам групи.")


@dp.callback_query(F.data == "st_edit_hw")
async def st_edit_hw_choose(call: types.CallbackQuery, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return
    subjects = sorted({x["subject"] for x in SCHEDULE_CACHE.get(group_id, [])})
    if not subjects:
        await call.message.answer("Спочатку потрібно завантажити розклад групи.")
        return await call.answer()
    kb = [[InlineKeyboardButton(text=s, callback_data=f"st_hw_s:{i}")] for i, s in enumerate(subjects)]
    await call.message.answer("Оберіть предмет для зміни ДЗ:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await call.answer()


@dp.callback_query(F.data.startswith("st_hw_s:"))
async def st_edit_hw_prompt(call: types.CallbackQuery, state: FSMContext, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return
    idx = int(call.data.split(":")[1])
    subjects = sorted({x["subject"] for x in SCHEDULE_CACHE.get(group_id, [])})
    if idx >= len(subjects):
        return await call.answer("Помилка вибору.")
    subj = subjects[idx]
    await state.update_data(st_hw_subj=subj)
    await state.set_state(MultiStates.st_wait_hw_text)
    await call.message.answer(f"✍️ Введіть нове ДЗ для предмета *{esc_md(subj)}*:", parse_mode="Markdown")
    await call.answer()


@dp.message(MultiStates.st_wait_hw_text)
async def st_edit_hw_save(message: types.Message, state: FSMContext, group_id: int):
    data = await state.get_data()
    subj = data["st_hw_subj"]
    await state.clear()
    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO homework (group_id, subject, task) VALUES (?, ?, ?)",
        (group_id, subj, message.text),
    )
    conn.execute("DELETE FROM user_hw_status WHERE group_id = ? AND subject = ?", (group_id, subj))
    conn.commit()
    conn.close()
    await message.answer(f"✅ ДЗ з предмета *{esc_md(subj)}* оновлено!", parse_mode="Markdown")


@dp.callback_query(F.data == "st_clear_hw")
async def st_clear_hw_menu(call: types.CallbackQuery, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return
    conn = get_conn()
    rows = conn.execute("SELECT subject FROM homework WHERE group_id = ?", (group_id,)).fetchall()
    conn.close()
    if not rows:
        await call.message.answer("Список ДЗ порожній.")
        return await call.answer()
    kb = [[InlineKeyboardButton(text=f"🗑 {r[0]}", callback_data=f"st_hw_del:{i}")] for i, r in enumerate(rows)]
    await call.message.answer("Натисніть на предмет, щоб видалити ДЗ:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await call.answer()


@dp.callback_query(F.data.startswith("st_hw_del:"))
async def st_clear_hw_exec(call: types.CallbackQuery, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return
    idx = int(call.data.split(":")[1])
    conn = get_conn()
    rows = conn.execute("SELECT subject FROM homework WHERE group_id = ?", (group_id,)).fetchall()
    if idx < len(rows):
        subj = rows[idx][0]
        conn.execute("DELETE FROM homework WHERE group_id = ? AND subject = ?", (group_id, subj))
        conn.execute("DELETE FROM user_hw_status WHERE group_id = ? AND subject = ?", (group_id, subj))
        conn.commit()
    conn.close()
    await call.message.edit_text("✅ Завдання видалено.")
    await call.answer()


@dp.callback_query(F.data == "st_edit_link")
async def st_edit_link_choose(call: types.CallbackQuery, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return
    unique_pairs = sorted(
        {(x["subject"], x["lesson_type"], x["teacher"]) for x in SCHEDULE_CACHE.get(group_id, [])}
    )
    if not unique_pairs:
        await call.message.answer("Розклад порожній.")
        return await call.answer()
    kb = [
        [InlineKeyboardButton(text=f"{s[:24]} ({lt})", callback_data=f"st_lk_s:{i}")]
        for i, (s, lt, _) in enumerate(unique_pairs)
    ]
    await call.message.answer(
        "Оберіть пару для зміни посилання:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb)
    )
    await call.answer()


@dp.callback_query(F.data.startswith("st_lk_s:"))
async def st_edit_link_prompt(call: types.CallbackQuery, state: FSMContext, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return
    idx = int(call.data.split(":")[1])
    unique_pairs = sorted(
        {(x["subject"], x["lesson_type"], x["teacher"]) for x in SCHEDULE_CACHE.get(group_id, [])}
    )
    if idx >= len(unique_pairs):
        return await call.answer("Помилка вибору.")
    item = unique_pairs[idx]
    await state.update_data(st_lk_item=item)
    await state.set_state(MultiStates.st_wait_link_url)
    await call.message.answer(
        f"🔗 Надішліть нове посилання (Zoom / Meet) для *{esc_md(item[0])} ({item[1]})*:",
        parse_mode="Markdown",
    )
    await call.answer()


@dp.message(MultiStates.st_wait_link_url)
async def st_edit_link_save(message: types.Message, state: FSMContext, group_id: int):
    url = (message.text or "").strip()
    if not url.startswith("http"):
        return await message.answer("❌ Посилання має починатися з `http://` або `https://`. Спробуйте ще раз або /cancel:")
    data = await state.get_data()
    subj, lt, teacher = data["st_lk_item"]
    await state.clear()

    conn = get_conn()
    conn.execute(
        "UPDATE schedule_items SET link = ? WHERE group_id = ? AND subject = ? AND lesson_type = ?",
        (url, group_id, subj, lt),
    )
    conn.execute(
        """
        INSERT OR REPLACE INTO saved_links (subject_key, lesson_type, teacher_key, link)
        VALUES (?, ?, ?, ?)
        """,
        (subj.lower(), lt, teacher.lower(), url),
    )
    conn.commit()
    conn.close()
    reload_all_caches()
    await message.answer(
        f"✅ Посилання для *{esc_md(subj)} ({lt})* оновлено та збережено!",
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "st_edit_teacher")
async def st_edit_teacher_choose(call: types.CallbackQuery, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return
    unique_pairs = sorted(
        {(x["subject"], x["lesson_type"], x["teacher"]) for x in SCHEDULE_CACHE.get(group_id, [])}
    )
    if not unique_pairs:
        await call.message.answer("Розклад порожній.")
        return await call.answer()
    kb = [
        [InlineKeyboardButton(text=f"{s[:20]} ({lt[:3]}): {t[:16]}", callback_data=f"st_tc_s:{i}")]
        for i, (s, lt, t) in enumerate(unique_pairs)
    ]
    await call.message.answer(
        "Оберіть предмет для зміни викладача:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb)
    )
    await call.answer()


@dp.callback_query(F.data.startswith("st_tc_s:"))
async def st_edit_teacher_prompt(call: types.CallbackQuery, state: FSMContext, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return
    idx = int(call.data.split(":")[1])
    unique_pairs = sorted(
        {(x["subject"], x["lesson_type"], x["teacher"]) for x in SCHEDULE_CACHE.get(group_id, [])}
    )
    if idx >= len(unique_pairs):
        return await call.answer("Помилка вибору.")
    item = unique_pairs[idx]
    await state.update_data(st_tc_item=item)
    await state.set_state(MultiStates.st_wait_teacher_name)
    await call.message.answer(
        f"👨‍🏫 Введіть ПІБ викладача для *{esc_md(item[0])} ({item[1]})*\n"
        f"(зараз: `{esc_md(item[2])}`):",
        parse_mode="Markdown",
    )
    await call.answer()


@dp.message(MultiStates.st_wait_teacher_name)
async def st_edit_teacher_save(message: types.Message, state: FSMContext, group_id: int):
    new_teacher = (message.text or "").strip()
    if len(new_teacher) < 3:
        return await message.answer("❌ Надто коротке ім'я. Введіть ПІБ викладача або /cancel:")
    data = await state.get_data()
    subj, lt, _ = data["st_tc_item"]
    await state.clear()

    conn = get_conn()
    conn.execute(
        "UPDATE schedule_items SET teacher = ? WHERE group_id = ? AND subject = ? AND lesson_type = ?",
        (new_teacher, group_id, subj, lt),
    )
    conn.commit()
    conn.close()
    reload_all_caches()
    await message.answer(
        f"✅ Викладача для *{esc_md(subj)} ({lt})* змінено на *{esc_md(new_teacher)}*!",
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "st_ban")
async def st_ban_prompt(call: types.CallbackQuery, state: FSMContext, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return
    await state.set_state(MultiStates.st_wait_ban_id)
    await call.message.answer("🔨 Введіть числовий Telegram ID користувача для бану:")
    await call.answer()


@dp.message(MultiStates.st_wait_ban_id)
async def st_ban_exec(message: types.Message, state: FSMContext, group_id: int):
    if not (message.text or "").isdigit():
        return await message.answer("❌ ID має складатися лише з цифр.")
    uid = int(message.text)
    if is_group_staff(uid, group_id):
        return await message.answer("❌ Неможливо заблокувати адміністратора.")
    await state.clear()
    conn = get_conn()
    conn.execute("INSERT OR IGNORE INTO banned (group_id, user_id) VALUES (?, ?)", (group_id, uid))
    conn.commit()
    conn.close()
    await message.answer(f"🔨 Користувача `{uid}` заблоковано в цій групі.", parse_mode="Markdown")


@dp.callback_query(F.data == "st_unban")
async def st_unban_prompt(call: types.CallbackQuery, state: FSMContext, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return
    await state.set_state(MultiStates.st_wait_unban_id)
    await call.message.answer("🔓 Введіть Telegram ID користувача для розблокування:")
    await call.answer()


@dp.message(MultiStates.st_wait_unban_id)
async def st_unban_exec(message: types.Message, state: FSMContext, group_id: int):
    if not (message.text or "").isdigit():
        return await message.answer("❌ ID має складатися лише з цифр.")
    uid = int(message.text)
    await state.clear()
    conn = get_conn()
    conn.execute("DELETE FROM banned WHERE group_id = ? AND user_id = ?", (group_id, uid))
    conn.commit()
    conn.close()
    await message.answer(f"🔓 Користувача `{uid}` розблоковано.", parse_mode="Markdown")


# --- 10. СУПЕРАДМІНКА ---
@dp.message(F.text == "👑 Суперадмінка")
async def open_superadmin(message: types.Message):
    if not is_superadmin(message.from_user.id):
        return
    await message.answer("👑 *Панель суперадміністратора мережі ботів*", reply_markup=get_superadmin_kb(), parse_mode="Markdown")


@dp.callback_query(F.data == "noop")
async def cb_noop(call: types.CallbackQuery):
    await call.answer()


@dp.callback_query(F.data == "sa_status")
async def sa_status(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return
    await call.message.answer(get_server_status_text(), parse_mode="Markdown")
    await call.answer()


@dp.callback_query(F.data == "sa_backup_now")
async def sa_backup_now(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return
    ts = get_now_ua().strftime("%Y%m%d_%H%M")
    tmp_path = f"/tmp/multibot_backup_{ts}.db"
    try:
        create_db_backup(tmp_path)
        await call.message.answer_document(
            FSInputFile(tmp_path),
            caption=f"💾 Резервна копія бази даних станом на `{get_now_ua().strftime('%d.%m.%Y %H:%M')}`",
            parse_mode="Markdown",
        )
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
    await call.answer("Бекап створено!")


@dp.callback_query(F.data == "sa_add_bot")
async def sa_add_bot_step1(call: types.CallbackQuery, state: FSMContext):
    if not is_superadmin(call.from_user.id):
        return
    await state.set_state(MultiStates.sa_add_bot_group)
    await call.message.answer(
        "1️⃣ Введіть назву групи (для 2 курсу: `1 група`..`6 група`; для інших курсів — шифр з таблиці деканату, наприклад `Агро-26003б` або `1 курс 3 група`):",
        parse_mode="Markdown",
    )
    await call.answer()


@dp.message(MultiStates.sa_add_bot_group)
async def sa_add_bot_step2(message: types.Message, state: FSMContext):
    if not is_superadmin(message.from_user.id):
        return
    gname = (message.text or "").strip()
    await state.update_data(new_group_name=gname)
    await state.set_state(MultiStates.sa_add_bot_token)
    await message.answer(
        f"2️⃣ Тепер надішліть API-токен нового бота від @BotFather для *{esc_md(gname)}*:",
        parse_mode="Markdown",
    )


@dp.message(MultiStates.sa_add_bot_token)
async def sa_add_bot_finish(message: types.Message, state: FSMContext):
    if not is_superadmin(message.from_user.id):
        return
    token = (message.text or "").strip()
    data = await state.get_data()
    gname = data["new_group_name"]
    await state.clear()

    test_bot = Bot(token=token)
    try:
        me = await test_bot.get_me()
    except Exception as exc:
        await test_bot.session.close()
        return await message.answer(f"❌ Недійсний токен або помилка Telegram API:\n`{exc}`", parse_mode="Markdown")
    await test_bot.session.close()

    conn = get_conn()
    try:
        conn.execute(
            """
            INSERT INTO groups (group_name, bot_token, bot_id, bot_username, is_active)
            VALUES (?, ?, ?, ?, 1)
            """,
            (gname, token, me.id, me.username or ""),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return await message.answer("❌ Ця група або цей бот вже зареєстровані в базі.")
    conn.close()

    reload_all_caches()
    await message.answer(
        f"✅ Бот @{esc_md(me.username or str(me.id))} успішно підключений до *{esc_md(gname)}*!\n"
        f"⚡ Запускаю опитування без перезавантаження сервера...",
        parse_mode="Markdown",
    )


@dp.callback_query(F.data.startswith("sa_bots_p:"))
async def sa_list_bots(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return
    page = int(call.data.split(":")[1])
    text, kb = build_bots_page_kb(page)
    await call.message.answer(text, reply_markup=kb, parse_mode="Markdown")
    await call.answer()


@dp.callback_query(F.data.startswith("sa_tog_bot:"))
async def sa_toggle_bot(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return
    parts = call.data.split(":")
    gid = int(parts[1])
    page = int(parts[2]) if len(parts) > 2 else 0
    conn = get_conn()
    conn.execute("UPDATE groups SET is_active = 1 - is_active WHERE group_id = ?", (gid,))
    conn.commit()
    conn.close()
    reload_all_caches()
    text, kb = build_bots_page_kb(page)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="Markdown")
    await call.answer("Статус змінено!")


@dp.callback_query(F.data.startswith("sa_del_bot:"))
async def sa_delete_bot(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return
    parts = call.data.split(":")
    gid = int(parts[1])
    page = int(parts[2]) if len(parts) > 2 else 0
    conn = get_conn()
    conn.execute("DELETE FROM groups WHERE group_id = ?", (gid,))
    conn.execute("DELETE FROM group_admins WHERE group_id = ?", (gid,))
    conn.execute("DELETE FROM schedule_items WHERE group_id = ?", (gid,))
    conn.commit()
    conn.close()
    reload_all_caches()
    text, kb = build_bots_page_kb(page)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="Markdown")
    await call.answer("Бота видалено!")


@dp.callback_query(F.data == "sa_add_starosta")
async def sa_add_starosta_choose_group(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return
    conn = get_conn()
    groups = conn.execute("SELECT group_id, group_name FROM groups ORDER BY group_id").fetchall()
    conn.close()
    if not groups:
        await call.message.answer("Немає створених груп.")
        return await call.answer()
    kb = [[InlineKeyboardButton(text=gname, callback_data=f"sa_st_g:{gid}")] for gid, gname in groups]
    await call.message.answer("Оберіть групу для призначення старости:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await call.answer()


@dp.callback_query(F.data.startswith("sa_st_g:"))
async def sa_add_starosta_prompt_user(call: types.CallbackQuery, state: FSMContext):
    if not is_superadmin(call.from_user.id):
        return
    gid = int(call.data.split(":")[1])
    await state.update_data(target_gid=gid)
    await state.set_state(MultiStates.sa_assign_starosta_user)
    await call.message.answer(
        "👤 *Перешліть будь-яке повідомлення* від майбутнього старости сюди в чат\n"
        "АБО надішліть його числовий Telegram ID:",
        parse_mode="Markdown",
    )
    await call.answer()


@dp.message(MultiStates.sa_assign_starosta_user)
async def sa_add_starosta_save(message: types.Message, state: FSMContext):
    if not is_superadmin(message.from_user.id):
        return
    target_uid = None
    target_name = ""

    if isinstance(message.forward_origin, MessageOriginUser):
        target_uid = message.forward_origin.sender_user.id
        target_name = message.forward_origin.sender_user.full_name
    elif message.text and message.text.strip().isdigit():
        target_uid = int(message.text.strip())
        target_name = f"ID {target_uid}"
    else:
        return await message.answer("❌ Не вдалося визначити ID (можливо, у користувача прихована пересилка). Надішліть його числовий ID.")

    data = await state.get_data()
    gid = data["target_gid"]
    await state.clear()

    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO group_admins (group_id, user_id, full_name) VALUES (?, ?, ?)",
        (gid, target_uid, target_name),
    )
    conn.commit()
    conn.close()
    reload_all_caches()
    await message.answer(
        f"✅ Користувача *{esc_md(target_name)}* (`{target_uid}`) призначено старостою групи!",
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "sa_list_starostas")
async def sa_list_starostas(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return
    conn = get_conn()
    rows = conn.execute(
        """
        SELECT ga.group_id, g.group_name, ga.user_id, ga.full_name
        FROM group_admins ga
        JOIN groups g ON g.group_id = ga.group_id
        ORDER BY g.group_id
        """
    ).fetchall()
    conn.close()
    if not rows:
        await call.message.answer("Старости ще не призначені.")
        return await call.answer()

    kb = [
        [InlineKeyboardButton(text=f"❌ {gname}: {fname} ({uid})", callback_data=f"sa_del_st:{gid}:{uid}")]
        for gid, gname, uid, fname in rows
    ]
    await call.message.answer(
        "👑 *Призначені старости* (натисніть, щоб зняти права):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="Markdown",
    )
    await call.answer()


@dp.callback_query(F.data.startswith("sa_del_st:"))
async def sa_del_starosta(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return
    _, gid, uid = call.data.split(":")
    conn = get_conn()
    conn.execute("DELETE FROM group_admins WHERE group_id = ? AND user_id = ?", (int(gid), int(uid)))
    conn.commit()
    conn.close()
    reload_all_caches()
    await call.message.edit_text("✅ Права старости знято.")
    await call.answer()


@dp.callback_query(F.data == "sa_dl_excel")
async def sa_download_excel(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return
    tmp_path = "/tmp/schedule_template.xlsx"
    export_schedule_template(DB_PATH, tmp_path)
    await call.message.answer_document(
        FSInputFile(tmp_path),
        caption="📥 Поточний розклад усіх груп у форматі Excel. Відредагуйте та завантажте назад.",
    )
    await call.answer()


@dp.callback_query(F.data == "sa_ul_excel")
async def sa_upload_excel_prompt(call: types.CallbackQuery, state: FSMContext):
    if not is_superadmin(call.from_user.id):
        return
    await state.set_state(MultiStates.sa_wait_excel)
    await call.message.answer("📤 Надішліть заповнений `.xlsx` файл (шаблон або файл деканату):", parse_mode="Markdown")
    await call.answer()


@dp.message(MultiStates.sa_wait_excel, F.document)
async def sa_upload_excel_process(message: types.Message, state: FSMContext, bot: Bot):
    if not is_superadmin(message.from_user.id):
        return
    if not (message.document.file_name or "").lower().endswith(".xlsx"):
        return await message.answer("❌ Файл повинен мати розширення `.xlsx`.", parse_mode="Markdown")

    await state.clear()
    tmp_in = "/tmp/schedule_import.xlsx"
    file_info = await bot.get_file(message.document.file_id)
    await bot.download_file(file_info.file_path, tmp_in)

    ok, report = import_schedule_excel(DB_PATH, tmp_in)
    if ok:
        reload_all_caches()
        await message.answer(f"✅ {report}")
    else:
        await message.answer(f"❌ {report}")


@dp.callback_query(F.data == "sa_global_bc")
async def sa_global_bc_prompt(call: types.CallbackQuery, state: FSMContext):
    if not is_superadmin(call.from_user.id):
        return
    await state.set_state(MultiStates.sa_global_broadcast)
    await call.message.answer("📣 Введіть повідомлення для розсилки по *ВСІХ* підключених групах:", parse_mode="Markdown")
    await call.answer()


@dp.message(MultiStates.sa_global_broadcast)
async def sa_global_bc_exec(message: types.Message, state: FSMContext):
    if not is_superadmin(message.from_user.id):
        return
    await state.clear()
    conn = get_conn()
    bots = conn.execute("SELECT group_id, bot_token FROM groups WHERE is_active = 1").fetchall()
    conn.close()

    total_sent = 0
    for gid, token in bots:
        conn = get_conn()
        users = [r[0] for r in conn.execute("SELECT user_id FROM users WHERE group_id = ?", (gid,)).fetchall()]
        conn.close()
        if not users:
            continue
        b = Bot(token=token)
        for uid in users:
            try:
                await b.send_message(uid, f"📣 *Важливе повідомлення:*\n\n{message.text}", parse_mode="Markdown")
                total_sent += 1
            except Exception:
                pass
        await b.session.close()

    await message.answer(f"✅ Глобальну розсилку завершено. Доставлено повідомлень: {total_sent}")


# --- 11. ФОНОВІ ЗАДАЧІ (НАГАДУВАННЯ ТА АВТОБЕКАП) ---
async def reminder_worker():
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
                        for ctx in list(BOT_CACHE.values()):
                            if not ctx["is_active"]:
                                continue
                            gid = ctx["group_id"]
                            r_key = (today_str, gid, pair_num)
                            if r_key in sent_keys:
                                continue

                            lessons = [
                                x
                                for x in get_day_lessons(gid, day_name, week_type)
                                if x["pair_num"] == pair_num
                            ]
                            if not lessons:
                                continue

                            bot_inst = ACTIVE_BOTS.get(gid)
                            if not bot_inst:
                                continue

                            sent_keys.add(r_key)
                            conn = get_conn()
                            users = [
                                r[0]
                                for r in conn.execute(
                                    "SELECT user_id FROM users WHERE group_id = ? AND reminders_enabled = 1",
                                    (gid,),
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
                                        await bot_inst.send_message(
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


async def daily_backup_worker():
    last_backup_date = ""
    while not stop_event.is_set():
        try:
            now_dt = get_now_ua()
            today_str = now_dt.strftime("%Y-%m-%d")
            if now_dt.hour == 3 and last_backup_date != today_str and ACTIVE_BOTS:
                last_backup_date = today_str
                tmp_path = f"/tmp/auto_backup_{now_dt.strftime('%Y%m%d')}.db"
                create_db_backup(tmp_path)
                sender_bot = next(iter(ACTIVE_BOTS.values()))
                for admin_id in SUPERADMINS:
                    try:
                        await sender_bot.send_document(
                            admin_id,
                            FSInputFile(tmp_path),
                            caption=f"🛡 Щоденний автобекап бази даних (`{now_dt.strftime('%d.%m.%Y %H:%M')}`)",
                            parse_mode="Markdown",
                        )
                    except Exception as exc:
                        logging.error(f"Не вдалося надіслати автобекап {admin_id}: {exc}")
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
        except Exception as exc:
            logging.error(f"Помилка daily_backup_worker: {exc}")

        await asyncio.sleep(60)


# --- 12. ДИНАМІЧНИЙ ЗАПУСК ВСІХ БОТІВ ---
async def run_single_bot(group_id: int, group_name: str, token: str):
    bot = Bot(token=token)
    ACTIVE_BOTS[group_id] = bot
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        logging.info(f"[{group_name}] Бот успішно запущений.")
        await dp._polling(
            bot=bot,
            handle_as_tasks=True,
            polling_timeout=30,
        )
    except TelegramUnauthorizedError:
        logging.error(f"[{group_name}] Токен відкликано або недійсний! Вимикаю бота в БД.")
        conn = get_conn()
        conn.execute("UPDATE groups SET is_active = 0 WHERE group_id = ?", (group_id,))
        conn.commit()
        conn.close()
        reload_all_caches()
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        logging.error(f"[{group_name}] Помилка polling: {exc}")
    finally:
        ACTIVE_BOTS.pop(group_id, None)
        await bot.session.close()


async def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
    )
    noise_filter = NetworkNoiseFilter()
    for logger_name in ("aiogram.dispatcher", "aiogram.event"):
        logging.getLogger(logger_name).addFilter(noise_filter)

    init_db()

    asyncio.create_task(reminder_worker())
    asyncio.create_task(daily_backup_worker())

    running_tasks: Dict[int, asyncio.Task] = {}

    while not stop_event.is_set():
        conn = get_conn()
        db_bots = {
            gid: (gname, tok)
            for gid, gname, tok in conn.execute(
                "SELECT group_id, group_name, bot_token FROM groups WHERE is_active = 1"
            ).fetchall()
        }
        conn.close()

        for gid, (gname, tok) in db_bots.items():
            if gid not in running_tasks or running_tasks[gid].done():
                running_tasks[gid] = asyncio.create_task(run_single_bot(gid, gname, tok))

        for gid in list(running_tasks.keys()):
            if gid not in db_bots:
                running_tasks[gid].cancel()
                del running_tasks[gid]

        await asyncio.sleep(5)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        stop_event.set()

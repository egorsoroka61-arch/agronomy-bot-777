import asyncio
import html
import logging
import os
import re
import sqlite3
import time as time_mod
from datetime import datetime, time, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from aiogram import BaseMiddleware, Bot, Dispatcher, F, types
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramUnauthorizedError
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
URL_RE = re.compile(r"https?://[^\s<>\"']+")

# --- 2. IN-MEMORY КЕШ ДЛЯ ПІКОВИХ НАВАНТАЖЕНЬ ---
BOT_CACHE: Dict[int, dict] = {}         # bot_id -> {"group_id": int, "group_name": str, "is_active": bool}
ADMIN_CACHE: Dict[int, set] = {}        # group_id -> {user_id, ...}
SCHEDULE_CACHE: Dict[int, list] = {}    # group_id -> [row_dict, ...]
ACTIVE_BOTS: Dict[int, Bot] = {}        # group_id -> Bot instance
BAD_TOKENS: set = set()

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


def esc(text: Optional[str]) -> str:
    if text is None:
        return ""
    return html.escape(str(text), quote=False)


def extract_valid_url(raw: Optional[str]) -> str:
    if not raw:
        return ""
    match = URL_RE.search(str(raw).strip())
    if not match:
        return ""
    url = match.group(0).rstrip(".,;)")
    return url if len(url) >= 10 else ""


# --- 3. БАЗА ДАНИХ ТА КЕШУВАННЯ ---
def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=15000;")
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
            "subject": row[5] or "",
            "lesson_type": row[6] or "",
            "teacher": row[7] or "Не вказано",
            "link": row[8] or "",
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
        "📊 <b>Статус сервера та системи</b>\n\n"
        f"⏱ <b>Аптайм:</b> <code>{uptime_str}</code>\n"
        f"🧠 <b>Пам'ять (RAM):</b> <code>{mem_line}</code>\n"
        f"🗄 <b>Розмір БД:</b> <code>{db_size_kb:.1f} КБ</code>\n"
        f"🤖 <b>Активні боти:</b> <code>{active_groups} / {total_groups}</code> (polling: <code>{len(ACTIVE_BOTS)}</code>)\n"
        f"👥 <b>Студентів у базі:</b> <code>{total_students}</code> (нагадування: <code>{rem_on_students}</code>)\n"
        f"📚 <b>Записів розкладу:</b> <code>{total_pairs}</code>"
    )


# --- 4. MIDDLEWARE ---
class TenantContextMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        bot: Bot = data["bot"]
        ctx = BOT_CACHE.get(bot.id)
        if not ctx:
            reload_all_caches()
            ctx = BOT_CACHE.get(bot.id)
        if not ctx:
            logging.warning(f"Подія для невідомого bot_id={bot.id}. Перевірте таблицю groups.")
            return

        group_id = ctx["group_id"]
        data["group_id"] = group_id
        data["group_name"] = ctx["group_name"]

        user = getattr(event, "from_user", None) or data.get("event_from_user")
        if user is None:
            return await handler(event, data)

        conn = get_conn()
        banned = conn.execute(
            "SELECT 1 FROM banned WHERE group_id = ? AND user_id = ?",
            (group_id, user.id),
        ).fetchone()
        if not banned:
            conn.execute(
                """
                INSERT INTO users (group_id, user_id, name, reminders_enabled)
                VALUES (?, ?, ?, 1)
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

            if isinstance(event, types.Message):
                await event.answer("⏸ Бот цієї групи тимчасово призупинений. Звертайтесь до старости.")
            elif isinstance(event, types.CallbackQuery):
                await event.answer("⏸ Бот групи тимчасово призупинений.", show_alert=True)
            return

        return await handler(event, data)


dp.message.outer_middleware(TenantContextMiddleware())
dp.callback_query.outer_middleware(TenantContextMiddleware())


# --- 5. КЛАВІАТУРИ ---
def get_main_kb(user_id: int, group_id: int) -> ReplyKeyboardMarkup:
    kb = [
        [KeyboardButton(text="🏫 Очний розклад"), KeyboardButton(text="🌐 Онлайн заняття")],
        [KeyboardButton(text="🔎 Що зараз?"), KeyboardButton(text="🔔 Дзвінки")],
        [KeyboardButton(text="📝 Домашнє завдання"), KeyboardButton(text="📅 Який тиждень?")],
        [KeyboardButton(text="📢 Повідомити про зміни")],
    ]
    staff_row = []
    if is_group_staff(user_id, group_id):
        staff_row.append(KeyboardButton(text="⚙️ Адмінка групи"))
    if is_superadmin(user_id):
        staff_row.append(KeyboardButton(text="👑 Суперадмінка"))
    if staff_row:
        kb.append(staff_row)
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)


def get_starosta_kb(is_active: bool) -> InlineKeyboardMarkup:
    status_btn = "✅ Бот групи активний" if is_active else "⛔ Бот групи вимкнений"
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
            [
                InlineKeyboardButton(text="🙋‍♂️ Почати перекличку", callback_data="st_roll_start"),
                InlineKeyboardButton(text="📊 Звіт переклички", callback_data="st_roll_report"),
            ],
            [InlineKeyboardButton(text="👥 Студенти групи", callback_data="st_users")],
            [
                InlineKeyboardButton(text="🔨 Бан по ID", callback_data="st_ban"),
                InlineKeyboardButton(text="🔓 Розбан по ID", callback_data="st_unban"),
            ],
            [InlineKeyboardButton(text=status_btn, callback_data="st_toggle_active")],
            [InlineKeyboardButton(text="🧪 Діагностика розкладу", callback_data="st_diag")],
        ]
    )


def get_superadmin_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ Підключити нового бота", callback_data="sa_add_bot")],
            [InlineKeyboardButton(text="🤖 Керування ботами (список)", callback_data="sa_bots_p:0")],
            [
                InlineKeyboardButton(text="👑 Призначити старосту", callback_data="sa_add_st_p:0"),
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
                    text=f"{status} {gname}{tag}"[:45],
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

    text = (
        f"🤖 <b>Керування підключеними ботами</b> (всього: {total})\n"
        "Натисніть на групу, щоб увімкнути або призупинити:"
    )
    return text, InlineKeyboardMarkup(inline_keyboard=kb)


def build_starosta_groups_page_kb(page: int) -> tuple[str, InlineKeyboardMarkup]:
    conn = get_conn()
    rows = conn.execute("SELECT group_id, group_name FROM groups ORDER BY group_id").fetchall()
    conn.close()

    total = len(rows)
    total_pages = max(1, (total + BOTS_PER_PAGE - 1) // BOTS_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    chunk = rows[page * BOTS_PER_PAGE : (page + 1) * BOTS_PER_PAGE]

    kb = [[InlineKeyboardButton(text=gname[:45], callback_data=f"sa_st_g:{gid}")] for gid, gname in chunk]
    if total_pages > 1:
        prev_p = (page - 1) % total_pages
        next_p = (page + 1) % total_pages
        kb.append(
            [
                InlineKeyboardButton(text="⬅️", callback_data=f"sa_add_st_p:{prev_p}"),
                InlineKeyboardButton(text=f"Стор. {page + 1}/{total_pages}", callback_data="noop"),
                InlineKeyboardButton(text="➡️", callback_data=f"sa_add_st_p:{next_p}"),
            ]
        )
    text = "Оберіть групу для призначення старости:"
    return text, InlineKeyboardMarkup(inline_keyboard=kb)


def build_hw_payload(group_id: int, user_id: int) -> tuple[str, Optional[InlineKeyboardMarkup]]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT subject, task FROM homework WHERE group_id = ? ORDER BY subject", (group_id,)
    ).fetchall()
    done_rows = conn.execute(
        "SELECT subject FROM user_hw_status WHERE group_id = ? AND user_id = ?",
        (group_id, user_id),
    ).fetchall()
    conn.close()

    if not rows:
        return "🎉 Актуальних домашніх завдань для вашої групи поки немає!", None

    done_set = {r[0] for r in done_rows}
    lines = ["📝 <b>Домашні завдання групи:</b>\n<i>Натисніть на предмет, щоб відмітити виконання</i>\n"]
    kb = []
    for idx, (subj, task) in enumerate(rows):
        is_done = subj in done_set
        mark = "✅" if is_done else "⬜️"
        if is_done:
            lines.append(f"✅ <b>{esc(subj)}:</b>\n└ <s>{esc(task)}</s>\n")
        else:
            lines.append(f"⬜️ <b>{esc(subj)}:</b>\n└ {esc(task)}\n")
        kb.append(
            [
                InlineKeyboardButton(
                    text=f"{mark} {subj[:35]}",
                    callback_data=f"hw_tog:{idx}",
                )
            ]
        )

    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb)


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
        lines = [f"{icon} <b>{title_mode} ({esc(group_name)})</b>\nТиждень: <b>{week}</b>\n"]
        has_any = False

        for d_name in DAYS_UA[:6]:
            lessons = get_day_lessons(group_id, d_name, week)
            if not lessons:
                continue
            has_any = True
            lines.append(f"📌 <b>{d_name}:</b>")
            for les in lessons:
                s_esc = esc(les["subject"])
                t_esc = esc(les["teacher"])
                lt_part = f" ({esc(les['lesson_type'])})" if les["lesson_type"].strip() else ""
                valid_url = extract_valid_url(les["link"]) if mode == "on" else ""
                if valid_url:
                    lines.append(
                        f'  {les["pair_num"]}. <a href="{html.escape(valid_url, quote=True)}">{s_esc}</a>{lt_part} - {t_esc}'
                    )
                else:
                    lines.append(f"  {les['pair_num']}. <b>{s_esc}</b>{lt_part} - {t_esc}")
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
            f"📅 <b>{label_day} - Неділя</b> ({target_dt.strftime('%d.%m')})\n"
            "Вихідний! Пар немає 😊"
        )
        return text, InlineKeyboardMarkup(inline_keyboard=[nav_row(scope)])

    day_name = DAYS_UA[day_idx]
    lessons = get_day_lessons(group_id, day_name, week)

    if not lessons:
        text = (
            f"📅 <b>{label_day}: {day_name}</b> ({target_dt.strftime('%d.%m')}, {week})\n"
            "Пар немає! 🎉"
        )
        return text, InlineKeyboardMarkup(inline_keyboard=[nav_row(scope)])

    if mode == "off":
        lines = [
            f"🏫 <b>Очний розклад ({esc(group_name)})</b>\n"
            f"📅 {label_day}: <b>{day_name}</b> ({target_dt.strftime('%d.%m')}) | <b>{week}</b>\n"
        ]
        for les in lessons:
            t_range = next(((s, e) for s, e, n in LESSON_TIMES if n == les["pair_num"]), None)
            time_str = f" ({t_range[0].strftime('%H:%M')})" if t_range else ""
            lt_part = f" - <i>{esc(les['lesson_type'])}</i>" if les["lesson_type"].strip() else ""
            lines.append(
                f"{les['pair_num']}️⃣ <b>{esc(les['subject'])}</b>{time_str}{lt_part}\n"
                f"👨‍🏫 {esc(les['teacher'])}\n"
            )
        return "\n".join(lines).strip(), InlineKeyboardMarkup(inline_keyboard=[nav_row(scope)])

    lines = [
        f"🌐 <b>Онлайн заняття ({esc(group_name)})</b>\n"
        f"📅 {label_day}: <b>{day_name}</b> ({target_dt.strftime('%d.%m')}) | <b>{week}</b>\n"
    ]
    kb_rows = []
    for les in lessons:
        lt_part = f" ({esc(les['lesson_type'])})" if les["lesson_type"].strip() else ""
        lines.append(
            f"{les['pair_num']}️⃣ <b>{esc(les['subject'])}</b>{lt_part}\n"
            f"👨‍🏫 {esc(les['teacher'])}\n"
        )
        valid_url = extract_valid_url(les["link"])
        if valid_url:
            kb_rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🔗 {les['pair_num']} пара: {les['subject'][:28]}",
                        url=valid_url,
                    )
                ]
            )
    kb_rows.append(nav_row(scope))
    return "\n".join(lines).strip(), InlineKeyboardMarkup(inline_keyboard=kb_rows)


# --- 6. БАЗОВІ КОМАНДИ ТА РОЗКЛАД ---
@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext, group_id: int, group_name: str):
    await state.clear()
    await message.answer(
        f"Вітаю, <b>{esc(message.from_user.first_name)}</b>! 👋\n"
        f"Ви підключені до бота групи <b>{esc(group_name)}</b>.\n"
        "Команда /reminders дозволяє вмикати або вимикати нагадування за 10 хв до пари.",
        reply_markup=get_main_kb(message.from_user.id, group_id),
        parse_mode="HTML",
    )


@dp.message(Command("cancel"))
async def cmd_cancel(message: types.Message, state: FSMContext, group_id: int):
    await state.clear()
    await message.answer(
        "❌ Дію скасовано.",
        reply_markup=get_main_kb(message.from_user.id, group_id),
    )


@dp.message(Command("reminders"))
async def cmd_reminders(message: types.Message, state: FSMContext, group_id: int):
    await state.clear()
    conn = get_conn()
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
        await message.answer("🔔 Нагадування за 10 хвилин до початку пари <b>увімкнено</b>.", parse_mode="HTML")
    else:
        await message.answer(
            "🔕 Нагадування перед парами <b>вимкнено</b>. Натисніть /reminders, щоб увімкнути знову.",
            parse_mode="HTML",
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
    try:
        await call.message.edit_reply_markup(reply_markup=kb)
    except TelegramBadRequest:
        pass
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
    try:
        await call.message.edit_reply_markup(reply_markup=kb)
    except TelegramBadRequest:
        pass
    await call.answer("🔔 Нагадування увімкнено")


@dp.message(F.text == "📅 Який тиждень?")
async def show_week_type(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(f"📅 Зараз: <b>{get_week_type()}</b>", parse_mode="HTML")


@dp.message(F.text == "🏫 Очний розклад")
async def show_offline(message: types.Message, state: FSMContext, group_id: int, group_name: str):
    await state.clear()
    text, kb = build_schedule_view(group_id, group_name, mode="off", scope="today")
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@dp.message(F.text == "🌐 Онлайн заняття")
async def show_online(message: types.Message, state: FSMContext, group_id: int, group_name: str):
    await state.clear()
    text, kb = build_schedule_view(group_id, group_name, mode="on", scope="today")
    await message.answer(text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)


@dp.callback_query(F.data.startswith("sch:"))
async def cb_switch_schedule(call: types.CallbackQuery, group_id: int, group_name: str):
    parts = call.data.split(":")
    if len(parts) < 3:
        return await call.answer("Оновіть розклад через меню.")
    _, mode, scope = parts[0], parts[1], parts[2]
    text, kb = build_schedule_view(group_id, group_name, mode=mode, scope=scope)
    try:
        await call.message.edit_text(
            text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True
        )
    except TelegramBadRequest:
        pass
    await call.answer()


@dp.message(F.text == "🔎 Що зараз?")
async def what_is_now(message: types.Message, state: FSMContext, group_id: int, group_name: str):
    await state.clear()
    now_dt = get_now_ua()
    if now_dt.weekday() == 6:
        return await message.answer("Вихідний! Відпочивайте. 😊")

    now = now_dt.time()
    week = get_week_type(now_dt)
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


@dp.message(F.text == "🔔 Дзвінки")
async def show_bells(message: types.Message, state: FSMContext):
    await state.clear()
    now = get_now_ua().time()
    lines = ["🔔 <b>Розклад дзвінків та поточний статус:</b>\n"]
    found = False

    for i, (s, e, num) in enumerate(LESSON_TIMES):
        if s <= now <= e:
            rem = (e.hour * 60 + e.minute) - (now.hour * 60 + now.minute)
            lines.append(f"🟢 <b>{num} пара: {s.strftime('%H:%M')}-{e.strftime('%H:%M')}</b> (до кінця {rem} хв)")
            found = True
        else:
            lines.append(f"⚪️ {num} пара: {s.strftime('%H:%M')}-{e.strftime('%H:%M')}")
            if not found and i < len(LESSON_TIMES) - 1:
                ns = LESSON_TIMES[i + 1][0]
                if e < now < ns:
                    rem = (ns.hour * 60 + ns.minute) - (now.hour * 60 + now.minute)
                    lines.append(f"   ☕️ <b>Зараз перерва</b> (до {num + 1} пари {rem} хв)")
                    found = True

    await message.answer("\n".join(lines), parse_mode="HTML")


# --- 7. ДОМАШНЄ ЗАВДАННЯ ---
@dp.message(F.text.in_({"📝 Домашнє завдання", "📝 Домашка"}))
async def show_hw(message: types.Message, state: FSMContext, group_id: int):
    await state.clear()
    text, kb = build_hw_payload(group_id, message.from_user.id)
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@dp.callback_query(F.data.startswith(("hw_tog:", "hw_t:")))
async def toggle_hw(call: types.CallbackQuery, group_id: int):
    try:
        idx = int(call.data.split(":", 1)[1])
    except (IndexError, ValueError):
        return await call.answer("Помилка даних.")

    conn = get_conn()
    rows = conn.execute(
        "SELECT subject, task FROM homework WHERE group_id = ? ORDER BY subject", (group_id,)
    ).fetchall()
    if idx < 0 or idx >= len(rows):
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
    conn.close()

    text, kb = build_hw_payload(group_id, call.from_user.id)
    try:
        await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except TelegramBadRequest:
        pass
    await call.answer("Оновлено!")


# --- 8. ПЕРЕКЛИЧКА ТА ЗВ'ЯЗОК ЗІ СТАРОСТОЮ ---
@dp.message(F.text == "📋 Перекличка")
async def roll_call_msg(message: types.Message, state: FSMContext, group_id: int):
    await state.clear()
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
    await message.answer(f"🙋‍♂️ Ви відмітились на парі!\nЗагалом відмітилось у групі: <b>{count}</b>", parse_mode="HTML")


@dp.callback_query(F.data == "st_mark_here")
async def st_mark_here(call: types.CallbackQuery, group_id: int):
    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO roll_call (group_id, user_id, name) VALUES (?, ?, ?)",
        (group_id, call.from_user.id, call.from_user.full_name),
    )
    conn.commit()
    conn.close()
    await call.answer("✅ Відмічено!")
    try:
        await call.message.edit_text("✅ Ви відмітилися на занятті.")
    except TelegramBadRequest:
        pass


@dp.message(F.text.in_({"📢 Повідомити про зміни", "⚠️ Повідомити про помилку"}))
async def report_start(message: types.Message, state: FSMContext):
    await state.set_state(MultiStates.stud_wait_report)
    await message.answer("✍️ Опишіть проблему з посиланням або зміну в розкладі (або /cancel для скасування):")


@dp.message(MultiStates.stud_wait_report)
async def report_send(message: types.Message, state: FSMContext, bot: Bot, group_id: int, group_name: str):
    if not message.text:
        return await message.answer("Надішліть текстове повідомлення або /cancel.")
    await state.clear()
    recipients = set(ADMIN_CACHE.get(group_id, set())) | SUPERADMINS
    text = (
        f"⚠️ <b>Звернення від студента ({esc(group_name)})</b>\n"
        f"Від: {esc(message.from_user.full_name)} (<code>{message.from_user.id}</code>)\n\n"
        f"{esc(message.text)}"
    )
    for uid in recipients:
        try:
            await bot.send_message(uid, text, parse_mode="HTML")
        except Exception:
            pass
    await message.answer("✅ Повідомлення надіслано старості групи!")


# --- 9. АДМІНКА СТАРОСТИ ГРУПИ ---
@dp.message(F.text == "⚙️ Адмінка групи")
async def open_starosta_panel(message: types.Message, state: FSMContext, group_id: int, group_name: str):
    if not is_group_staff(message.from_user.id, group_id):
        return
    await state.clear()
    active = BOT_CACHE.get(message.bot.id, {}).get("is_active", True)
    await message.answer(
        f"⚙️ <b>Панель керування групою {esc(group_name)}</b>",
        reply_markup=get_starosta_kb(active),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "st_toggle_active")
async def st_toggle_active(call: types.CallbackQuery, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return await call.answer("❌ Немає прав.", show_alert=True)

    curr = BOT_CACHE.get(call.bot.id, {}).get("is_active", True)
    new_val = not curr
    conn = get_conn()
    conn.execute("UPDATE groups SET is_active = ? WHERE group_id = ?", (1 if new_val else 0, group_id))
    conn.commit()
    conn.close()
    if call.bot.id in BOT_CACHE:
        BOT_CACHE[call.bot.id]["is_active"] = new_val

    try:
        await call.message.edit_reply_markup(reply_markup=get_starosta_kb(new_val))
    except TelegramBadRequest:
        pass
    await call.answer("✅ Бот групи активовано." if new_val else "⛔ Бот групи призупинено.")


@dp.callback_query(F.data == "st_diag")
async def st_diag(call: types.CallbackQuery, group_id: int, group_name: str):
    if not is_group_staff(call.from_user.id, group_id):
        return await call.answer("❌ Немає прав.", show_alert=True)

    items = SCHEDULE_CACHE.get(group_id, [])
    if not items:
        await call.message.answer(f"⚠️ Для групи <b>{esc(group_name)}</b> розклад у базі порожній.", parse_mode="HTML")
        return await call.answer()

    lines = [f"🧪 <b>Діагностика розкладу ({esc(group_name)})</b> - записів: {len(items)}\n"]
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
    await call.message.answer(text, parse_mode="HTML")
    await call.answer()


@dp.callback_query(F.data == "st_roll_start")
async def st_roll_start(call: types.CallbackQuery, bot: Bot, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return await call.answer("❌ Немає прав.", show_alert=True)

    conn = get_conn()
    conn.execute("DELETE FROM roll_call WHERE group_id = ?", (group_id,))
    conn.commit()
    users = [r[0] for r in conn.execute("SELECT user_id FROM users WHERE group_id = ?", (group_id,)).fetchall()]
    conn.close()

    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🙋‍♂️ Я ТУТ!", callback_data="st_mark_here")]]
    )
    sent = 0
    for uid in users:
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
            pass

    await call.message.answer(f"🚀 Перекличку запущено (надіслано {sent} студентам).")
    await call.answer()


@dp.callback_query(F.data.in_({"st_roll_report", "st_roll_list"}))
async def st_roll_report(call: types.CallbackQuery, group_id: int, group_name: str):
    if not is_group_staff(call.from_user.id, group_id):
        return await call.answer("❌ Немає прав.", show_alert=True)

    conn = get_conn()
    all_u = conn.execute("SELECT user_id, name FROM users WHERE group_id = ? ORDER BY name", (group_id,)).fetchall()
    pres_u = conn.execute("SELECT user_id, name FROM roll_call WHERE group_id = ? ORDER BY name", (group_id,)).fetchall()
    conn.close()

    p_ids = {u[0] for u in pres_u}
    pres_lines = "\n".join(f"{i + 1}. {esc(u[1] or f'ID {u[0]}')}" for i, u in enumerate(pres_u)) or "<i>Ніхто ще не відмітився</i>"
    absent = [esc(u[1] or f"ID {u[0]}") for u in all_u if u[0] not in p_ids]
    abs_lines = "\n".join(f"{i + 1}. {name}" for i, name in enumerate(absent)) if absent else "<i>Усі присутні!</i>"

    text = (
        f"📊 <b>Звіт переклички ({esc(group_name)})</b>\n"
        f"✅ Присутні: <b>{len(pres_u)}</b> | ❌ Відсутні: <b>{len(absent)}</b>\n\n"
        f"<b>Присутні:</b>\n{pres_lines}\n\n"
        f"<b>Відсутні:</b>\n{abs_lines}"
    )
    if len(text) > 4000:
        text = text[:3950] + "\n..."

    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🗑 Очистити список переклички", callback_data="st_roll_clear")]]
    )
    await call.message.answer(text, reply_markup=kb, parse_mode="HTML")
    await call.answer()


@dp.callback_query(F.data == "st_roll_clear")
async def st_roll_clear(call: types.CallbackQuery, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return await call.answer("❌ Немає прав.", show_alert=True)
    conn = get_conn()
    conn.execute("DELETE FROM roll_call WHERE group_id = ?", (group_id,))
    conn.commit()
    conn.close()
    try:
        await call.message.edit_text("🗑 Список переклички очищено.")
    except TelegramBadRequest:
        pass
    await call.answer()


@dp.callback_query(F.data == "st_users")
async def st_list_users(call: types.CallbackQuery, group_id: int, group_name: str):
    if not is_group_staff(call.from_user.id, group_id):
        return await call.answer("❌ Немає прав.", show_alert=True)

    conn = get_conn()
    us = conn.execute("SELECT user_id, name FROM users WHERE group_id = ? ORDER BY name", (group_id,)).fetchall()
    conn.close()
    if not us:
        await call.message.answer("У групі ще немає зареєстрованих студентів.")
        return await call.answer()

    res = f"👥 <b>Студенти групи {esc(group_name)} ({len(us)}):</b>\n\n" + "\n".join(
        f"{i + 1}. {esc(u[1] or 'Без імені')} - <code>{u[0]}</code>" for i, u in enumerate(us)
    )
    if len(res) > 4000:
        res = res[:3950] + "\n..."
    await call.message.answer(res, parse_mode="HTML")
    await call.answer()


@dp.callback_query(F.data == "st_broadcast")
async def st_broadcast_start(call: types.CallbackQuery, state: FSMContext, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return await call.answer("❌ Немає прав.", show_alert=True)
    await state.set_state(MultiStates.st_wait_broadcast)
    await call.message.answer("📢 Введіть текст оголошення для студентів вашої групи (або /cancel):")
    await call.answer()


@dp.message(MultiStates.st_wait_broadcast)
async def st_broadcast_send(message: types.Message, state: FSMContext, bot: Bot, group_id: int):
    if not is_group_staff(message.from_user.id, group_id):
        return
    if not message.text:
        return await message.answer("Надішліть текст оголошення або /cancel.")
    await state.clear()
    conn = get_conn()
    users = [r[0] for r in conn.execute("SELECT user_id FROM users WHERE group_id = ?", (group_id,)).fetchall()]
    conn.close()
    sent = 0
    body = f"📢 <b>Оголошення від старости:</b>\n\n{esc(message.text)}"
    for uid in users:
        try:
            await bot.send_message(uid, body, parse_mode="HTML")
            sent += 1
            await asyncio.sleep(0.04)
        except Exception:
            pass
    await message.answer(f"✅ Оголошення надіслано {sent} студентам групи.")


@dp.callback_query(F.data == "st_edit_hw")
async def st_edit_hw_choose(call: types.CallbackQuery, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return await call.answer("❌ Немає прав.", show_alert=True)
    subjects = sorted({x["subject"] for x in SCHEDULE_CACHE.get(group_id, []) if x["subject"]})
    if not subjects:
        await call.message.answer("Спочатку потрібно завантажити розклад групи.")
        return await call.answer()
    kb = [[InlineKeyboardButton(text=s[:45], callback_data=f"st_hw_s:{i}")] for i, s in enumerate(subjects)]
    await call.message.answer("Оберіть предмет для зміни ДЗ:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await call.answer()


@dp.callback_query(F.data.startswith("st_hw_s:"))
async def st_edit_hw_prompt(call: types.CallbackQuery, state: FSMContext, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return await call.answer("❌ Немає прав.", show_alert=True)
    try:
        idx = int(call.data.split(":", 1)[1])
    except (IndexError, ValueError):
        return await call.answer("Помилка вибору.")
    subjects = sorted({x["subject"] for x in SCHEDULE_CACHE.get(group_id, []) if x["subject"]})
    if idx < 0 or idx >= len(subjects):
        return await call.answer("Помилка вибору.")
    subj = subjects[idx]
    await state.update_data(st_hw_subj=subj)
    await state.set_state(MultiStates.st_wait_hw_text)
    await call.message.answer(
        f"✍️ Введіть нове ДЗ для предмета <b>{esc(subj)}</b> (або <code>-</code> щоб видалити):",
        parse_mode="HTML",
    )
    await call.answer()


@dp.message(MultiStates.st_wait_hw_text)
async def st_edit_hw_save(message: types.Message, state: FSMContext, group_id: int):
    if not message.text:
        return await message.answer("Надішліть текст завдання або <code>-</code> для видалення.", parse_mode="HTML")
    data = await state.get_data()
    subj = data.get("st_hw_subj")
    await state.clear()
    if not subj:
        return await message.answer("❌ Стан скинувся. Оберіть предмет ще раз.")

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
        conn.execute("DELETE FROM user_hw_status WHERE group_id = ? AND subject = ?", (group_id, subj))
        msg = f"✅ ДЗ з предмета <b>{esc(subj)}</b> оновлено!"
    conn.commit()
    conn.close()
    await message.answer(msg, parse_mode="HTML")


@dp.callback_query(F.data == "st_clear_hw")
async def st_clear_hw_menu(call: types.CallbackQuery, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return await call.answer("❌ Немає прав.", show_alert=True)
    conn = get_conn()
    rows = conn.execute(
        "SELECT subject FROM homework WHERE group_id = ? ORDER BY subject", (group_id,)
    ).fetchall()
    conn.close()
    if not rows:
        await call.message.answer("Список ДЗ порожній.")
        return await call.answer()
    kb = [[InlineKeyboardButton(text=f"🗑 {r[0][:40]}", callback_data=f"st_hw_del:{i}")] for i, r in enumerate(rows)]
    await call.message.answer("Натисніть на предмет, щоб видалити ДЗ:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await call.answer()


@dp.callback_query(F.data.startswith("st_hw_del:"))
async def st_clear_hw_exec(call: types.CallbackQuery, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return await call.answer("❌ Немає прав.", show_alert=True)
    try:
        idx = int(call.data.split(":", 1)[1])
    except (IndexError, ValueError):
        return await call.answer("Помилка вибору.")
    conn = get_conn()
    rows = conn.execute(
        "SELECT subject FROM homework WHERE group_id = ? ORDER BY subject", (group_id,)
    ).fetchall()
    if 0 <= idx < len(rows):
        subj = rows[idx][0]
        conn.execute("DELETE FROM homework WHERE group_id = ? AND subject = ?", (group_id, subj))
        conn.execute("DELETE FROM user_hw_status WHERE group_id = ? AND subject = ?", (group_id, subj))
        conn.commit()
    conn.close()
    try:
        await call.message.edit_text("✅ Завдання видалено.")
    except TelegramBadRequest:
        pass
    await call.answer()


@dp.callback_query(F.data == "st_edit_link")
async def st_edit_link_choose(call: types.CallbackQuery, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return await call.answer("❌ Немає прав.", show_alert=True)
    unique_pairs = sorted(
        {(x["subject"], x["lesson_type"], x["teacher"]) for x in SCHEDULE_CACHE.get(group_id, []) if x["subject"]}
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
        return await call.answer("❌ Немає прав.", show_alert=True)
    try:
        idx = int(call.data.split(":", 1)[1])
    except (IndexError, ValueError):
        return await call.answer("Помилка вибору.")
    unique_pairs = sorted(
        {(x["subject"], x["lesson_type"], x["teacher"]) for x in SCHEDULE_CACHE.get(group_id, []) if x["subject"]}
    )
    if idx < 0 or idx >= len(unique_pairs):
        return await call.answer("Помилка вибору.")
    item = unique_pairs[idx]
    await state.update_data(st_lk_item=item)
    await state.set_state(MultiStates.st_wait_link_url)
    await call.message.answer(
        f"🔗 Надішліть нове посилання (Zoom / Meet) для <b>{esc(item[0])} ({esc(item[1])})</b> або <code>-</code> щоб прибрати:",
        parse_mode="HTML",
    )
    await call.answer()


@dp.message(MultiStates.st_wait_link_url)
async def st_edit_link_save(message: types.Message, state: FSMContext, group_id: int):
    raw = (message.text or "").strip()
    if not raw:
        return await message.answer("Надішліть посилання текстом або <code>-</code>.", parse_mode="HTML")
    new_url = "" if raw == "-" else extract_valid_url(raw)
    if raw != "-" and not new_url:
        return await message.answer(
            "❌ Посилання має починатися з <code>http://</code> або <code>https://</code>. Спробуйте ще раз або /cancel:",
            parse_mode="HTML",
        )

    data = await state.get_data()
    item = data.get("st_lk_item")
    await state.clear()
    if not item:
        return await message.answer("❌ Стан скинувся. Оберіть пару ще раз.")
    subj, lt, teacher = item

    conn = get_conn()
    conn.execute(
        "UPDATE schedule_items SET link = ? WHERE group_id = ? AND subject = ? AND lesson_type = ?",
        (new_url, group_id, subj, lt),
    )
    if new_url:
        conn.execute(
            """
            INSERT OR REPLACE INTO saved_links (subject_key, lesson_type, teacher_key, link)
            VALUES (?, ?, ?, ?)
            """,
            (subj.lower(), lt, teacher.lower(), new_url),
        )
    else:
        conn.execute(
            "DELETE FROM saved_links WHERE subject_key = ? AND lesson_type = ? AND teacher_key = ?",
            (subj.lower(), lt, teacher.lower()),
        )
    conn.commit()
    conn.close()
    reload_all_caches()
    await message.answer(
        f"✅ Посилання для <b>{esc(subj)} ({esc(lt)})</b> оновлено!",
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "st_edit_teacher")
async def st_edit_teacher_choose(call: types.CallbackQuery, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return await call.answer("❌ Немає прав.", show_alert=True)
    unique_pairs = sorted(
        {(x["subject"], x["lesson_type"], x["teacher"]) for x in SCHEDULE_CACHE.get(group_id, []) if x["subject"]}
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
        return await call.answer("❌ Немає прав.", show_alert=True)
    try:
        idx = int(call.data.split(":", 1)[1])
    except (IndexError, ValueError):
        return await call.answer("Помилка вибору.")
    unique_pairs = sorted(
        {(x["subject"], x["lesson_type"], x["teacher"]) for x in SCHEDULE_CACHE.get(group_id, []) if x["subject"]}
    )
    if idx < 0 or idx >= len(unique_pairs):
        return await call.answer("Помилка вибору.")
    item = unique_pairs[idx]
    await state.update_data(st_tc_item=item)
    await state.set_state(MultiStates.st_wait_teacher_name)
    await call.message.answer(
        f"👨‍🏫 Введіть ПІБ викладача для <b>{esc(item[0])} ({esc(item[1])})</b>\n"
        f"(зараз: <code>{esc(item[2])}</code>):",
        parse_mode="HTML",
    )
    await call.answer()


@dp.message(MultiStates.st_wait_teacher_name)
async def st_edit_teacher_save(message: types.Message, state: FSMContext, group_id: int):
    new_teacher = (message.text or "").strip()
    if len(new_teacher) < 3:
        return await message.answer("❌ Надто коротке ім'я. Введіть ПІБ викладача або /cancel:")
    data = await state.get_data()
    item = data.get("st_tc_item")
    await state.clear()
    if not item:
        return await message.answer("❌ Стан скинувся. Оберіть предмет ще раз.")
    subj, lt, _ = item

    conn = get_conn()
    conn.execute(
        "UPDATE schedule_items SET teacher = ? WHERE group_id = ? AND subject = ? AND lesson_type = ?",
        (new_teacher, group_id, subj, lt),
    )
    conn.commit()
    conn.close()
    reload_all_caches()
    await message.answer(
        f"✅ Викладача для <b>{esc(subj)} ({esc(lt)})</b> змінено на <b>{esc(new_teacher)}</b>!",
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "st_ban")
async def st_ban_prompt(call: types.CallbackQuery, state: FSMContext, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return await call.answer("❌ Немає прав.", show_alert=True)
    await state.set_state(MultiStates.st_wait_ban_id)
    await call.message.answer("🔨 Введіть числовий Telegram ID користувача для бану:")
    await call.answer()


@dp.message(MultiStates.st_wait_ban_id)
async def st_ban_exec(message: types.Message, state: FSMContext, group_id: int):
    raw = (message.text or "").strip()
    if not raw.isdigit():
        return await message.answer("❌ ID має складатися лише з цифр.")
    uid = int(raw)
    if is_group_staff(uid, group_id):
        return await message.answer("❌ Неможливо заблокувати адміністратора.")
    await state.clear()
    conn = get_conn()
    conn.execute("INSERT OR IGNORE INTO banned (group_id, user_id) VALUES (?, ?)", (group_id, uid))
    conn.commit()
    conn.close()
    await message.answer(f"🔨 Користувача <code>{uid}</code> заблоковано в цій групі.", parse_mode="HTML")


@dp.callback_query(F.data == "st_unban")
async def st_unban_prompt(call: types.CallbackQuery, state: FSMContext, group_id: int):
    if not is_group_staff(call.from_user.id, group_id):
        return await call.answer("❌ Немає прав.", show_alert=True)
    await state.set_state(MultiStates.st_wait_unban_id)
    await call.message.answer("🔓 Введіть Telegram ID користувача для розблокування:")
    await call.answer()


@dp.message(MultiStates.st_wait_unban_id)
async def st_unban_exec(message: types.Message, state: FSMContext, group_id: int):
    raw = (message.text or "").strip()
    if not raw.isdigit():
        return await message.answer("❌ ID має складатися лише з цифр.")
    uid = int(raw)
    await state.clear()
    conn = get_conn()
    conn.execute("DELETE FROM banned WHERE group_id = ? AND user_id = ?", (group_id, uid))
    conn.commit()
    conn.close()
    await message.answer(f"🔓 Користувача <code>{uid}</code> розблоковано.", parse_mode="HTML")


# --- 10. СУПЕРАДМІНКА ---
@dp.message(F.text == "👑 Суперадмінка")
async def open_superadmin(message: types.Message, state: FSMContext):
    if not is_superadmin(message.from_user.id):
        return
    await state.clear()
    await message.answer(
        "👑 <b>Панель суперадміністратора мережі ботів</b>",
        reply_markup=get_superadmin_kb(),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "noop")
async def cb_noop(call: types.CallbackQuery):
    await call.answer()


@dp.callback_query(F.data == "sa_status")
async def sa_status(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return await call.answer("❌ Доступ заборонено.", show_alert=True)
    await call.message.answer(get_server_status_text(), parse_mode="HTML")
    await call.answer()


@dp.callback_query(F.data == "sa_backup_now")
async def sa_backup_now(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return await call.answer("❌ Доступ заборонено.", show_alert=True)
    ts = get_now_ua().strftime("%Y%m%d_%H%M")
    tmp_path = f"/tmp/multibot_backup_{ts}.db"
    try:
        create_db_backup(tmp_path)
        await call.message.answer_document(
            FSInputFile(tmp_path),
            caption=f"💾 Резервна копія бази даних станом на <code>{get_now_ua().strftime('%d.%m.%Y %H:%M')}</code>",
            parse_mode="HTML",
        )
    except Exception as exc:
        logging.exception("Помилка ручного бекапу:")
        await call.message.answer(f"❌ Помилка створення бекапу: <code>{esc(str(exc))}</code>", parse_mode="HTML")
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
    await call.answer("Бекап створено!")


@dp.callback_query(F.data == "sa_add_bot")
async def sa_add_bot_step1(call: types.CallbackQuery, state: FSMContext):
    if not is_superadmin(call.from_user.id):
        return await call.answer("❌ Доступ заборонено.", show_alert=True)
    await state.set_state(MultiStates.sa_add_bot_group)
    await call.message.answer(
        "1️⃣ Введіть назву групи (для 2 курсу: <code>1 група</code>..<code>6 група</code>; "
        "для інших курсів - шифр з таблиці деканату, наприклад <code>Агро-26003б</code> або <code>1 курс 3 група</code>):",
        parse_mode="HTML",
    )
    await call.answer()


@dp.message(MultiStates.sa_add_bot_group)
async def sa_add_bot_step2(message: types.Message, state: FSMContext):
    if not is_superadmin(message.from_user.id):
        return
    gname = (message.text or "").strip()
    if not gname:
        return await message.answer("Введіть назву групи текстом або /cancel.")
    await state.update_data(new_group_name=gname)
    await state.set_state(MultiStates.sa_add_bot_token)
    await message.answer(
        f"2️⃣ Тепер надішліть API-токен нового бота від @BotFather для <b>{esc(gname)}</b>:",
        parse_mode="HTML",
    )


@dp.message(MultiStates.sa_add_bot_token)
async def sa_add_bot_finish(message: types.Message, state: FSMContext):
    if not is_superadmin(message.from_user.id):
        return
    token = (message.text or "").strip()
    data = await state.get_data()
    gname = data.get("new_group_name")
    await state.clear()
    if not gname or not token:
        return await message.answer("❌ Неповні дані. Почніть додавання бота ще раз.")

    test_bot = Bot(token=token)
    try:
        me = await test_bot.get_me()
    except Exception as exc:
        return await message.answer(
            f"❌ Недійсний токен або помилка Telegram API:\n<code>{esc(str(exc))}</code>",
            parse_mode="HTML",
        )
    finally:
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

    BAD_TOKENS.discard(token)
    reload_all_caches()
    await message.answer(
        f"✅ Бот @{esc(me.username or str(me.id))} успішно підключений до <b>{esc(gname)}</b>!\n"
        "⚡ Запускаю опитування протягом 5 секунд без перезавантаження сервера...",
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("sa_bots_p:"))
async def sa_list_bots(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return await call.answer("❌ Доступ заборонено.", show_alert=True)
    try:
        page = int(call.data.split(":", 1)[1])
    except (IndexError, ValueError):
        page = 0
    text, kb = build_bots_page_kb(page)
    if call.message.text and "Керування підключеними ботами" in call.message.text:
        try:
            await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        except TelegramBadRequest:
            pass
    else:
        await call.message.answer(text, reply_markup=kb, parse_mode="HTML")
    await call.answer()


@dp.callback_query(F.data.startswith("sa_tog_bot:"))
async def sa_toggle_bot(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return await call.answer("❌ Доступ заборонено.", show_alert=True)
    parts = call.data.split(":")
    gid = int(parts[1])
    page = int(parts[2]) if len(parts) > 2 else 0
    conn = get_conn()
    conn.execute("UPDATE groups SET is_active = 1 - is_active WHERE group_id = ?", (gid,))
    conn.commit()
    conn.close()
    reload_all_caches()
    text, kb = build_bots_page_kb(page)
    try:
        await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except TelegramBadRequest:
        pass
    await call.answer("Статус змінено!")


@dp.callback_query(F.data.startswith("sa_del_bot:"))
async def sa_delete_bot(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return await call.answer("❌ Доступ заборонено.", show_alert=True)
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
    try:
        await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except TelegramBadRequest:
        pass
    await call.answer("Бота видалено!")


@dp.callback_query(F.data.startswith(("sa_add_st_p:", "sa_add_starosta")))
async def sa_add_starosta_choose_group(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return await call.answer("❌ Доступ заборонено.", show_alert=True)
    page = int(call.data.split(":", 1)[1]) if ":" in call.data else 0
    conn = get_conn()
    cnt = conn.execute("SELECT COUNT(*) FROM groups").fetchone()[0]
    conn.close()
    if cnt == 0:
        await call.message.answer("Немає створених груп.")
        return await call.answer()

    text, kb = build_starosta_groups_page_kb(page)
    if call.message.text and "Оберіть групу для призначення старости" in call.message.text:
        try:
            await call.message.edit_text(text, reply_markup=kb)
        except TelegramBadRequest:
            pass
    else:
        await call.message.answer(text, reply_markup=kb)
    await call.answer()


@dp.callback_query(F.data.startswith("sa_st_g:"))
async def sa_add_starosta_prompt_user(call: types.CallbackQuery, state: FSMContext):
    if not is_superadmin(call.from_user.id):
        return await call.answer("❌ Доступ заборонено.", show_alert=True)
    gid = int(call.data.split(":", 1)[1])
    await state.update_data(target_gid=gid)
    await state.set_state(MultiStates.sa_assign_starosta_user)
    await call.message.answer(
        "👤 <b>Перешліть будь-яке повідомлення</b> від майбутнього старости сюди в чат\n"
        "АБО надішліть його числовий Telegram ID:",
        parse_mode="HTML",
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
    elif message.forward_from:
        target_uid = message.forward_from.id
        target_name = message.forward_from.full_name
    elif message.text and message.text.strip().isdigit():
        target_uid = int(message.text.strip())
        target_name = f"ID {target_uid}"
    else:
        return await message.answer(
            "❌ Не вдалося визначити ID (можливо, у користувача прихована пересилка). Надішліть його числовий ID."
        )

    data = await state.get_data()
    gid = data.get("target_gid")
    await state.clear()
    if not gid:
        return await message.answer("❌ Стан скинувся. Оберіть групу ще раз.")

    conn = get_conn()
    g_row = conn.execute("SELECT group_name, bot_token FROM groups WHERE group_id = ?", (gid,)).fetchone()
    if not g_row:
        conn.close()
        return await message.answer("❌ Групу не знайдено.")
    g_name, g_token = g_row

    if target_name.startswith("ID "):
        u_row = conn.execute(
            "SELECT name FROM users WHERE group_id = ? AND user_id = ?", (gid, target_uid)
        ).fetchone()
        if u_row and u_row[0]:
            target_name = u_row[0]

    conn.execute(
        "INSERT OR REPLACE INTO group_admins (group_id, user_id, full_name) VALUES (?, ?, ?)",
        (gid, target_uid, target_name),
    )
    conn.commit()
    conn.close()
    reload_all_caches()

    notify_ok = False
    bot_inst = ACTIVE_BOTS.get(gid)
    temp_bot = None
    try:
        sender = bot_inst or Bot(token=g_token)
        if bot_inst is None:
            temp_bot = sender
        await sender.send_message(
            target_uid,
            f"👑 Вас призначено <b>старостою групи {esc(g_name)}</b>!\nНатисніть /start, щоб відкрити кнопку \"⚙️ Адмінка групи\".",
            parse_mode="HTML",
        )
        notify_ok = True
    except Exception:
        pass
    finally:
        if temp_bot is not None:
            await temp_bot.session.close()

    note = "Студент отримав сповіщення." if notify_ok else "Сповіщення з'явиться після /start у боті групи."
    await message.answer(
        f"✅ Користувача <b>{esc(target_name)}</b> (<code>{target_uid}</code>) призначено старостою групи <b>{esc(g_name)}</b>!\n{note}",
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "sa_list_starostas")
async def sa_list_starostas(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return await call.answer("❌ Доступ заборонено.", show_alert=True)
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
        [InlineKeyboardButton(text=f"❌ {gname}: {fname} ({uid})"[:45], callback_data=f"sa_del_st:{gid}:{uid}")]
        for gid, gname, uid, fname in rows
    ]
    await call.message.answer(
        "👑 <b>Призначені старости</b> (натисніть, щоб зняти права):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="HTML",
    )
    await call.answer()


@dp.callback_query(F.data.startswith("sa_del_st:"))
async def sa_del_starosta(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return await call.answer("❌ Доступ заборонено.", show_alert=True)
    _, gid, uid = call.data.split(":")
    conn = get_conn()
    conn.execute("DELETE FROM group_admins WHERE group_id = ? AND user_id = ?", (int(gid), int(uid)))
    conn.commit()
    conn.close()
    reload_all_caches()
    try:
        await call.message.edit_text("✅ Права старости знято.")
    except TelegramBadRequest:
        pass
    await call.answer()


@dp.callback_query(F.data == "sa_dl_excel")
async def sa_download_excel(call: types.CallbackQuery):
    if not is_superadmin(call.from_user.id):
        return await call.answer("❌ Доступ заборонено.", show_alert=True)
    tmp_path = "/tmp/schedule_template.xlsx"
    try:
        export_schedule_template(DB_PATH, tmp_path)
        await call.message.answer_document(
            FSInputFile(tmp_path),
            caption="📥 Поточний розклад усіх груп у форматі Excel. Відредагуйте та завантажте назад.",
        )
    except Exception as exc:
        logging.exception("Помилка експорту Excel:")
        await call.message.answer(f"❌ Помилка формування Excel: <code>{esc(str(exc))}</code>", parse_mode="HTML")
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
    await call.answer()


@dp.callback_query(F.data == "sa_ul_excel")
async def sa_upload_excel_prompt(call: types.CallbackQuery, state: FSMContext):
    if not is_superadmin(call.from_user.id):
        return await call.answer("❌ Доступ заборонено.", show_alert=True)
    await state.set_state(MultiStates.sa_wait_excel)
    await call.message.answer(
        "📤 Надішліть заповнений <code>.xlsx</code> файл (шаблон або файл деканату), або /cancel:",
        parse_mode="HTML",
    )
    await call.answer()


@dp.message(MultiStates.sa_wait_excel, F.document)
async def sa_upload_excel_process(message: types.Message, state: FSMContext, bot: Bot):
    if not is_superadmin(message.from_user.id):
        return
    doc = message.document
    if not (doc.file_name or "").lower().endswith(".xlsx"):
        return await message.answer("❌ Файл повинен мати розширення <code>.xlsx</code>.", parse_mode="HTML")

    await state.clear()
    tmp_in = f"/tmp/schedule_import_{doc.file_unique_id}.xlsx"
    try:
        await bot.download(doc, destination=tmp_in)
        ok, report = import_schedule_excel(DB_PATH, tmp_in)
        if ok:
            reload_all_caches()
            await message.answer(f"✅ {esc(report)}", parse_mode="HTML")
        else:
            await message.answer(f"❌ {esc(report)}", parse_mode="HTML")
    except Exception as exc:
        logging.exception("Помилка імпорту Excel:")
        await message.answer(f"❌ Помилка обробки Excel: <code>{esc(str(exc))}</code>", parse_mode="HTML")
    finally:
        if os.path.exists(tmp_in):
            os.remove(tmp_in)


@dp.message(MultiStates.sa_wait_excel)
async def sa_upload_excel_invalid(message: types.Message):
    if not is_superadmin(message.from_user.id):
        return
    await message.answer("⚠️ Надішліть саме документ формату <code>.xlsx</code> або натисніть /cancel.", parse_mode="HTML")


@dp.callback_query(F.data == "sa_global_bc")
async def sa_global_bc_prompt(call: types.CallbackQuery, state: FSMContext):
    if not is_superadmin(call.from_user.id):
        return await call.answer("❌ Доступ заборонено.", show_alert=True)
    await state.set_state(MultiStates.sa_global_broadcast)
    await call.message.answer(
        "📣 Введіть повідомлення для розсилки по <b>ВСІХ</b> підключених групах (або /cancel):",
        parse_mode="HTML",
    )
    await call.answer()


@dp.message(MultiStates.sa_global_broadcast)
async def sa_global_bc_exec(message: types.Message, state: FSMContext):
    if not is_superadmin(message.from_user.id):
        return
    if not message.text:
        return await message.answer("Надішліть текстове оголошення або /cancel.")
    await state.clear()

    conn = get_conn()
    bots = conn.execute("SELECT group_id, bot_token FROM groups WHERE is_active = 1").fetchall()
    conn.close()

    body = f"📣 <b>Важливе повідомлення:</b>\n\n{esc(message.text)}"
    total_sent = 0
    for gid, token in bots:
        conn = get_conn()
        users = [r[0] for r in conn.execute("SELECT user_id FROM users WHERE group_id = ?", (gid,)).fetchall()]
        conn.close()
        if not users:
            continue

        bot_inst = ACTIVE_BOTS.get(gid)
        temp_bot = None
        try:
            sender = bot_inst or Bot(token=token)
            if bot_inst is None:
                temp_bot = sender
            for uid in users:
                try:
                    await sender.send_message(uid, body, parse_mode="HTML")
                    total_sent += 1
                    await asyncio.sleep(0.04)
                except Exception:
                    pass
        finally:
            if temp_bot is not None:
                await temp_bot.session.close()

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
                                lt_part = f" ({esc(les['lesson_type'])})" if les["lesson_type"].strip() else ""
                                text = (
                                    f"⏰ <b>Через {REMINDER_LEAD_MINUTES} хв ({start_t.strftime('%H:%M')}) починається {pair_num} пара!</b>\n\n"
                                    f"📚 <b>{esc(les['subject'])}</b>{lt_part}\n"
                                    f"👨‍🏫 {esc(les['teacher'])}"
                                )
                                kb_rows = []
                                valid_url = extract_valid_url(les["link"])
                                if valid_url:
                                    kb_rows.append(
                                        [InlineKeyboardButton(text="🔗 Підключитися до пари", url=valid_url)]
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
                                            parse_mode="HTML",
                                            disable_web_page_preview=True,
                                        )
                                        await asyncio.sleep(0.04)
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
                            caption=f"🛡 Щоденний автобекап бази даних (<code>{now_dt.strftime('%d.%m.%Y %H:%M')}</code>)",
                            parse_mode="HTML",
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
    try:
        me = await bot.get_me()
        conn = get_conn()
        conn.execute(
            "UPDATE groups SET bot_id = ?, bot_username = ? WHERE group_id = ?",
            (me.id, me.username or "", group_id),
        )
        conn.commit()
        conn.close()
        reload_all_caches()

        ACTIVE_BOTS[group_id] = bot
        await bot.delete_webhook(drop_pending_updates=True)
        logging.info(f"[{group_name}] Бот @{me.username} успішно запущений.")
        await dp._polling(
            bot=bot,
            handle_as_tasks=True,
            polling_timeout=30,
            allowed_updates=dp.resolve_used_update_types(),
        )
    except TelegramUnauthorizedError:
        logging.error(f"[{group_name}] Токен відкликано або недійсний! Вимикаю бота в БД.")
        BAD_TOKENS.add(token)
        conn = get_conn()
        conn.execute("UPDATE groups SET is_active = 0 WHERE group_id = ?", (group_id,))
        conn.commit()
        conn.close()
        reload_all_caches()
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        logging.exception(f"[{group_name}] Помилка polling: {exc}")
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
                "SELECT group_id, group_name, bot_token FROM groups"
            ).fetchall()
        }
        conn.close()

        for gid, (gname, tok) in db_bots.items():
            if tok in BAD_TOKENS:
                continue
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

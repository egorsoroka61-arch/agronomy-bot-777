import asyncio
import sqlite3
import logging
import os
import re
from datetime import datetime, time, timedelta, timezone
from aiogram import BaseMiddleware, Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton

# --- 1. НАЛАШТУВАННЯ ---
API_TOKEN = os.getenv('BOT_TOKEN', '8641455876:AAFh4Nc-AodXASKtbcsKnrOwcO6-xsfdVcY')
ADMINS = [1604690472]
DB_PATH = '/app/data/group_bot.db'

bot = Bot(token=API_TOKEN)
dp = Dispatcher()

LESSON_TIMES = [
    (time(8, 30), time(9, 50), 1),
    (time(10, 10), time(11, 30), 2),
    (time(11, 50), time(13, 10), 3),
    (time(13, 30), time(14, 50), 4),
    (time(15, 10), time(16, 30), 5)
]

class States(StatesGroup):
    waiting_for_hw_text = State()
    waiting_for_report = State()
    waiting_for_broadcast = State() 
    waiting_for_ban_id = State()    
    waiting_for_unban_id = State()


class BotAccessMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if user is None or user.id in ADMINS:
            return await handler(event, data)

        conn = sqlite3.connect(DB_PATH)
        banned = conn.execute(
            "SELECT 1 FROM banned WHERE user_id = ?", (user.id,)
        ).fetchone()
        conn.close()

        if banned:
            if isinstance(event, types.CallbackQuery):
                await event.answer("❌ Ви заблоковані.", show_alert=True)
            elif isinstance(event, types.Message):
                return
            return

        if not is_bot_active():
            if (
                isinstance(event, types.Message)
                and event.text
                and event.text.split(maxsplit=1)[0].split("@", 1)[0] == "/start"
            ):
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
                    "Якщо потрібно — звертайтесь до адміністратора особисто."
                )
            return

        return await handler(event, data)


dp.message.outer_middleware(BotAccessMiddleware())
dp.callback_query.outer_middleware(BotAccessMiddleware())

# --- 2. БАЗА ДАНИХ ТА ЧАС ---
def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('CREATE TABLE IF NOT EXISTS homework (subject TEXT PRIMARY KEY, task TEXT)')
    cursor.execute('CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, name TEXT)')
    cursor.execute('CREATE TABLE IF NOT EXISTS banned (user_id INTEGER PRIMARY KEY)')
    cursor.execute('CREATE TABLE IF NOT EXISTS roll_call (user_id INTEGER PRIMARY KEY, name TEXT)')
    cursor.execute('CREATE TABLE IF NOT EXISTS user_hw_status (user_id INTEGER, subject TEXT, PRIMARY KEY (user_id, subject))')
    cursor.execute('CREATE TABLE IF NOT EXISTS bot_status (id INTEGER PRIMARY KEY CHECK (id = 1), active INTEGER NOT NULL DEFAULT 1)')
    cursor.execute('INSERT OR IGNORE INTO bot_status (id, active) VALUES (1, 1)')
    conn.commit()
    conn.close()


def is_bot_active():
    conn = sqlite3.connect(DB_PATH)
    active = conn.execute('SELECT active FROM bot_status WHERE id = 1').fetchone()
    conn.close()
    return bool(active and active[0])


def set_bot_active(active: bool):
    conn = sqlite3.connect(DB_PATH)
    conn.execute('UPDATE bot_status SET active = ? WHERE id = 1', (1 if active else 0,))
    conn.commit(); conn.close()


def can_use_bot(user_id: int) -> bool:
    return user_id in ADMINS or is_bot_active()


async def notify_users_about_bot_status(active: bool):
    conn = sqlite3.connect(DB_PATH)
    users = conn.execute('SELECT user_id FROM users').fetchall()
    conn.close()
    message = (
        "✅ Бот активований. Можете звертатися до бота у будь-який час, коли є питання.\n\n"
        "Якщо бот не відповідає — звертайтеся до адміністратора."
        if active else
        "⚠️ Бот тимчасово деактивований.\n\n"
        "Зараз питання приймає адміністратор.\n"
        "Якщо потрібна допомога — звертайтеся особисто до адміністратора."
    )
    for (user_id,) in users:
        try:
            await bot.send_message(user_id, message)
        except Exception:
            continue

UA_TZ = timezone(timedelta(hours=2))


def get_now_ua():
    return datetime.now(UA_TZ)


def get_week_type():
    week_num = get_now_ua().isocalendar()[1]
    return "Знаменник" if week_num % 2 != 0 else "Чисельник"

# --- 3. НОВИЙ РОЗКЛАД СЕМЕСТРУ ---
SCHEDULE = {
    "Понеділок": {
        "Чисельник": "1. 08:30 — Землеробство практика\n2. 10:10 — Фізіологія рослин з основами біохімії лекція\n3. 11:50 — Безпека праці і життєдіяльності практика\n4. 13:30 — Безпека праці і життєдіяльності практика",
        "Знаменник": "1. 08:30 — Землеробство практика\n2. 10:10 — Фізіологія рослин з основами біохімії лекція\n3. 11:50 — ґрунтознавство з основами геології практика\n4. 13:30 — ґрунтознавство з основами геології практика"
    },
    "Вівторок": {
        "Чисельник": "1. 08:30 — Землеробство лекція\n2. 10:10 — ґрунтознавство з основами геології лекція\n3. 11:50 — Технології тваринництва пасіка практика",
        "Знаменник": "1. 08:30 — Землеробство лекція\n2. 10:10 — ґрунтознавство з основами геології лекція\n3. 11:50 — Безпека праці і життєдіяльності практика"
    },
    "Середа": {
        "Чисельник": "1. 08:30 — Технології тваринництва пасіка практика",
        "Знаменник": "Занять немає"
    },
    "Четвер": {
        "Чисельник": "1. 08:30 — Генетика практика\n2. 10:10 — Сільськогосподарська ентомологія практика\n3. 11:50 — Фізіологія рослин з основами біохімії практика",
        "Знаменник": "1. 08:30 — Генетика практика\n2. 10:10 — Сільськогосподарська ентомологія практика\n3. 11:50 — Фізіологія рослин з основами біохімії практика"
    },
    "П'ятниця": {
        "Чисельник": "2. 10:10 — Генетика лекція\n3. 11:50 — Сільськогосподарська ентомологія лекція",
        "Знаменник": "2. 10:10 — Генетика лекція\n3. 11:50 — Сільськогосподарська ентомологія лекція\n4. 13:30 — Безпека праці і життєдіяльності практика"
    },
    "Субота": {
        "Чисельник": "1. 08:30 — Основи національного спротиву\n2. 10:10 — Основи національного спротиву",
        "Знаменник": "1. 08:30 — Основи національного спротиву\n2. 10:10 — Основи національного спротиву"
    }
}

TEACHERS_DATA = {
    "Землеробство": {
        "Лекція": {"Чисельник": "Танчик Семен Петрович", "Знаменник": "Танчик Семен Петрович"},
        "Практика": {"Чисельник": "Іванюк М.Ф.", "Знаменник": "Іванюк М.Ф."}
    },
    "Фізіологія рослин з основами біохімії": {
        "Лекція": {"Чисельник": "Андрій Бабицький", "Знаменник": "Андрій Бабицький"},
        "Практика": {"Чисельник": "Несторова Наталія Георгіївна", "Знаменник": "Несторова Наталія Георгіївна"}
    },
    "Безпека праці і життєдіяльності": {
        "Практика": {
            "Чисельник": "Бондарь Валерія Іванівна",
            "Знаменник": "Бондарь Валерія Іванівна"
        }
    },
    "ґрунтознавство з основами геології": {
        "Лекція": {"Чисельник": "Забалуєв Віктор Олексійович", "Знаменник": "Забалуєв Віктор Олексійович"},
        "Практика": {"Чисельник": "Забалуєв В.О.", "Знаменник": "Забалуєв В.О."}
    },
    "Технології тваринництва пасіка": {
        "Практика": {"Чисельник": "Викладач кафедри конярства і бджільництва", "Знаменник": "Викладач кафедри конярства і бджільництва"}
    },
    "Генетика": {
        "Лекція": {"Чисельник": "Башкірова Н.В.", "Знаменник": "Башкірова Н.В."},
        "Практика": {"Чисельник": "Дмитренко Ю.М.", "Знаменник": "Дмитренко Ю.М."}
    },
    "Сільськогосподарська ентомологія": {
        "Лекція": {"Чисельник": "Пасічник Олена Петрівна", "Знаменник": "Пасічник Олена Петрівна"},
        "Практика": {"Чисельник": "Пасічник Лариса Петрівна", "Знаменник": "Пасічник Лариса Петрівна"}
    },
    "Основи національного спротиву": {
        "Лекція": {"Чисельник": "Корнєєв Юрій Валентинович", "Знаменник": "Корнєєв Юрій Валентинович"}
    },
    "Основи національного спротиву": {
        "Лекція": {"Чисельник": "Корнєєв Юрій Валентинович", "Знаменник": "Корнєєв Юрій Валентинович"}
    }
}

ONLINE_LINKS = {
    "Землеробство": {
        "Лекція": "https://us04web.zoom.us/j/88442918096?pwd=ZkR6VW5rbEUwcXBVVFlXZE93aXBQUT09",
        "Практика": "https://us04web.zoom.us/j/78441875391?pwd=RUJ2RjVoVXlyZFVhNEltOVBjcjRTUT09"
    },
    "Фізіологія рослин з основами біохімії": {
        "Лекція": "https://meet.google.com/ogk-spgc-hfc",
        "Практика": "https://meet.google.com/gxu-vzxu-ing"
    },
    "Безпека праці і життєдіяльності": {
        "Практика": "https://us04web.zoom.us/j/5970256096?pwd=bXhyYVBMcTVOaFA1YXc3Q2J4dTJyZz09"
    },
    "ґрунтознавство з основами геології": {
        "Лекція": "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFl0blFzekZkQmNxOHVCMDY5UT09",
        "Практика": "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFl0blFzekZkQmNxOHVCMDY5UT09"
    },
    "Технології тваринництва пасіка": {
        "Практика": "https://nubip-edu-ua.zoom.us/j/8127633515?pwd=QTEzRXQ0YWFyalZPUTZJbGlMbTMrdz09&omn=85477024245"
    },
    "Генетика": {
        "Лекція": "https://us05web.zoom.us/j/5817763423?pwd=EwPy3tEsBaMag6Sf6h94AACWTv16EY.1",
        "Практика": "https://us05web.zoom.us/j/2503982715?pwd=WXlJdU0vdzh4QWZiYXJqTjVZMkxZdz09"
    },
    "Сільськогосподарська ентомологія": {
        "Лекція": "https://meet.google.com/boj-ojhk-qhr",
        "Практика": "https://meet.google.com/boj-ojhk-qhr"
    },
    "Основи національного спротиву": {
        "Лекція": "https://nubip-edu-ua.zoom.us/j/8220982428?pwd=bmM3bjlvWXgzZFdvZmJCVUVBQlBWUT09"
    },
    "Основи національного спротиву": {
        "Лекція": "https://nubip-edu-ua.zoom.us/j/8220982428?pwd=bmM3bjlvWXgzZFdvZmJCVUVBQlBWUT09"
    }
}

SPECIFIC_LINKS = {
    "Безпека праці і життєдіяльності_Понеділок_4_Чисельник": "https://us04web.zoom.us/j/78884478787?pwd=btcN5rcwnkcIRjVlHSGEsql9zXhDN3.1",
    "Технології тваринництва пасіка_Середа_1_Чисельник": "https://nubip-edu-ua.zoom.us/j/9024639615?pwd=VDVXbWZ3RlIzQ1F4TmZJVW9XZnA5QT09",
    "Безпека праці і життєдіяльності_Вівторок_3_Знаменник": "https://us04web.zoom.us/j/78884478787?pwd=btcN5rcwnkcIRjVlHSGEsql9zXhDN3.1"
}

# --- 4. ДОПОМІЖНА ФУНКЦІЯ РОЗКЛАДУ ---
def get_v(d, k, lt, w):
    x = d.get(k)
    if not x: return "Не вказано"
    if isinstance(x, str): return x
    y = x.get(lt)
    if not y: return "Не вказано"
    if isinstance(y, str): return y
    return y.get(w, "Не вказано")

# Допоміжна функція для побудови тексту та кнопок ДЗ
def build_hw_payload(user_id: int):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT subject, task FROM homework")
    hws = cur.fetchall()

    cur.execute("SELECT subject FROM user_hw_status WHERE user_id = ?", (user_id,))
    completed_subjects = {row[0] for row in cur.fetchall()}
    conn.close()

    if not hws:
        return "Завдань немає! 🌴", None

    res = "📝 **АКТУАЛЬНЕ ДОМАШНЄ ЗАВДАННЯ:**\n"
    res += "_Натискайте на кнопку предмета, щоб позначити як виконане_\n\n"

    kb = []
    for idx, (s, t) in enumerate(hws):
        is_done = s in completed_subjects
        status_icon = "✅" if is_done else "⬜️"

        if is_done:
            res += f"✅ **{s}**: ~{t}~\n\n"
        else:
            res += f"🔹 **{s}**:\n{t}\n\n"

        btn_text = f"{status_icon} {s}"
        kb.append([InlineKeyboardButton(text=btn_text, callback_data=f"toggle_hw:{idx}")])

    reply_markup = InlineKeyboardMarkup(inline_keyboard=kb)
    return res, reply_markup

# --- 5. ОСНОВНІ ХЕНДЛЕРИ РОЗКЛАДУ ---

@dp.message(F.text == "🏫 Очний розклад")
async def show_offline(message: types.Message):
    week = get_week_type()
    day = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"][get_now_ua().weekday()]
    if get_now_ua().weekday() == 6:
        return await message.answer("Вихідний! 😊")

    day_data = SCHEDULE.get(day, {}).get(week, "Занять немає")
    if day_data == "Занять немає":
        return await message.answer(f"🏫 **ОЧНИЙ РОЗКЛАД ({week})**\n📅 {day}\n────────────────────\nЗанять немає! 🎉", parse_mode="Markdown")

    res = f"🏫 **ОЧНИЙ РОЗКЛАД ({week})**\n📅 {day}\n────────────────────\n"
    for lesson in day_data.split('\n'):
        if not lesson or "немає" in lesson: continue
        l_type = "Лекція" if "лекція" in lesson.lower() else "Семінар" if "семінар" in lesson.lower() else "Практика"
        clean = re.sub(r'(?i)\s*(лекція|практика|семінар)', '', lesson).strip()
        teacher = "Не вказано"
        for key in TEACHERS_DATA:
            if key.lower() in clean.lower():
                teacher = get_v(TEACHERS_DATA, key, l_type, week)
                break
        res += f"📘 **{clean}** — *{l_type.upper()}*\n👨‍🏫 {teacher}\n\n"
    await message.answer(res, parse_mode="Markdown")

@dp.message(F.text == "🌐 Онлайн заняття")
async def show_online(message: types.Message):
    week = get_week_type()
    day = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"][get_now_ua().weekday()]
    if get_now_ua().weekday() == 6:
        return await message.answer("Вихідний! 😊")

    day_data = SCHEDULE.get(day, {}).get(week, "")
    if not day_data or day_data == "Занять немає":
        return await message.answer(f"🌐 **ОНЛАЙН РОЗКЛАД ({week})**\n📅 {day}\n────────────────────\nСьогодні пар немає! 🎉", parse_mode="Markdown")

    res = f"🌐 **ОНЛАЙН РОЗКЛАД ({week})**\n📅 {day}\n────────────────────\n"
    kb = []
    for lesson in day_data.split('\n'):
        if not lesson: continue
        l_type = "Лекція" if "лекція" in lesson.lower() else "Семінар" if "семінар" in lesson.lower() else "Практика"
        clean = re.sub(r'(?i)\s*(лекція|практика|семінар)', '', lesson).strip()
        
        pair_match = re.match(r'^(\d+)\.', clean)
        pair_num = pair_match.group(1) if pair_match else ""

        teacher, link = "Не вказано", ""
        matched_key = ""
        for key in TEACHERS_DATA:
            if key.lower() in clean.lower():
                matched_key = key
                teacher = get_v(TEACHERS_DATA, key, l_type, week)
                link = get_v(ONLINE_LINKS, key, l_type, week)
                break
        
        specific_key = f"{matched_key}_{day}_{pair_num}_{week}"
        if specific_key in SPECIFIC_LINKS:
            link = SPECIFIC_LINKS[specific_key]

        res += f"📘 **{clean}** ({l_type})\n👨‍🏫 {teacher}\n\n"
        if link and "http" in link:
            kb.append([InlineKeyboardButton(text=f"🔗 {clean[:20]}...", url=link)])
            
    await message.answer(res, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb) if kb else None, parse_mode="Markdown")

# --- 6. ДИНАМІКА ---

@dp.message(F.text == "🔎 Що зараз?")
async def what_is_now(message: types.Message):
    now = get_now_ua().time()
    week = get_week_type()
    day_name = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"][get_now_ua().weekday()]
    if get_now_ua().weekday() == 6:
        return await message.answer("Вихідний! Відпочивайте. 😊")

    day_data = SCHEDULE.get(day_name, {}).get(week, "")
    curr_num = next((num for s, e, num in LESSON_TIMES if s <= now <= e), None)
    next_num = next((num for s, e, num in LESSON_TIMES if now < s), None)

    found_c = next((l for l in day_data.split('\n') if curr_num and l.strip().startswith(f"{curr_num}.")), None)
    found_n = next((l for l in day_data.split('\n') if next_num and l.strip().startswith(f"{next_num}.")), None)

    res = f"🕒 **Зараз: {now.strftime('%H:%M')}**\n"
    res += f"📅 {day_name} ({week})\n\n"
    res += f"📘 **Йде пара:**\n{found_c if found_c else 'Зараз перерва або пар немає.'}\n\n"
    res += f"⏭ **Наступна пара:**\n{found_n if found_n else 'На сьогодні все!'}"
    await message.answer(res, parse_mode="Markdown")

# --- 7. ФІДБЕК ТА АДМІНКА ---

@dp.message(F.text == "📢 Повідомити про зміни")
async def report_start(message: types.Message, state: FSMContext):
    await state.set_state(States.waiting_for_report)
    await message.answer("Напишіть про зміну в розкладі. Я передам це адміну.")

@dp.message(States.waiting_for_report)
async def report_send(message: types.Message, state: FSMContext):
    for adm in ADMINS:
        await bot.send_message(adm, f"⚠️ **ЗМІНА В РОЗКЛАДІ!**\nВід: {message.from_user.full_name}\nТекст: {message.text}")
    await state.clear()
    await message.answer("Дякую, адмін отримав повідомлення! ✅")

@dp.message(F.text == "⚙️ Адмінка", lambda m: m.from_user.id in ADMINS)
async def admin_panel(message: types.Message):
    status_text = "✅ Бот активний" if is_bot_active() else "⛔ Бот деактивований"
    kb = [
        [InlineKeyboardButton(text="📝 Редагувати ДЗ", callback_data="admin_edit_hw")],
        [InlineKeyboardButton(text="📢 Розсилка групі", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="🙋‍♂️ Почати перекличку", callback_data="admin_start_roll")],
        [InlineKeyboardButton(text="📊 Присутні / Відсутні", callback_data="admin_show_roll")],
        [InlineKeyboardButton(text="👥 Список студентів", callback_data="admin_list_users")],
        [InlineKeyboardButton(text="🚫 Бан", callback_data="admin_ban"), 
         InlineKeyboardButton(text="🔓 Розбан", callback_data="admin_unban")],
        [InlineKeyboardButton(text=status_text, callback_data="admin_toggle_bot_status")],
        [InlineKeyboardButton(text="🧪 Діагностика", callback_data="admin_diag")]
    ]
    await message.answer("⚙️ ПАНЕЛЬ КЕРУВАННЯ", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data == "admin_toggle_bot_status")
async def toggle_bot_status_cb(cb: types.CallbackQuery):
    if cb.from_user.id not in ADMINS:
        await cb.answer("❌ Доступ обмежено.", show_alert=True)
        return

    new_status = not is_bot_active()
    set_bot_active(new_status)
    await notify_users_about_bot_status(new_status)
    await cb.message.answer(f"{'✅ Бот активовано' if new_status else '⛔ Бот деактивовано'}")
    await cb.answer()

@dp.callback_query(F.data == "admin_show_roll")
async def show_roll_report(cb: types.CallbackQuery):
    conn = sqlite3.connect(DB_PATH)
    all_users = conn.execute('SELECT user_id, name FROM users').fetchall()
    present_users = conn.execute('SELECT user_id, name FROM roll_call').fetchall()
    conn.close()
    if not all_users: return await cb.message.answer("База студентів порожня.")
    p_ids = {u[0] for u in present_users}
    absent = [u[1] for u in all_users if u[0] not in p_ids]
    res = f"📊 **ЗВІТ ПЕРЕКЛИЧКИ**\n✅ Присутні: {len(present_users)}\n❌ Відсутні: {len(absent)}\n\n"
    res += "**ВІДСУТНІ:**\n" + ("\n".join([f"{i+1}. {name}" for i, name in enumerate(absent)]) if absent else "_Всі є!_")
    await cb.message.answer(res, parse_mode="Markdown"); await cb.answer()

@dp.callback_query(F.data == "admin_list_users")
async def list_us_cb(cb: types.CallbackQuery):
    conn = sqlite3.connect(DB_PATH); us = conn.execute('SELECT user_id, name FROM users').fetchall(); conn.close()
    if not us: return await cb.message.answer("База порожня."); await cb.answer()
    res = "👥 **СТУДЕНТИ В БОТІ:**\n\n" + "\n".join([f"{i+1}. {u[1]} — ID: `{u[0]}`" for i, u in enumerate(us)])
    await cb.message.answer(res, parse_mode="Markdown"); await cb.answer()

@dp.callback_query(F.data == "admin_broadcast")
async def bc_start(cb: types.CallbackQuery, state: FSMContext):
    await cb.message.answer("Введіть текст оголошення для всієї групи:")
    await state.set_state(States.waiting_for_broadcast)
    await cb.answer()

@dp.message(States.waiting_for_broadcast)
async def bc_send(message: types.Message, state: FSMContext):
    conn = sqlite3.connect(DB_PATH); us = conn.execute('SELECT user_id FROM users').fetchall(); conn.close()
    c = 0
    for u in us:
        try: 
            await bot.send_message(u[0], f"📢 **ВАЖЛИВЕ ОГОЛОШЕННЯ:**\n\n{message.text}")
            c += 1
        except: continue
    await message.answer(f"✅ Відправлено {c} студентам."); await state.clear()

@dp.callback_query(F.data == "admin_ban")
async def ban_start(cb: types.CallbackQuery, state: FSMContext):
    await cb.message.answer("Введіть Telegram ID для блокування:")
    await state.set_state(States.waiting_for_ban_id)
    await cb.answer()

@dp.message(States.waiting_for_ban_id)
async def ban_proc(message: types.Message, state: FSMContext):
    tid = int(message.text) if message.text.isdigit() else 0
    if tid in ADMINS: return await message.answer("❌ Адміністратора заблокувати не можна.")
    conn = sqlite3.connect(DB_PATH); conn.execute('INSERT OR IGNORE INTO banned VALUES (?)', (tid,)); conn.commit(); conn.close()
    await message.answer(f"✅ Користувача {tid} заблоковано."); await state.clear()

@dp.callback_query(F.data == "admin_unban")
async def unban_start(cb: types.CallbackQuery, state: FSMContext):
    await cb.message.answer("Введіть ID для розблокування:")
    await state.set_state(States.waiting_for_unban_id)
    await cb.answer()

@dp.message(States.waiting_for_unban_id)
async def unban_proc(message: types.Message, state: FSMContext):
    if not message.text.isdigit(): return await message.answer("Введіть коректне числове ID.")
    conn = sqlite3.connect(DB_PATH); conn.execute('DELETE FROM banned WHERE user_id = ?', (int(message.text),)); conn.commit(); conn.close()
    await message.answer("✅ Користувача розблоковано."); await state.clear()

@dp.callback_query(F.data == "admin_start_roll")
async def roll_start_cb(cb: types.CallbackQuery):
    conn = sqlite3.connect(DB_PATH); conn.execute('DELETE FROM roll_call'); conn.commit()
    us = conn.execute('SELECT user_id FROM users').fetchall(); conn.close()
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🙋‍♂️ Я ТУТ!", callback_data="mark_present")]])
    for u in us:
        try: await bot.send_message(u[0], "🔔 **ПОЧАЛАСЯ ПЕРЕКЛИЧКА!**\nНатисніть кнопку нижче, щоб відмітитися.", reply_markup=kb)
        except: continue
    await cb.message.answer("🚀 Перекличку запущено!"); await cb.answer()

@dp.callback_query(F.data == "mark_present")
async def mark_pr_cb(cb: types.CallbackQuery):
    conn = sqlite3.connect(DB_PATH); conn.execute('INSERT OR IGNORE INTO roll_call VALUES (?, ?)', (cb.from_user.id, cb.from_user.full_name)); conn.commit(); conn.close()
    await cb.answer("✅ Відмічено!"); await cb.message.edit_text("✅ Ви відмітилися на занятті.")

@dp.callback_query(F.data == "admin_diag")
async def diag_cb(cb: types.CallbackQuery):
    rep = "🧪 **ДІАГНОСТИКА НОВОГО РОЗКЛАДУ**\n\n"
    for day, week_map in SCHEDULE.items():
        rep += f"📅 **{day.upper()}**\n"
        for week_name, txt in week_map.items():
            if not txt or txt == "Занять немає":
                rep += f"🔹 *{week_name}:* Занять немає\n"
            else:
                rep += f"🔹 *{week_name}:*\n{txt}\n"
        rep += "───────────────\n"
    await cb.message.answer(rep, parse_mode="Markdown")
    await cb.answer()

# --- 8. ДОМАШНЄ ЗАВДАННЯ З ПЕРСОНАЛЬНИМИ ГАЛОЧКАМИ ---

@dp.message(F.text == "📝 Домашнє завдання")
async def show_hw(message: types.Message):
    text, reply_markup = build_hw_payload(message.from_user.id)
    await message.answer(text, reply_markup=reply_markup, parse_mode="Markdown")

@dp.callback_query(F.data.startswith("toggle_hw:"))
async def toggle_hw_status(cb: types.CallbackQuery):
    try:
        idx = int(cb.data.split(":", 1)[1])
    except (IndexError, ValueError):
        await cb.answer("Некоректний предмет.")
        return

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT subject FROM homework ORDER BY rowid")
    subjects = [row[0] for row in cur.fetchall()]
    conn.close()

    if idx < 0 or idx >= len(subjects):
        await cb.answer("Предмет не знайдено.")
        return

    subject = subjects[idx]
    user_id = cb.from_user.id

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM user_hw_status WHERE user_id = ? AND subject = ?", (user_id, subject))
    exists = cur.fetchone()

    if exists:
        cur.execute("DELETE FROM user_hw_status WHERE user_id = ? AND subject = ?", (user_id, subject))
        await cb.answer(f"Позначено як невиконане: {subject}")
    else:
        cur.execute("INSERT OR REPLACE INTO user_hw_status VALUES (?, ?)", (user_id, subject))
        await cb.answer(f"Виконано: {subject}! 🎉")

    conn.commit()
    conn.close()

    text, reply_markup = build_hw_payload(user_id)
    try:
        await cb.message.edit_text(text, reply_markup=reply_markup, parse_mode="Markdown")
    except Exception:
        pass

@dp.callback_query(F.data == "admin_edit_hw")
async def edit_hw_start(cb: types.CallbackQuery):
    if cb.from_user.id not in ADMINS:
        await cb.answer("❌ Доступ обмежено.", show_alert=True)
        return

    subs = list(TEACHERS_DATA.keys())
    kb = [[InlineKeyboardButton(text=s, callback_data=f"edit_hw:{i}")] for i, s in enumerate(subs)]
    await cb.message.edit_text("Оберіть предмет для редагування ДЗ:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await cb.answer()

@dp.callback_query(F.data.startswith("edit_hw:"))
async def edit_hw_get(cb: types.CallbackQuery, state: FSMContext):
    if cb.from_user.id not in ADMINS:
        await cb.answer("❌ Доступ обмежено.", show_alert=True)
        return

    try:
        idx = int(cb.data.split(":", 1)[1])
    except (IndexError, ValueError):
        await cb.answer("Некоректний предмет.")
        return

    subs = list(TEACHERS_DATA.keys())
    if idx < 0 or idx >= len(subs):
        await cb.answer("Предмет не знайдено.")
        return

    s = subs[idx]
    await state.update_data(hw_subject=s)
    await state.set_state(States.waiting_for_hw_text)
    await cb.message.answer(f"Введіть ДЗ для **{s}**:")
    await cb.answer()

@dp.message(States.waiting_for_hw_text)
async def hw_save(message: types.Message, state: FSMContext):
    data = await state.get_data()
    s = data.get("hw_subject")
    if not s:
        await message.answer("⚠️ Спочатку виберіть предмет для редагування.")
        await state.clear()
        return

    conn = sqlite3.connect(DB_PATH)
    conn.execute("INSERT OR REPLACE INTO homework VALUES (?, ?)", (s, message.text))
    conn.commit()
    conn.close()
    await message.answer("✅ Домашнє завдання оновлено!")
    await state.clear()

# --- 9. СТАРТ ТА ЗАПУСК ---

@dp.message(Command("start"))
async def start_cmd(message: types.Message):
    conn = sqlite3.connect(DB_PATH)
    conn.execute('INSERT OR IGNORE INTO users VALUES (?, ?)', (message.from_user.id, message.from_user.full_name))
    conn.commit(); conn.close()

    if not can_use_bot(message.from_user.id):
        await message.answer(
            "⚠️ Бот тимчасово деактивований.\n"
            "Зараз питання приймає адміністратор.\n\n"
            "Якщо потрібно — звертайтесь до адміністратора особисто."
        )
        return

    kb = [
        [KeyboardButton(text="🏫 Очний розклад"), KeyboardButton(text="🌐 Онлайн заняття")],
        [KeyboardButton(text="🔎 Що зараз?"), KeyboardButton(text="📝 Домашнє завдання")],
        [KeyboardButton(text="📢 Повідомити про зміни"), KeyboardButton(text="📅 Який тиждень?")]
    ]
    if message.from_user.id in ADMINS: 
        kb.append([KeyboardButton(text="⚙️ Адмінка")])
    await message.answer("Бот оновлений до нового навчального семестру! 🌾", reply_markup=ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True))

@dp.message(F.text == "📅 Який тиждень?")
async def week_cmd(message: types.Message):
    await message.answer(f"Зараз: **{get_week_type()}**", parse_mode="Markdown")

async def main():
    init_db(); await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO); asyncio.run(main())

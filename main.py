import asyncio
import sqlite3
import logging
import os
import re
from datetime import datetime
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton

# --- 1. НАЛАШТУВАННЯ ---
API_TOKEN = os.getenv('BOT_TOKEN', '8641455876:AAFh4Nc-AodXASKtbcsKnrOwcO6-xsfdVcY')
ADMINS = [1604690472]
DB_PATH = '/app/data/group_bot.db'

bot = Bot(token=API_TOKEN)
dp = Dispatcher()

# --- 2. АВТОМАТИКА ТИЖНІВ ---
def get_week_type():
    week_num = datetime.now().isocalendar()[1]
    # Налаштовано: непарний тиждень — Знаменник, парний — Чисельник
    return "Знаменник" if week_num % 2 != 0 else "Чисельник"

# --- 3. ТОЧНИЙ РОЗКЛАД (АГРО-25002б) ---
# Витягнуто вручну з твого файлу спеціально для групи 25002б
SCHEDULE = {
    "Понеділок": {
        "Чисельник": "2. 10:10 — Сільськогосподарські машини лекція (к.7а, ауд. 102)\n3. 11:50 — Ботаніка лекція (к.1, ауд. 111)\n4. 13:30 — Ботаніка лекція (к.1, ауд. 111)",
        "Знаменник": "1. 08:30 — ґрунтознавство лекція (к.2, ауд. 33,40)\n2. 10:10 — ґрунтознавство лекція (к.2, ауд. 33,40)\n3. 11:50 — Ботаніка лекція (к.1, ауд. 111)\n4. 13:30 — Ботаніка лекція (к.1, ауд. 111)"
    },
    "Вівторок": {
        "Загальне": "2. 10:10 — Філософія лекція (к.4, ауд. 57к)\n3. 11:50 — Фізичне виховання\n4. 13:30 — Сільськогосподарські машини лекція (к.7а, ауд. 103)"
    },
    "Середа": {
        "Чисельник": "2. 10:10 — ґрунтознавство лекція (к.2, ауд. 53)\n3. 11:50 — Ботаніка лекція (к.2, ауд. 15)\n4. 13:30 — Ботаніка лекція (к.2, ауд. 15)",
        "Знаменник": "2. 10:10 — ґрунтознавство лекція (к.2, ауд. 53)\n3. 11:50 — Ботаніка лекція (к.2, ауд. 15)"
    },
    "Четвер": {
        "Чисельник": "1. 08:30 — Агрометеорологія лекція (к.4, ауд. 37) 2. 10:10 — Агроекологія лекція (к.2, ауд. 15)\n3. 11:50 — Правова культура практика (к.2, ауд. 15)",
        "Знаменник": "1. 08:30 — Агрометеорологія лекція (к.4, ауд. 37) 2. 10:10 — Філософія лекція (к.2, ауд. 36)\n3. 11:50 — Правова культура практика (к.2, ауд. 36)"
    },
    "П'ятниця": {
        "Чисельник": "2. 10:10 — Сільськогосподарські машини лекція (к.11, ауд. 136)\n3. 11:50 — Агрометеорологія практика\n4. 13:30 — Агроекологія практика (к.4, ауд. 74)",
        "Знаменник": "1. 08:30 — Сільськогосподарські машини практика (к.11, ауд. 136)\n2. 10:10 — Сільськогосподарські машини практика (к.11, ауд. 136)\n3. 11:50 — Агрометеорологія практика"
    }
}

# --- 4. ОНЛАЙН РОЗКЛАД ТА ДАНІ ---
@dp.message(F.text == "🌐 Онлайн заняття")
async def show_online(message: types.Message):
    week_type = get_week_type()
    curr_day = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"][datetime.now().weekday()]
    if datetime.now().weekday() > 4: return await message.answer("Вихідний! 😊")

    # ТУТ ТИ ЗМІНЮЄШ ВИКЛАДАЧІВ (ПРЕДМЕТ -> ТИП -> ТИЖДЕНЬ)
    TEACHERS = {
        "ґрунтознавство": {
            "Лекція": {"Чисельник": "Забалуєв В.О.", "Знаменник": "Забалуєв В.О."},
            "Практика": {"Чисельник": "Карабач К.С.", "Знаменник": "Карабач К.С."}
        },
        "Ботаніка": {
            "Лекція": {"Чисельник": "Меженська Л.О.", "Знаменник": "Меженська Л.О."},
            "Практика": {"Чисельник": "Меженська Л.О.", "Знаменник": "Меженська Л.О."}
        },
        "Філософія": {
            "Лекція": {"Чисельник": "Кичкирук Т.В.", "Знаменник": "Кичкирук Т.В."},
            "Практика": {"Чисельник": "Кичкирук Т.В.", "Знаменник": "Кичкирук Т.В."}
        },
        "Сільськогосподарські машини": {
            "Лекція": {"Чисельник": "Вечера О.М.", "Знаменник": "Вечера О.М."},
            "Практика": {"Чисельник": "Вечера О.М.", "Знаменник": "Вечера О.М."}
        },
        "Агрометеорологія": {
            "Лекція": {"Чисельник": "Скриник О.А.", "Знаменник": "Скриник О.А."},
            "Практика": {"Чисельник": "Завгородня С.В.", "Знаменник": "Завгородня С.В."}
        },
        "Агроекологія": {
            "Лекція": {"Чисельник": "Міняйло А.", "Знаменник": "Міняйло А."},
            "Практика": {"Чисельник": "Сербенюк Г.А.", "Знаменник": "Сербенюк Г.А."}
        },
        "Правова культура": {
            "Лекція": {"Чисельник": "Попова О.В.", "Знаменник": "Попова О.В."},
            "Практика": {"Чисельник": "Панталієнко Т.П.", "Знаменник": "Панталієнко Т.П."}
        },
        "Фізичне виховання": {
            "Лекція": {"Чисельник": "Бербеничук В.Ю.", "Знаменник": "Бербеничук В.Ю."},
            "Практика": {"Чисельник": "Бербеничук В.Ю.", "Знаменник": "Бербеничук В.Ю."}
        }
    }

    # ТУТ ТИ ЗМІНЮЄШ ПОСИЛАННЯ (АНАЛОГІЧНО)
    LINKS = {
        "ґрунтознавство": {
            "Лекція": {"Чисельник": "https://link1", "Знаменник": "https://link1"},
            "Практика": {"Чисельник": "https://link2", "Знаменник": "https://link2"}
        },
        "Ботаніка": {
            "Лекція": {"Чисельник": "https://link3", "Знаменник": "https://link3"},
            "Практика": {"Чисельник": "https://link4", "Знаменник": "https://link4"}
        },
        "Правова культура": {
            "Лекція": {"Чисельник": "https://meet.google.com/tro-apjn-qxa", "Знаменник": "https://meet.google.com/tro-apjn-qxa"},
            "Практика": {"Чисельник": "https://meet.google.com/pqu-mkay-ovk", "Знаменник": "https://meet.google.com/pqu-mkay-ovk"}
        },

        "Філософія": {

            "Лекція": {"Чисельник": "https://us04web.zoom.us/j/71119670230?pwd=U26kO6oupnE0iIjZFQiyIFC0doO7g2.1", "Знаменник": "https://us04web.zoom.us/j/71119670230?pwd=U26kO6oupnE0iIjZFQiyIFC0doO7g2.1"},

            "Практика": {"Чисельник": "https://us04web.zoom.us/j/71119670230?pwd=U26kO6oupnE0iIjZFQiyIFC0doO7g2.1", "Знаменник": "https://us04web.zoom.us/j/71119670230?pwd=U26kO6oupnE0iIjZFQiyIFC0doO7g2.1"}

        },

        "Агрометеорологія": {

            "Лекція": {"Чисельник": "https://nubip-edu-ua.zoom.us/j/9587441507?pwd=VW1GSVR0ejRzRzJ6aWp3OHhjeWphdz09", "Знаменник": "https://nubip-edu-ua.zoom.us/j/9587441507?pwd=VW1GSVR0ejRzRzJ6aWp3OHhjeWphdz09"},

            "Практика": {"Чисельник": "https://meet.google.com/arv-dvtr-mhz", "Знаменник": "https://meet.google.com/arv-dvtr-mhz"}

        },

        "Агроекологія": {

            "Лекція": {"Чисельник": "https://meet.google.com/gbg-yotb-kvx?hs=224", "Знаменник": ""},

            "Практика": {"Чисельник": "https://us05web.zoom.us/j/88065987617?pwd=dHdwK3pOMFNiYTFJZHQwdzI5cE5kdz09", "Знаменник": ""}

        },

        "Сільськогосподарські машини": {

            "Лекція": {"Чисельник": "https://us04web.zoom.us/j/3572859845?pwd=dCbsuQi0zFa4LZFtcQYPP92FrTBcF4.1", "Знаменник": "https://us04web.zoom.us/j/3572859845?pwd=dCbsuQi0zFa4LZFtcQYPP92FrTBcF4.1"},

            "Практика": {"Чисельник": "https://us04web.zoom.us/j/3572859845?pwd=dCbsuQi0zFa4LZFtcQYPP92FrTBcF4.1", "Знаменник": "https://us04web.zoom.us/j/3572859845?pwd=dCbsuQi0zFa4LZFtcQYPP92FrTBcF4.1"}
        }
        # Додай інші за таким самим шаблоном
    }

    day_data = SCHEDULE.get(curr_day, {})
    res_text = f"🌐 **ОНЛАЙН РОЗКЛАД**\n📅 {curr_day} ({week_type})\n────────────────────\n"
    kb = []
    
    # Беремо пари для поточного типу тижня або "Загальне"
    raw_lessons = day_data.get(week_type, day_data.get("Загальне", ""))
    lessons_list = [l.strip() for l in raw_lessons.split('\n') if l.strip()]

    for lesson in lessons_list:
        l_type = "Практика" if "практика" in lesson.lower() else "Лекція"
        # Очищуємо назву від слів "лекція/практика" для красивого виводу
        clean_name = re.sub(r'(?i)\s*(лекція|практика)', '', lesson).strip()
        
        # Пошук предмета в базі викладачів
        found_sub = next((s for s in TEACHERS if s.lower() in clean_name.lower()), None)
        
        if found_sub:
            teacher = TEACHERS[found_sub][l_type].get(week_type, "Не вказано")
            link = LINKS.get(found_sub, {}).get(l_type, {}).get(week_type, "#")
            
            res_text += f"📘 **{clean_name}** ({l_type})\n👨‍🏫 {teacher}\n\n"
            if link != "#": 
                kb.append([InlineKeyboardButton(text=f"🔗 {found_sub} ({l_type[0]}.)", url=link)])
    
    await message.answer(res_text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb) if kb else None, parse_mode="Markdown")

# --- РЕШТА ФУНКЦІЙ ---
def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('CREATE TABLE IF NOT EXISTS homework (subject TEXT PRIMARY KEY, task TEXT)')
    conn.commit()
    conn.close()

@dp.message(Command("start"))
async def start(message: types.Message):
    kb = [[KeyboardButton(text="🏫 Очний розклад"), KeyboardButton(text="🌐 Онлайн заняття")],
          [KeyboardButton(text="📝 Домашнє завдання"), KeyboardButton(text="📅 Який тиждень?")]]
    await message.answer("Бот оновлений! Розклад для 25002б та нова система Лекція/Практика готові. 🚀", 
                         reply_markup=ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True))

@dp.message(F.text == "🏫 Очний розклад")
async def show_offline(message: types.Message):
    week = get_week_type()
    day_idx = datetime.now().weekday()
    days = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"]
    if day_idx > 4: return await message.answer("Вихідний! 😊")
    day_name = days[day_idx]
    day_data = SCHEDULE.get(day_name, {})
    res = f"🏫 **ОЧНИЙ РОЗКЛАД ({week})**\n📅 {day_name}\n\n"
    res += day_data.get(week, day_data.get("Загальне", "Занять немає"))
    await message.answer(res, parse_mode="Markdown")

@dp.message(F.text == "📅 Який тиждень?")
async def check_week(message: types.Message):
    await message.answer(f"Зараз іде: **{get_week_type()}**", parse_mode="Markdown")

async def main():
    init_db()
    await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())


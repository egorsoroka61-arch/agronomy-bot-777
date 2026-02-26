import asyncio
import sqlite3
import logging
import os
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
    return "Знаменник" if week_num % 2 != 0 else "Чисельник"

# --- 3. РОЗКЛАД (АГРО-25001б) ---
# Додано мітки "лекція/практика" для коректної роботи автоматики
SCHEDULE = {
    "Понеділок": {
        "Чисельник": "1. 08:30 — Ботаніка лекція (к.1, ауд. 111)\n2. 10:10 — Ботаніка лекція (к.1, ауд. 111)\n3. 11:50 — Сільськогосподарські машини практика (к.7а, ауд. 102)",
        "Знаменник": "1. 08:30 — Ботаніка практика (к.1, ауд. 111)\n2. 10:10 — Ботаніка практика (к.1, ауд. 111)\n3. 11:50 — ґрунтознавство лекція (к.2, ауд. 40)\n4. 13:30 — ґрунтознавство практика (к.2, ауд. 33)"
    },
    "Вівторок": {
        "Загальне": "2. 10:10 — Правова культура лекція (к.7, ауд. 27а)\n3. 11:50 — Сільськогосподарські машини лекція (к.7а, ауд. 103)\n4. 13:30 — Філософія лекція (к.4, ауд. 57к)"
    },
    "Середа": {
        "Загальне": "2. 10:10 — ґрунтознавство практика (к.2, ауд. 53)\n3. 11:50 — Ботаніка практика (к.2, ауд. 15)\n4. 13:30 — Ботаніка практика (к.2, ауд. 15)"
    },
    "Четвер": {
        "Чисельник": "1. 08:30 — Агрометеорологія лекція (к.4, ауд. 37)\n2. 10:10 — Агроекологія лекція (к.2, ауд. 15)\n3. 11:50 — Правова культура практика (к.2, ауд. 15)",
        "Знаменник": "1. 08:30 — Агрометеорологія практика (к.4, ауд. 37)\n2. 10:10 — Філософія практика (к.2, ауд. 36)\n3. 11:50 — Правова культура практика (к.2, ауд. 36)"
    },
    "П'ятниця": {
        "Чисельник": "2. 10:10 — Сільськогосподарські машини практика (к.11, ауд. 136)\n3. 11:50 — Агрометеорологія практика\n4. 13:30 — Агроекологія практика (к.4, ауд. 74)",
        "Знаменник": "1. 08:30 — Сільськогосподарські машини практика (к.11, ауд. 136)\n2. 10:10 — Сільськогосподарські машини практика (к.11, ауд. 136)\n3. 11:50 — Агрометеорологія практика"
    }
}

# --- 4. ОНЛАЙН РОЗКЛАД, ВИКЛАДАЧІ ТА ПОСИЛАННЯ ---
@dp.message(F.text == "🌐 Онлайн заняття")
async def show_online(message: types.Message):
    week_type = get_week_type()
    curr_day_idx = datetime.now().weekday()
    days = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"]
    curr_day = days[curr_day_idx]
    
    if curr_day_idx > 4: return await message.answer("Вихідний! 😊")

    TEACHERS_DATA = {
        "ґрунтознавство": {
            "Лекція": {"Чисельник": "Забалуєв Віктор Олексійович", "Знаменник": "Забалуєв Віктор Олексійович"},
            "Практика": {"Чисельник": "Карабач Катерина Сергіївна", "Знаменник": "Карабач Катерина Сергіївна"}
        },
        "Ботаніка": {
            "Лекція": {"Чисельник": "Меженська Людмила Олексіївна", "Знаменник": "Меженська Людмила Олексіївна"},
            "Практика": {"Чисельник": "Меженська Людмила Олексіївна", "Знаменник": "Меженська Людмила Олексіївна"}
        },
        "Філософія": {
            "Лекція": {"Чисельник": "Кичкирук Тетяна Василівна", "Знаменник": "Кичкирук Тетяна Василівна"},
            "Практика": {"Чисельник": "Кичкирук Тетяна Василівна", "Знаменник": "Кичкирук Тетяна Василівна"}
        },
        "Сільськогосподарські машини": {
            "Лекція": {"Чисельник": "Вечера Олег Миколайович", "Знаменник": "Вечера Олег Миколайович"},
            "Практика": {"Чисельник": "Вечера Олег Миколайович", "Знаменник": "Вечера Олег Миколайович"}
        },
        "Агрометеорологія": {
            "Лекція": {"Чисельник": "Скриник Олеся Анатаїсівна", "Знаменник": "Скриник Олеся Анатаїсівна"},
            "Практика": {"Чисельник": "Завгородня С.В.", "Знаменник": "Завгородня С.В."}
        },
        "Агроекологія": {
            "Лекція": {"Чисельник": "Міняйло Анатолій", "Знаменник": "Міняйло Анатолій"},
            "Практика": {"Чисельник": "Сербенюк Ганна Анатоліївна", "Знаменник": "Сербенюк Ганна Анатоліївна"}
        },
        "Правова культура": {
            "Лекція": {"Чисельник": "Олена Вікторівна Попова", "Знаменник": "Олена Вікторівна Попова"},
            "Практика": {"Чисельник": "Панталієнко Тарас Петрович", "Знаменник": "Панталієнко Тарас Петрович"}
        }
    }

    LINKS_DATA = {
        "ґрунтознавство": {
            "Лекція": {"Чисельник": "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFI0blFzekZkQmNxOH", "Знаменник": "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFI0blFzekZkQmNxOH"},
            "Практика": {"Чисельник": "", "Знаменник": "https://us04web.zoom.us/j/78495547395?pwd=G7fd6KedJHhcfiSOfYlfW7Ca6l4Vk1.1"}
        },
        "Ботаніка": {
            "Лекція": {"Чисельник": "https://us05web.zoom.us/j/4317764346?pwd=Ylp6M3lhZG9Fd0xoc0RVdEZTME9Idz09", "Знаменник": "https://us05web.zoom.us/j/4317764346?pwd=Ylp6M3lhZG9Fd0xoc0RVdEZTME9Idz09"},
            "Практика": {"Чисельник": "https://us05web.zoom.us/j/4317764346?pwd=Ylp6M3lhZG9Fd0xoc0RVdEZTME9Idz09", "Знаменник": "https://us05web.zoom.us/j/4317764346?pwd=Ylp6M3lhZG9Fd0xoc0RVdEZTME9Idz09"}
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
    }

    day_data = SCHEDULE.get(curr_day, {})
    res_text = f"🌐 **ОНЛАЙН РОЗКЛАД**\n📅 {curr_day} ({week_type})\n────────────────────\n"
    kb = []
    
    lessons = []
    if "Загальне" in day_data: lessons.extend(day_data["Загальне"].split('\n'))
    if week_type in day_data: lessons.extend(day_data[week_type].split('\n'))

    for lesson in lessons:
        clean = lesson.split('(')[0].strip()
        l_type = "Практика" if "практика" in lesson.lower() else "Лекція"
        
        # Пошук предмета
        found_sub = next((s for s in TEACHERS_DATA if s.lower() in clean.lower()), None)
        
        if found_sub:
            teacher = TEACHERS_DATA[found_sub][l_type].get(week_type, "Не вказано")
            link = LINKS_DATA.get(found_sub, {}).get(l_type, {}).get(week_type, "")
            
            res_text += f"📘 **{clean}** ({l_type})\n👨‍🏫 {teacher}\n\n"
            if link: 
                kb.append([InlineKeyboardButton(text=f"🔗 {found_sub} ({l_type[:1]}.)", url=link)])
    
    if not lessons:
        await message.answer("Сьогодні занять немає! Відпочивай. 🌴")
    else:
        await message.answer(res_text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb), parse_mode="Markdown")

# Решта функцій (init_db, start тощо)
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
    await message.answer("Бот запущений! Системи вибору викладачів та посилань активовані. 🚀", 
                         reply_markup=ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True))

@dp.message(F.text == "🏫 Очний розклад")
async def show_offline(message: types.Message):
    week = get_week_type()
    day_idx = datetime.now().weekday()
    days = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"]
    if day_idx > 4: return await message.answer("Вихідний! 😊")
    day_data = SCHEDULE.get(days[day_idx], {})
    res = f"🏫 **ОЧНИЙ РОЗКЛАД ({week})**\n📅 {days[day_idx]}\n\n"
    if "Загальне" in day_data: res += day_data["Загальне"] + "\n"
    if week in day_data: res += day_data[week]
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

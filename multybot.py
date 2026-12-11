from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
@@ -157,12 +158,10 @@
            return

        if not is_bot_active():
            if (
                isinstance(event, types.Message)
                and event.text
                and event.text.split(maxsplit=1)[0].split("@", 1)[0] == "/start"
            ):
                return await handler(event, data)
            if isinstance(event, types.Message) and event.text:
                cmd_word = event.text.split(maxsplit=1)[0].split("@", 1)[0]
                if cmd_word == "/start" or event.text == "🔄 Старт":
                    return await handler(event, data)

            if isinstance(event, types.CallbackQuery):
                await event.answer(
@@ -310,8 +309,10 @@
        [KeyboardButton(text="🔎 Що зараз?"), KeyboardButton(text="📝 Домашнє завдання")],
        [KeyboardButton(text="📢 Повідомити про зміни"), KeyboardButton(text="📅 Який тиждень?")],
    ]
    bottom_row = [KeyboardButton(text="🔄 Старт")]
    if user_id in ADMINS:
        kb.append([KeyboardButton(text="⚙️ Адмінка")])
        bottom_row.append(KeyboardButton(text="⚙️ Адмінка"))
    kb.append(bottom_row)
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)


@@ -343,7 +344,7 @@
        if active
        else "⚠️ Бот тимчасово деактивований.\n\n"
        "Зараз питання приймає адміністратор.\n"
        "Якщо потрібна допомога - звертайтеся особисто до адміністратора."
        "Якщо потрібна допомога - звертайтесь особисто до адміністратора."
    )
    for (user_id,) in users:
        try:
@@ -574,8 +575,9 @@
    return join_lines_safe(lines), InlineKeyboardMarkup(inline_keyboard=kb)


# --- 5. ОСНОВНІ ХЕНДЛЕРИ РОЗКЛАДУ ---
# --- 5. СТАРТ ТА ОСНОВНІ ХЕНДЛЕРИ РОЗКЛАДУ ---
@dp.message(Command("start"))
@dp.message(F.text == "🔄 Старт")
async def start_cmd(message: types.Message, state: FSMContext):
    await state.clear()
    if not can_use_bot(message.from_user.id):
@@ -586,12 +588,38 @@
        )
        return

    welcome_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🚀 Початок роботи", callback_data="begin_work")]
        ]
    )
    await message.answer(
        "Бот оновлений до нового навчального семестру! 🌾",
        reply_markup=build_main_kb(message.from_user.id),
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
@@ -1045,12 +1073,25 @@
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

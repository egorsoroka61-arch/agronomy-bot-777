import sqlite3
from typing import Tuple

DAYS_ORDER = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота"]
VALID_WEEKS = {"Обидва", "Чисельник", "Знаменник"}
VALID_TYPES = {"Лекція", "Практика", "Семінар"}


def export_schedule_template(db_path: str, out_path: str) -> str:
    import openpyxl
    from openpyxl.styles import Font, PatternFill

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Розклад"

    headers = ["Група", "День", "Тиждень", "Пара", "Предмет", "Тип", "Викладач", "Посилання"]
    ws.append(headers)

    header_fill = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
    header_font = Font(bold=True)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(1, col_idx)
        cell.fill = header_fill
        cell.font = header_font

    conn = sqlite3.connect(db_path)
    groups = conn.execute("SELECT group_id, group_name FROM groups ORDER BY group_name").fetchall()
    rows = conn.execute(
        """
        SELECT g.group_name, s.day_name, s.week_type, s.pair_num,
               s.subject, s.lesson_type, s.teacher, s.link
        FROM schedule_items s
        JOIN groups g ON g.group_id = s.group_id
        ORDER BY g.group_name, s.day_name, s.pair_num
        """
    ).fetchall()
    conn.close()

    if rows:
        for r in rows:
            ws.append(list(r))
    elif groups:
        for _, g_name in groups:
            ws.append([g_name, "Понеділок", "Обидва", 1, "Землеробство", "Лекція", "Танчик С.П.", "https://zoom.us/..."])
    else:
        ws.append(["Агро-1", "Понеділок", "Обидва", 1, "Землеробство", "Лекція", "Танчик С.П.", "https://zoom.us/..."])

    widths = [16, 14, 14, 8, 36, 14, 26, 42]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w

    ws_help = wb.create_sheet("Інструкція")
    ws_help.append(["Колонка", "Допустимі значення та правила"])
    ws_help.append(["Група", "Точна назва групи, як при створенні бота (наприклад: Агро-1)"])
    ws_help.append(["День", "Понеділок, Вівторок, Середа, Четвер, П'ятниця, Субота"])
    ws_help.append(["Тиждень", "Обидва (йде щотижня), Чисельник або Знаменник"])
    ws_help.append(["Пара", "Цифра від 1 до 6"])
    ws_help.append(["Тип", "Лекція, Практика або Семінар"])
    ws_help.append(["Посилання", "Можна залишити порожнім - бот підставить збережене раніше посилання для цього викладача"])

    wb.save(out_path)
    return out_path


def import_schedule_excel(db_path: str, file_path: str) -> Tuple[bool, str]:
    import openpyxl

    wb = openpyxl.load_workbook(file_path, data_only=True)
    ws = wb["Розклад"] if "Розклад" in wb.sheetnames else wb.active

    # Роз'єднуємо об'єднані комірки, якщо таблицю копіювали з розкладу деканату
    for merged_range in list(ws.merged_cells.ranges):
        top_val = ws.cell(merged_range.min_row, merged_range.min_col).value
        ws.unmerge_cells(str(merged_range))
        for r in range(merged_range.min_row, merged_range.max_row + 1):
            for c in range(merged_range.min_col, merged_range.max_col + 1):
                ws.cell(r, c).value = top_val

    rows = list(ws.iter_rows(values_only=True))
    if len(rows) < 2:
        return False, "❌ Файл порожній або не містить рядків із парами."

    headers = [str(h).strip() if h is not None else "" for h in rows[0]]
    required = ["Група", "День", "Тиждень", "Пара", "Предмет", "Тип"]
    for req in required:
        if req not in headers:
            return False, f"❌ У таблиці відсутня обов'язкова колонка: {req}"

    idx = {name: headers.index(name) for name in headers if name}

    conn = sqlite3.connect(db_path)
    group_map = {
        name.strip().lower(): gid
        for gid, name in conn.execute("SELECT group_id, group_name FROM groups").fetchall()
    }
    saved_links = {
        (s_key, l_type, t_key): url
        for s_key, l_type, t_key, url in conn.execute(
            "SELECT subject_key, lesson_type, teacher_key, link FROM saved_links"
        ).fetchall()
    }

    parsed_by_group = {}
    errors = []
    restored_links = 0

    for row_num, row in enumerate(rows[1:], start=2):
        if not any(row):
            continue

        raw_group = str(row[idx["Група"]] or "").strip()
        if not raw_group:
            continue

        gid = group_map.get(raw_group.lower())
        if not gid:
            errors.append(f"Рядок {row_num}: групу '{raw_group}' не знайдено серед підключених ботів.")
            continue

        day = str(row[idx["День"]] or "").strip().capitalize()
        if day == "Пятниця":
            day = "П'ятниця"
        if day not in DAYS_ORDER:
            errors.append(f"Рядок {row_num}: некоректний день '{day}'.")
            continue

        week = str(row[idx["Тиждень"]] or "Обидва").strip().capitalize()
        if week not in VALID_WEEKS:
            errors.append(f"Рядок {row_num}: некоректний тиждень '{week}' (має бути Обидва/Чисельник/Знаменник).")
            continue

        try:
            pair_num = int(float(row[idx["Пара"]]))
            if not (1 <= pair_num <= 6):
                raise ValueError
        except (TypeError, ValueError):
            errors.append(f"Рядок {row_num}: некоректний номер пари '{row[idx['Пара']]}'.")
            continue

        subject = str(row[idx["Предмет"]] or "").strip()
        if not subject:
            errors.append(f"Рядок {row_num}: порожня назва предмета.")
            continue

        l_type = str(row[idx["Тип"]] or "Практика").strip().capitalize()
        if l_type not in VALID_TYPES:
            errors.append(f"Рядок {row_num}: некоректний тип '{l_type}' (Лекція/Практика/Семінар).")
            continue

        teacher = "Не вказано"
        if "Викладач" in idx and row[idx["Викладач"]]:
            teacher = str(row[idx["Викладач"]]).strip()

        link = ""
        if "Посилання" in idx and row[idx["Посилання"]]:
            link = str(row[idx["Посилання"]]).strip()

        cache_key = (subject.lower(), l_type, teacher.lower())
        if not link and cache_key in saved_links:
            link = saved_links[cache_key]
            restored_links += 1

        parsed_by_group.setdefault(gid, []).append(
            (gid, day, week, pair_num, subject, l_type, teacher, link)
        )

    if errors:
        conn.close()
        preview = "\n".join(errors[:10])
        more = f"\n...та ще {len(errors) - 10} помилок." if len(errors) > 10 else ""
        return False, f"⚠️ Імпорт скасовано через помилки у файлі:\n\n{preview}{more}"

    if not parsed_by_group:
        conn.close()
        return False, "❌ У таблиці не знайдено жодного валідного рядка розкладу."

    try:
        conn.execute("BEGIN")
        for gid, items in parsed_by_group.items():
            conn.execute("DELETE FROM schedule_items WHERE group_id = ?", (gid,))
            conn.executemany(
                """
                INSERT INTO schedule_items
                (group_id, day_name, week_type, pair_num, subject, lesson_type, teacher, link)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                items,
            )
            for _, _, _, _, subj, lt, teach, url in items:
                if url and "http" in url:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO saved_links (subject_key, lesson_type, teacher_key, link)
                        VALUES (?, ?, ?, ?)
                        """,
                        (subj.lower(), lt, teach.lower(), url),
                    )
        conn.commit()
    except Exception as exc:
        conn.rollback()
        conn.close()
        return False, f"❌ Помилка запису в базу даних: {exc}"

    conn.close()
    total_lessons = sum(len(v) for v in parsed_by_group.values())
    return (
        True,
        f"✅ Розклад успішно оновлено!\n"
        f"• Оновлено груп: {len(parsed_by_group)}\n"
        f"• Завантажено пар: {total_lessons}\n"
        f"• Автоматично підтягнуто збережених посилань: {restored_links}",
    )

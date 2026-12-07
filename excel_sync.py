import os
import re
import sqlite3
from typing import Dict, List, Tuple
import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

HEADERS = ["Група", "День", "Тиждень", "Пара", "Предмет", "Тип", "Викладач", "Посилання"]

VALID_DAYS = {"Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота"}
VALID_WEEKS = {"Обидва", "Чисельник", "Знаменник"}
VALID_TYPES = {"Лекція", "Практика"}

LEGACY_2ND_COURSE_ALIASES = {
    "1 група": "агро25001б",
    "2 група": "агро25002б",
    "3 група": "агро25003б",
    "4 група": "агро25004б",
    "5 група": "агро25005б",
    "6 група": "агро25006б",
}

COURSE_PREFIX_MAP = {
    "1": "26",
    "2": "25",
    "3": "24",
    "4": "23",
}

DEAN_DAY_BLOCKS = [
    ("Понеділок", 7, 20),
    ("Вівторок", 21, 34),
    ("Середа", 35, 48),
    ("Четвер", 49, 62),
    ("П'ятниця", 63, 74),
    ("Субота", 75, 86),
]

KNOWN_TEACHERS = {
    ("Землеробство", "Лекція"): "Танчик Семен Петрович",
    ("Землеробство", "Практика"): "Іванюк М.Ф.",
    ("Фізіологія рослин з основами біохімії", "Лекція"): "Андрій Бабицький",
    ("Фізіологія рослин з основами біохімії", "Практика"): "Несторова Наталія Георгіївна",
    ("Безпека праці і життєдіяльності", "Практика"): "Бондарь Валерія Іванівна",
    ("Грунтознавство з основами геології", "Лекція"): "Забалуєв Віктор Олексійович",
    ("Грунтознавство з основами геології", "Практика"): "Забалуєв В.О.",
    ("Технології тваринництва пасіка", "Практика"): "Викладач кафедри конярства і бджільництва",
    ("Генетика", "Лекція"): "Башкірова Н.В.",
    ("Генетика", "Практика"): "Дмитренко Ю.М.",
    ("Сільськогосподарська ентомологія", "Лекція"): "Пасічник Олена Петрівна",
    ("Сільськогосподарська ентомологія", "Практика"): "Пасічник Лариса Петрівна",
    ("Основи національного спротиву", "Лекція"): "Корнєєв Юрій Валентинович",
}

KNOWN_LINKS = {
    ("Землеробство", "Лекція"): "https://us04web.zoom.us/j/88442918096?pwd=ZkR6VW5rbEUwcXBVVFlXZE93aXBQUT09",
    ("Землеробство", "Практика"): "https://us04web.zoom.us/j/78441875391?pwd=RUJ2RjVoVXlyZFVhNEltOVBjcjRTUT09",
    ("Фізіологія рослин з основами біохімії", "Лекція"): "https://meet.google.com/ogk-spgc-hfc",
    ("Фізіологія рослин з основами біохімії", "Практика"): "https://meet.google.com/gxu-vzxu-ing",
    ("Безпека праці і життєдіяльності", "Практика"): "https://us04web.zoom.us/j/5970256096?pwd=bXhyYVBMcTVOaFA1YXc3Q2J4dTJyZz09",
    ("Грунтознавство з основами геології", "Лекція"): "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFl0blFzekZkQmNxOHVCMDY5UT09",
    ("Грунтознавство з основами геології", "Практика"): "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFl0blFzekZkQmNxOHVCMDY5UT09",
    ("Технології тваринництва пасіка", "Практика"): "https://nubip-edu-ua.zoom.us/j/8127633515?pwd=QTEzRXQ0YWFyalZPUTZJbGlMbTMrdz09&omn=85477024245",
    ("Генетика", "Лекція"): "https://us05web.zoom.us/j/5817763423?pwd=EwPy3tEsBaMag6Sf6h94AACWTv16EY.1",
    ("Генетика", "Практика"): "https://us05web.zoom.us/j/2503982715?pwd=WXlJdU0vdzh4QWZiYXJqTjVZMkxZdz09",
    ("Сільськогосподарська ентомологія", "Лекція"): "https://meet.google.com/boj-ojhk-qhr",
    ("Сільськогосподарська ентомологія", "Практика"): "https://meet.google.com/boj-ojhk-qhr",
    ("Основи національного спротиву", "Лекція"): "https://nubip-edu-ua.zoom.us/j/8220982428?pwd=bmM3bjlvWXgzZFdvZmJCVUVBQlBWUT09",
}


def _normalize_group_key(name: str) -> str:
    low = name.strip().lower()
    if low in LEGACY_2ND_COURSE_ALIASES:
        return LEGACY_2ND_COURSE_ALIASES[low]

    m = re.match(r"^([1-4])\s*курс\s*(\d{1,2})\s*груп[аи]?$", low)
    if m:
        yr = COURSE_PREFIX_MAP[m.group(1)]
        num = int(m.group(2))
        return f"агро{yr}{num:03d}б"

    cleaned = re.sub(r"[\s\-\(\)\._]+", "", low)
    if re.match(r"^\d{5}[бм]", cleaned):
        cleaned = "агро" + cleaned
    return cleaned


def _match_db_group(raw_group_name: str, db_groups: Dict[str, int]):
    target_key = _normalize_group_key(raw_group_name)
    for db_name, gid in db_groups.items():
        if db_name.strip().lower() == raw_group_name.strip().lower():
            return db_name, gid
        if _normalize_group_key(db_name) == target_key:
            return db_name, gid
    return None, None


def _parse_dean_cell(raw_text: str, is_horiz_merged: bool) -> Tuple[str, str, str, str]:
    lines = [ln.strip() for ln in str(raw_text).split("\n") if ln.strip()]
    subj = lines[0]
    room = " ".join(lines[1:]) if len(lines) > 1 else ""

    if subj == "Технології тваринництва" and "пасіка" in room.lower():
        subj = "Технології тваринництва пасіка"
        room = room.replace("пасіка", "").strip()

    if subj in ("Безпека праці і життєдіяльності", "Технології тваринництва пасіка"):
        l_type = "Практика"
    elif subj == "Основи національного спротиву":
        l_type = "Лекція"
    else:
        l_type = "Лекція" if is_horiz_merged else "Практика"

    default_teacher = f"Ауд. {room}" if room else "Не вказано"
    teacher = KNOWN_TEACHERS.get((subj, l_type), default_teacher)
    link = KNOWN_LINKS.get((subj, l_type), "")
    if subj == "Безпека праці і життєдіяльності" and "(01.03)" in room:
        link = "https://us04web.zoom.us/j/78884478787?pwd=btcN5rcwnkcIRjVlHSGEsql9zXhDN3.1"

    return subj, l_type, teacher, link


def export_schedule_template(db_path: str, out_path: str) -> None:
    conn = sqlite3.connect(db_path, timeout=15)
    cur = conn.cursor()
    cur.execute(
        """
        SELECT g.group_name, s.day_name, s.week_type, s.pair_num, s.subject, s.lesson_type, s.teacher, s.link
        FROM schedule_items s
        JOIN groups g ON g.group_id = s.group_id
        ORDER BY g.group_id,
                 CASE s.day_name
                    WHEN 'Понеділок' THEN 1
                    WHEN 'Вівторок' THEN 2
                    WHEN 'Середа' THEN 3
                    WHEN 'Четвер' THEN 4
                    WHEN "П'ятниця" THEN 5
                    WHEN 'Субота' THEN 6
                    ELSE 7
                 END,
                 s.pair_num,
                 s.week_type
        """
    )
    rows = cur.fetchall()
    conn.close()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Розклад"
    ws.append(HEADERS)

    header_fill = PatternFill(start_color="1F3864", end_color="1F3864", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    thin_border = Border(
        left=Side(style="thin", color="D9D9D9"),
        right=Side(style="thin", color="D9D9D9"),
        top=Side(style="thin", color="D9D9D9"),
        bottom=Side(style="thin", color="D9D9D9"),
    )

    for col_idx in range(1, len(HEADERS) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = thin_border
    ws.row_dimensions[1].height = 24

    if rows:
        for r in rows:
            ws.append(list(r))
    else:
        ws.append(["1 група", "Понеділок", "Обидва", 1, "Землеробство", "Практика", "Іванюк М.Ф.", ""])

    widths = [16, 14, 14, 8, 42, 13, 34, 48]
    for idx, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = w

    wb.save(out_path)


def _parse_dean_matrix(ws, db_groups: Dict[str, int]):
    merged_lookup = {}
    for m_range in ws.merged_cells.ranges:
        top_val = ws.cell(m_range.min_row, m_range.min_col).value
        for r in range(m_range.min_row, m_range.max_row + 1):
            for c in range(m_range.min_col, m_range.max_col + 1):
                merged_lookup[(r, c)] = (
                    top_val,
                    m_range.min_row,
                    m_range.max_row,
                    m_range.min_col,
                    m_range.max_col,
                )

    parsed_by_gid: Dict[int, List[Tuple]] = {}
    matched_names: List[str] = []

    for col_idx in range(3, ws.max_column + 1):
        group_header = ws.cell(5, col_idx).value
        if not group_header:
            continue
        db_name, gid = _match_db_group(str(group_header), db_groups)
        if not gid:
            continue

        matched_names.append(f"{db_name} ({group_header})")
        items = []

        for day_name, r_start, r_end in DEAN_DAY_BLOCKS:
            for r in range(r_start, r_end + 1, 2):
                pair_val = ws.cell(r, 2).value
                if not pair_val:
                    continue
                pair_num = int(pair_val)

                m_top = merged_lookup.get((r, col_idx))
                m_bot = merged_lookup.get((r + 1, col_idx))
                val_top = m_top[0] if m_top else ws.cell(r, col_idx).value
                val_bot = m_bot[0] if m_bot else ws.cell(r + 1, col_idx).value
                lec_top = bool(m_top and m_top[4] > m_top[3])
                lec_bot = bool(m_bot and m_bot[4] > m_bot[3])

                if not val_top and not val_bot:
                    continue

                if val_top == val_bot and lec_top == lec_bot:
                    subj, l_type, teacher, link = _parse_dean_cell(val_top, lec_top)
                    items.append((gid, day_name, "Обидва", pair_num, subj, l_type, teacher, link))
                else:
                    if val_top:
                        subj, l_type, teacher, link = _parse_dean_cell(val_top, lec_top)
                        items.append((gid, day_name, "Чисельник", pair_num, subj, l_type, teacher, link))
                    if val_bot:
                        subj, l_type, teacher, link = _parse_dean_cell(val_bot, lec_bot)
                        items.append((gid, day_name, "Знаменник", pair_num, subj, l_type, teacher, link))

        parsed_by_gid[gid] = items

    return parsed_by_gid, matched_names


def import_schedule_excel(db_path: str, file_path: str) -> Tuple[bool, str]:
    try:
        wb = openpyxl.load_workbook(file_path, data_only=True)
    except Exception as exc:
        return False, f"Не вдалося відкрити Excel-файл: {exc}"

    conn = sqlite3.connect(db_path, timeout=15)
    cur = conn.cursor()
    cur.execute("SELECT group_id, group_name FROM groups")
    db_groups = {name.strip(): gid for gid, name in cur.fetchall()}

    parsed_by_gid: Dict[int, List[Tuple]] = {}
    errors: List[str] = []
    source_note = ""

    if "Лист2" in wb.sheetnames and str(wb["Лист2"].cell(5, 1).value or "").strip() == "Номер групи":
        parsed_by_gid, matched_names = _parse_dean_matrix(wb["Лист2"], db_groups)
        if not parsed_by_gid:
            conn.close()
            return False, (
                "Файл деканату розпізнано, але жодна з підключених груп не збіглася.\n"
                f"Групи у боті: {', '.join(db_groups.keys())}"
            )
        source_note = f"шахматка деканату ({', '.join(matched_names)})"
    else:
        ws = wb["Розклад"] if "Розклад" in wb.sheetnames else wb.active
        for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            if not row or all(cell is None or str(cell).strip() == "" for cell in row):
                continue

            padded = list(row[:8]) + [None] * max(0, 8 - len(row))
            g_name, day_name, week_type, pair_num, subject, lesson_type, teacher, link = padded

            g_name = str(g_name or "").strip()
            day_name = str(day_name or "").strip().capitalize()
            if day_name == "Пятниця":
                day_name = "П'ятниця"
            week_type = str(week_type or "Обидва").strip().capitalize()
            subject = str(subject or "").strip()
            lesson_type = str(lesson_type or "Лекція").strip().capitalize()
            teacher = str(teacher or "Не вказано").strip()
            link = str(link or "").strip()

            _, gid = _match_db_group(g_name, db_groups)
            if not gid:
                errors.append(f"Рядок {row_idx}: невідома група '{g_name}'")
                continue
            if day_name not in VALID_DAYS:
                errors.append(f"Рядок {row_idx}: некоректний день '{day_name}'")
                continue
            if week_type not in VALID_WEEKS:
                errors.append(f"Рядок {row_idx}: некоректний тиждень '{week_type}'")
                continue
            try:
                pair_int = int(pair_num)
                if not (1 <= pair_int <= 8):
                    raise ValueError
            except Exception:
                errors.append(f"Рядок {row_idx}: некоректний номер пари '{pair_num}'")
                continue
            if not subject:
                errors.append(f"Рядок {row_idx}: порожня назва предмета")
                continue
            if lesson_type not in VALID_TYPES:
                lesson_type = "Лекція"

            parsed_by_gid.setdefault(gid, []).append(
                (gid, day_name, week_type, pair_int, subject, lesson_type, teacher, link)
            )
        source_note = "таблиця Excel"

    if errors:
        conn.close()
        preview = "\n".join(errors[:10])
        more = f"\n...та ще {len(errors) - 10} помилок" if len(errors) > 10 else ""
        return False, f"Імпорт скасовано через помилки:\n{preview}{more}"

    if not parsed_by_gid:
        conn.close()
        return False, "У файлі не знайдено жодного рядка з розкладом."

    total_inserted = 0
    for gid, items in parsed_by_gid.items():
        prev_meta: Dict[Tuple[str, str], Tuple[str, str]] = {}
        for p_subj, p_lt, p_teach, p_link in cur.execute(
            "SELECT subject, lesson_type, teacher, link FROM schedule_items WHERE group_id = ?",
            (gid,),
        ).fetchall():
            key = (p_subj.lower(), p_lt)
            old_t, old_l = prev_meta.get(key, ("", ""))
            best_t = p_teach if (p_teach and not p_teach.startswith("Ауд.") and p_teach != "Не вказано") else old_t
            best_l = p_link or old_l
            prev_meta[key] = (best_t, best_l)

        cur.execute("DELETE FROM schedule_items WHERE group_id = ?", (gid,))
        for item in items:
            _, day_name, week_type, pair_int, subject, lesson_type, teacher, link = item
            old_t, old_l = prev_meta.get((subject.lower(), lesson_type), ("", ""))

            final_teacher = teacher
            if (not teacher or teacher.startswith("Ауд.") or teacher == "Не вказано") and old_t:
                final_teacher = old_t

            final_link = link or old_l
            if not final_link:
                cur.execute(
                    "SELECT link FROM saved_links WHERE subject_key = ? AND lesson_type = ?",
                    (subject.lower(), lesson_type),
                )
                saved = cur.fetchone()
                if saved:
                    final_link = saved[0]

            cur.execute(
                """
                INSERT INTO schedule_items (group_id, day_name, week_type, pair_num, subject, lesson_type, teacher, link)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (gid, day_name, week_type, pair_int, subject, lesson_type, final_teacher, final_link),
            )
            if final_link:
                cur.execute(
                    """
                    INSERT OR REPLACE INTO saved_links (subject_key, lesson_type, teacher_key, link)
                    VALUES (?, ?, ?, ?)
                    """,
                    (subject.lower(), lesson_type, final_teacher.lower(), final_link),
                )
            total_inserted += 1

    conn.commit()
    conn.close()
    return True, f"Оновлено {total_inserted} пар для {len(parsed_by_gid)} груп(и) ({source_note})."

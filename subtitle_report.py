from __future__ import annotations

import os
import tempfile
import textwrap
from collections import Counter
from datetime import datetime
from pathlib import Path

from subtitle_core import APPROXIMATE_RELEASE, NO, UNKNOWN, YES, Record


def export_report(destination: Path, root: Path, records: list[Record], finished: bool) -> None:
    # Import here so scanning and downloads are also usable without the Excel dependency.
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    def put(row: int, column: int, value):
        cell = sheet.cell(row, column)
        if isinstance(value, str):
            cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)[:32767]
            cell.data_type = "s"
        else:
            cell.value = value
        return cell

    def fill(color: str):
        return PatternFill("solid", fgColor=color)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "وضعیت زیرنویس"
    sheet.sheet_view.rightToLeft = True
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "D8"
    sheet.column_dimensions["A"].width = 2
    header = ("فایل ویدئو", "پوشهٔ نسبی", "عنوان", "نوع", "سال", "قسمت",
              "هر زیرنویس", "زیرنویس فارسی", "فایل کنار ویدئو", "زبان ترک‌های داخلی",
              "نتیجه", "دلیل دریافت‌نشدن", "منبع دانلود", "تطابق نسخه", "SubSource", "SubDL", "Subf2m",
              "وضعیت بررسی ترک داخلی")
    last_column = len(header) + 1
    for row in (2, 3, 5):
        sheet.merge_cells(start_row=row, start_column=2, end_row=row, end_column=last_column)
    title = put(2, 2, "وضعیت زیرنویس فیلم‌ها و سریال‌ها")
    title.font = Font(name="Tahoma", size=14, bold=True, color="13253B")
    title.alignment = Alignment(horizontal="right", vertical="center")
    sheet.row_dimensions[2].height = 28
    for col in range(2, last_column + 1):
        sheet.cell(2, col).border = Border(bottom=Side(style="thin", color="86A3BF"))
    captured = datetime.now().astimezone().strftime("%Y-%m-%d  %H:%M %z")
    put(3, 2, f"مسیر اسکن   {root}     زمان گزارش   {captured}").alignment = Alignment(horizontal="right")
    counts = Counter(record.persian_status for record in records)
    completeness = "" if finished else "    |    اجرای متوقف‌شده؛ فهرست ممکن است کامل نباشد"
    summary = put(5, 2, f"کل ویدئوها   {len(records)}    |    فارسی دارد   {counts[YES]}    |    "
                        f"فارسی ندارد   {counts[NO]}    |    نامشخص   {counts[UNKNOWN]}{completeness}")
    summary.fill = fill("E6F1FB")
    summary.font = Font(name="Tahoma", size=10, bold=True, color="13253B")
    summary.alignment = Alignment(horizontal="right", vertical="center")
    sheet.row_dimensions[5].height = 24
    widths = (58, 35, 29, 12, 10, 14, 15, 17, 48, 23, 24, 58, 16, 23, 31, 31, 31, 40)
    for column, (value, width) in enumerate(zip(header, widths), 2):
        cell = put(7, column, value)
        cell.font = Font(name="Tahoma", size=10, color="FFFFFF", bold=True)
        cell.fill = fill("243E59")
        cell.alignment = Alignment(horizontal="right", vertical="center")
        sheet.column_dimensions[get_column_letter(column)].width = width
    sheet.row_dimensions[7].height = 24
    status_styles = {YES: ("DCF4EB", "12604A"), NO: ("FBE6E5", "962F31"), UNKNOWN: ("FFF0CF", "785410")}
    for row, record in enumerate(records, 8):
        media = record.media
        tracks = "، ".join(record.embedded) if record.embedded else ("ندارد" if record.embedded == [] else UNKNOWN)
        result = record.result or ("از قبل فارسی دارد" if record.has_persian else "فقط اسکن محلی")
        values = (media.path.name, str(media.path.parent.relative_to(root)), media.title,
                  "سریال" if media.episode is not None else "فیلم", media.year, media.episode_code,
                  record.any_status, record.persian_status, "\n".join(path.name for path, _ in record.external),
                  tracks, result, record.download_reason, record.source,
                  APPROXIMATE_RELEASE if record.approximate_release else "", record.sites.get("SubSource", ""),
                  record.sites.get("SubDL", ""), record.sites.get("Subf2m", ""), record.error)
        reason_lines = sum(len(textwrap.wrap(line, width=48)) for line in record.download_reason.splitlines())
        sheet.row_dimensions[row].height = max(31, min(210, 15 * max(len(record.external), reason_lines)))
        for column, value in enumerate(values, 2):
            cell = put(row, column, value)
            cell.fill = fill("F1F5F9" if row % 2 else "FFFFFF")
            cell.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True,
                                       readingOrder=1 if column in {2, 3, 4, 7, 10, 11} else 0)
            cell.font = Font(name="Tahoma", size=10, color="1C2F45")
            if column in {8, 9}:
                background, foreground = status_styles[value]
                cell.fill = fill(background)
                cell.font = Font(name="Tahoma", size=10, bold=True, color=foreground)
    sheet.auto_filter.ref = f"B7:{get_column_letter(last_column)}{max(7, len(records) + 7)}"

    # Keep an existing report intact if generation fails or Excel has it open.
    with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".xlsx", delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        workbook.save(temporary_path)
        os.replace(temporary_path, destination)
    finally:
        workbook.close()
        temporary_path.unlink(missing_ok=True)

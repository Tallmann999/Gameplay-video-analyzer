from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import quote, unquote, urlsplit

from video import seconds

SECTIONS = (
    "Границы записи и хуки", "Концепт и игровой цикл", "Комментарии и кадры",
    "Баланс и монетизация", "Магазины, товары и предметы", "Интерфейс и путь игрока",
    "Уровень и палитра", "События и логика", "Первое впечатление от игры",
    "Интерес внутри сессии", "Возврат и проверка прототипом",
    "Один приём для мастерской", "Данные для проверки",
)
TABLES = (
    "balance", "monetization", "shops", "items", "ui", "level", "palette", "events", "mechanics",
)
EVIDENCE_PATTERN = re.compile(r"\bE\d{3,}\b")
LINK_PATTERN = re.compile(r"(!?)\[([^\]\n]+)\]\((?:<([^>\n]+)>|([^\s)\n]+))\)")
SCOPE_GAP = re.compile(r"\b(не видно|не показан[аоы]?|неизвестно|недостаточно данных|не установлено)\b", re.I)


def local(root: Path, relative: str) -> Path:
    path = (root / unquote(relative)).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"Ссылка выходит за папку результата: {relative}")
    return path


def require_file(root: Path, relative: str) -> Path:
    path = local(root, relative)
    if not path.is_file():
        raise ValueError(f"Файл отсутствует: {relative}")
    return path


def table(root: Path, name: str, required: tuple[str, ...]) -> list[dict]:
    with require_file(root, name).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not set(required).issubset(reader.fieldnames or []):
            raise ValueError(f"{name}: обязательные колонки {', '.join(required)}.")
        rows = list(reader)
        if any(None in row or None in row.values() for row in rows):
            raise ValueError(f"{name}: длина строки отличается от числа колонок.")
        return rows


def summary(root: Path) -> tuple[str, dict]:
    manifest = json.loads(require_file(root, "manifest.json").read_text(encoding="utf-8"))
    report = require_file(root, "report.md").read_text(encoding="utf-8-sig")
    evidence = table(root, "evidence.csv", ("id", "start", "end", "frame", "kind", "statement"))
    refs = {}
    for entry in evidence:
        code = entry["id"]
        begin = seconds(entry["start"])
        end = seconds(entry["end"] or entry["start"])
        if not EVIDENCE_PATTERN.fullmatch(code) or code in refs or not entry["statement"].strip():
            raise ValueError(f"Неверная или повторная запись evidence.csv: {code}")
        if not 0 <= begin <= end <= manifest["duration"] + 0.001:
            raise ValueError(f"{code}: таймкод за пределами записи.")
        if entry["kind"] not in ("screen", "voice", "calculation", "inference"):
            raise ValueError(f"{code}: неизвестный тип свидетельства.")
        if entry["kind"] == "screen" and not entry["frame"]:
            raise ValueError(f"{code}: экранное свидетельство требует кадр.")
        if entry["kind"] == "voice" and not manifest.get("transcript", {}).get("file"):
            raise ValueError(f"{code}: голос отмечен без файла расшифровки.")
        if entry["frame"]:
            frame = manifest["frames"].get(entry["frame"])
            if not frame:
                raise ValueError(f"{code}: кадр отсутствует в manifest.json.")
            require_file(root, frame["file"])
            if not begin - .001 <= frame["requested_seconds"] <= end + .001:
                raise ValueError(f"{code}: таймкод кадра не входит в заявленный диапазон.")
        refs[code] = entry
    refs_in_report = set(EVIDENCE_PATTERN.findall(report))
    if not refs or not refs_in_report or refs_in_report - refs.keys():
        raise ValueError(f"Сверьте ссылки в отчёте: {sorted(refs_in_report - refs.keys())}.")
    headings = {m.group(1).strip() for m in re.finditer(r"^## (.+)$", report, re.M)}
    if set(SECTIONS) - headings:
        raise ValueError(f"Отсутствуют разделы: {', '.join(s for s in SECTIONS if s not in headings)}.")
    question = re.compile(r"^### (\d+)\. .+\n([\s\S]*?)(?=^#{1,3} |\Z)", re.M)
    blocks = question.findall(report)
    if [int(number) for number, _ in blocks] != list(range(1, 16)):
        raise ValueError("Отчёт должен содержать вопросы 1–15 по порядку, без дублей.")
    for number, body in blocks:
        if not (EVIDENCE_PATTERN.search(body) or SCOPE_GAP.search(body)):
            raise ValueError(f"Вопрос {number}: добавьте свидетельство или объясните пробел.")
    require_file(root, "level.png")
    require_file(root, "hud.png")
    require_file(root, "palette.png")
    for embedded, _, angle, plain in LINK_PATTERN.findall(report):
        target = urlsplit(angle or plain)
        if target.scheme or target.netloc or not target.path:
            if embedded:
                raise ValueError("Изображения в отчёте должны лежать рядом с отчётом.")
            continue
        require_file(root, target.path)
    coverage = table(root, "coverage.csv", ("segment", "status", "notes"))
    if [row["segment"] for row in coverage] != [p["id"] for p in manifest["segments"]]:
        raise ValueError("coverage.csv должен покрывать все окна manifest.json по порядку.")
    for row in coverage:
        if row["status"] not in ("reviewed", "partial", "gap") or not row["notes"].strip():
            raise ValueError(f"{row['segment']}: укажите статус покрытия и основание.")
    for name in TABLES:
        for i, row in enumerate(table(root, f"tables/{name}.csv", ("status", "evidence")), 2):
            used = set(EVIDENCE_PATTERN.findall(row["evidence"]))
            if used - refs.keys() or (not used and row["status"] != "unknown"):
                raise ValueError(f"{name}.csv, строка {i}: ссылка или статус unknown обязательны.")
    return report, refs


def add_link(paragraph, label: str, target: str) -> None:
    from docx.opc.constants import RELATIONSHIP_TYPE
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    xml = OxmlElement("w:hyperlink")
    xml.set(qn("r:id"), paragraph.part.relate_to(target, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
    run = OxmlElement("w:r")
    props = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "1E527A")
    props.append(color)
    run.append(props)
    text = OxmlElement("w:t")
    text.set(qn("xml:space"), "preserve")
    text.text = label
    run.append(text)
    xml.append(run)
    paragraph._p.append(xml)


def render_inline(paragraph, value: str, refs: dict) -> None:
    pattern = re.compile(r"\*\*([^*]+)\*\*|"+LINK_PATTERN.pattern+r"|\b(E\d{3,})\b")
    offset = 0
    for m in pattern.finditer(value):
        paragraph.add_run(value[offset:m.start()])
        if m[1]:
            paragraph.add_run(m[1]).bold = True
        elif m[3]:
            target = m[4] or m[5]
            parsed = urlsplit(target)
            if parsed.scheme and parsed.scheme not in ("https", "http"):
                paragraph.add_run(m[3])
            else:
                add_link(paragraph, m[3], quote(unquote(target), safe=":/?#&=%@") if not parsed.scheme else target)
        elif m[6] in refs and refs[m[6]]["frame"]:
            frame = refs[m[6]]["frame"]
            add_link(paragraph, m[6], f"keyframes/{frame}.png")
        else:
            paragraph.add_run(m[0])
        offset = m.end()
    paragraph.add_run(value[offset:])


def table_fields(line: str) -> list[str]:
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def build_word(root: Path, report: str, refs: dict) -> None:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.shared import Cm, Pt

    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin = section.right_margin = Cm(2.2)
    section.top_margin = section.bottom_margin = Cm(1.95)
    for name, size in (("Normal", 11), ("Title", 19), ("Heading 1", 15),
                       ("Heading 2", 12), ("List Bullet", 11), ("Caption", 10)):
        style = doc.styles[name]
        style.font.name = "Arial"
        style.font.size = Pt(size)
        style.paragraph_format.space_after = Pt(6)
    lines = report.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        index += 1
        if not line:
            continue
        if line.startswith("|") and index < len(lines) and re.fullmatch(r"[|:\- ]+", lines[index]):
            headers = table_fields(line)
            word_table = doc.add_table(rows=1, cols=len(headers))
            word_table.style = "Light Shading Accent 1"
            word_table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
            for cell, label in zip(word_table.rows[0].cells, headers):
                render_inline(cell.paragraphs[0], label, refs)
            index += 1
            while index < len(lines) and lines[index].startswith("|"):
                values = table_fields(lines[index])
                if len(values) != len(headers):
                    raise ValueError(f"Неровная строка Markdown-таблицы в report.md: {lines[index]}")
                for cell, value in zip(word_table.add_row().cells, values):
                    render_inline(cell.paragraphs[0], value, refs)
                index += 1
            continue
        match = LINK_PATTERN.fullmatch(line)
        title = re.match(r"^(#{1,3}) (.+)$", line)
        if match and match[1]:
            path = require_file(root, urlsplit(match[3] or match[4]).path)
            from PIL import Image
            with Image.open(path) as visual:
                width, height = visual.size
            doc.add_picture(str(path), width=Cm(min(16.6, 18.0 * width / height)))
            doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
            doc.add_paragraph(match[2], style="Caption")
        elif title:
            style = ["Title", "Heading 1", "Heading 2"][len(title[1]) - 1]
            render_inline(doc.add_paragraph(style=style), title[2], refs)
        elif line.startswith("- "):
            render_inline(doc.add_paragraph(style="List Bullet"), line[2:], refs)
        else:
            render_inline(doc.add_paragraph(), line, refs)
    doc.save(root / "report.docx")


def main() -> int:
    parser = argparse.ArgumentParser(description="Сверка доказательств и сборка Word-отчёта.")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()
    root = args.out.resolve()
    try:
        if not args.validate_only:
            manifest = json.loads(require_file(root, "manifest.json").read_text(encoding="utf-8"))
            entries = table(root, "evidence.csv", ("frame",))
            for frame in sorted({e["frame"] for e in entries if e["frame"]}):
                if not re.fullmatch(r"F\d{9,}", frame) or frame not in manifest["frames"]:
                    raise ValueError(f"Неверный кадр: {frame}")
                source = require_file(root, manifest["frames"][frame]["file"])
                dest = root / "keyframes" / (frame + ".png")
                dest.parent.mkdir(exist_ok=True)
                shutil.copyfile(source, dest)
        report, refs = summary(root)
        if not args.validate_only:
            build_word(root, report, refs)
        print(f"Проверено свидетельств: {len(refs)}. Вопросы 1–15 присутствуют.")
    except (ValueError, KeyError, OSError, ImportError) as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

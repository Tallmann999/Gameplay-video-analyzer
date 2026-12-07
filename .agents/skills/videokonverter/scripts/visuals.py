from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import statistics
import sys
import textwrap

from PIL import Image, ImageColor, ImageDraw, ImageFont


def font(size: int, bold: bool = False):
    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    fonts = [
        os.environ.get("VIDEO_FONT"),
        str(windows / ("arialbd.ttf" if bold else "arial.ttf")),
        "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ]
    for name in filter(None, fonts):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    raise ValueError("Шрифт с кириллицей не найден. Укажите VIDEO_FONT, путь к .ttf.")


def caption(draw, y: int, text: str, width: int = 92) -> None:
    draw.multiline_text((48, y), "\n".join(textwrap.wrap(text, width)), fill="#405565", font=font(18), spacing=5)


def checked_box(raw, bounds) -> tuple[float, float, float, float]:
    if len(raw) != 4:
        raise ValueError("bbox ожидает [x, y, ширина, высота].")
    x, y, w, h = map(float, raw)
    x0, y0, x1, y1 = bounds
    if w <= 0 or h <= 0 or x < x0 or y < y0 or x+w > x1 or y+h > y1:
        raise ValueError(f"{raw} выходит за границы {bounds}.")
    return x, y, x + w, y + h


def draw_palette(canvas, draw, spec: dict, base: Path) -> None:
    entries = spec["swatches"]
    if len(entries) > 15:
        raise ValueError("Для одного листа палитры используйте до 15 цветов.")
    width = canvas.width
    for i, row in enumerate(entries):
        x = 48 + (i % 3) * ((width - 72) // 3)
        y = 172 + (i // 3) * 112
        color = row.get("hex")
        if "frame_file" in row:
            frame = (base / row["frame_file"]).resolve()
            if not frame.is_relative_to(base):
                raise ValueError("Файл кадра должен находиться рядом со спецификацией.")
            color = median_color(frame, row["x"], row["y"], row.get("radius", 4))["hex"]
        ImageColor.getrgb(color)
        draw.rounded_rectangle((x, y, x + 64, y + 66), radius=8, fill=color, outline="#344b5c")
        label = f"{row['label']}\n{color.upper()}\n{row['evidence']}"
        draw.multiline_text((x + 78, y + 3), label, font=font(15), fill="#1f3444", spacing=3)


def map_content(draw, spec: dict, bounds: tuple) -> None:
    nodes = {}
    for item in spec["nodes"]:
        if item["id"] in nodes:
            raise ValueError(f"Дублируется узел {item['id']}.")
        nodes[item["id"]] = (checked_box(item["bbox"], bounds), item)
    edge_labels = []
    for edge in spec["edges"]:
        box1 = nodes[edge["from"]][0]
        box2 = nodes[edge["to"]][0]
        start = ((box1[0]+box1[2])/2, (box1[1]+box1[3])/2)
        finish = ((box2[0]+box2[2])/2, (box2[1]+box2[3])/2)
        draw.line((*start, *finish), fill="#688391", width=4)
        label = edge.get("label") or ""
        if edge.get("evidence"):
            label = f"{label} {edge['evidence']}".strip()
        x, y = ((a + b) / 2 for a, b in zip(start, finish))
        if label:
            horizontally_aligned = abs(start[0] - finish[0]) >= abs(start[1] - finish[1])
            if horizontally_aligned:
                y = min(box1[1], box2[1]) - 22
            x, y = edge.get("label_at", [x, y])
            edge_labels.append((x, y, label))
    for box, item in nodes.values():
        draw.rounded_rectangle(box, radius=12, fill="#e4eef2", outline="#688391", width=2)
        center_x = (box[0] + box[2]) / 2
        lines = textwrap.wrap(item["label"], max(8, int((box[2] - box[0]) / 12)))
        if item.get("evidence"):
            lines.append(item["evidence"])
        label = "\n".join(lines)
        face = font(17)
        left, top, right, _ = draw.multiline_textbbox((0, 0), label, font=face, spacing=3)
        draw.multiline_text((center_x - (left + right) / 2, box[1] + 12 - top), label,
                            align="center", fill="#173648", font=face, spacing=3)
    for x, y, label in edge_labels:
        draw.text((x, y), label, anchor="mt", fill="#405565", font=font(15), stroke_width=3,
                  stroke_fill="#f6f9fa")


def hud_content(canvas, draw, spec: dict, bounds: tuple, base: Path) -> None:
    from PIL import ImageOps

    raster = spec.get("frame_file")
    x0, y0, x1, y1 = bounds
    if raster:
        picture = (base / raster).resolve()
        if not picture.is_relative_to(base):
            raise ValueError("Файл кадра должен находиться рядом со спецификацией.")
        with Image.open(picture) as source:
            thumb = ImageOps.contain(source.convert("RGB"), (x1-x0, y1-y0))
        x0 += (x1 - x0 - thumb.width) // 2
        y0 += (y1 - y0 - thumb.height) // 2
        canvas.paste(thumb, (x0, y0))
        x1, y1 = x0+thumb.width, y0+thumb.height
    else:
        draw.rounded_rectangle((x0, y0, x1, y1), fill="#222e3a", radius=10)
    for item in spec["regions"]:
        x, y, w, h = item["bbox"]
        checked_box(item["bbox"], (0,0,1.00001,1.00001))
        box = (x0+x*(x1-x0), y0+y*(y1-y0), x0+(x+w)*(x1-x0), y0+(y+h)*(y1-y0))
        draw.rectangle(box, outline="#ffd44f", width=4)
        text = f"{item['label']} {item.get('evidence', '')}".strip()
        face = font(17)
        tag_width = draw.textlength(text, font=face) + 10
        tag_x = max(x0, min(box[0], x1 - tag_width))
        tag_y = box[1] - 25 if box[1] - 25 >= bounds[1] - 13 else box[3] + 1
        draw.rectangle((tag_x, tag_y, tag_x + tag_width, tag_y + 24), fill="#263544")
        draw.text((tag_x + 5, tag_y + 1), text, fill="white", font=face)


def make_diagram(spec_path: Path, output: Path) -> None:
    spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    kind = spec["kind"]
    if kind not in ("map", "hud", "palette"):
        raise ValueError(f"Неизвестный тип схемы: {kind}")
    height = max(300, 180 + ((len(spec.get("swatches", [])) + 2) // 3) * 112) if kind == "palette" else 790
    image = Image.new("RGB", (1320, height), "#f6f9fa")
    draw = ImageDraw.Draw(image)
    draw.text((48, 34), spec["title"], font=font(36, bold=True), fill="#163746")
    caption(draw, 100, spec["note"])
    bounds = (52, 164, 1268, 738)
    if kind == "map":
        map_content(draw, spec, bounds)
    elif kind == "hud":
        hud_content(image, draw, spec, bounds, spec_path.parent.resolve())
    else:
        draw_palette(image, draw, spec, spec_path.parent.resolve())
    image.save(output, format="PNG")


def median_color(path: Path, x: int, y: int, radius: int) -> dict:
    if radius < 0:
        raise ValueError("Радиус образца должен быть неотрицательным.")
    with Image.open(path) as src:
        image = src.convert("RGB")
        area = (x-radius, y-radius, x+radius+1, y+radius+1)
        if area[0] < 0 or area[1] < 0 or area[2] > image.width or area[3] > image.height:
            raise ValueError("Область образца выходит за границу изображения.")
        channels = image.crop(area).split()
        rgb = tuple(round(statistics.median(channel.getdata())) for channel in channels)
    return {"xy": [x,y], "radius": radius, "rgb": rgb, "hex": "#{:02X}{:02X}{:02X}".format(*rgb)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Схемы уровня, HUD и измерение палитры.")
    commands = parser.add_subparsers(dest="action", required=True)
    diagram = commands.add_parser("draw")
    diagram.add_argument("spec", type=Path)
    diagram.add_argument("output", type=Path)
    sample = commands.add_parser("color")
    sample.add_argument("image", type=Path)
    sample.add_argument("x", type=int)
    sample.add_argument("y", type=int)
    sample.add_argument("--radius", default=4, type=int)
    args = parser.parse_args()
    try:
        if args.action == "draw":
            make_diagram(args.spec, args.output)
        else:
            print(json.dumps(median_color(args.image, args.x, args.y, args.radius)))
    except (ValueError, KeyError, TypeError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

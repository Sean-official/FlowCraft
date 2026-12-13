"""Render a chart from bounded category data supplied by the host."""
from decimal import Decimal
import json
import os
from pathlib import Path
import sys

from PIL import Image, ImageDraw, ImageFont


PIE_COLORS = ('#185d55', '#347caa', '#a55327', '#8b578a', '#78742b', '#99394c',
              '#5a608c', '#56676e', '#79533d', '#286e86', '#7b7e43', '#675444')
MAX_PIE_HEIGHT = 4096


def chart_font(size):
    fonts = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'Fonts'
    for path in (fonts/'msyh.ttc', fonts/'segoeui.ttf',
                 Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'), 'DejaVuSans.ttf'):
        try:
            return ImageFont.truetype(str(path), size=size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def label_lines(text, font, available):
    lines, line = [], ''
    for character in text:
        if character == '\n' or line and font.getlength(line + character) > available:
            lines.append(line)
            line = ''
        if character != '\n':
            line += character
    return [*lines, line]


def pie_image(title, rows):
    font, heading = chart_font(22), chart_font(30)
    title_lines = label_lines(title, heading, 880)
    entries = [(label_lines(label, font, 460), value, Decimal(value)) for label, value in rows]
    total = sum(number for _, _, number in entries)
    top = 30 + 39 * len(title_lines)
    legend_height = sum(20 + 28 * (len(lines) + 1) for lines, _, _ in entries)
    height = top + max(344, legend_height) + 25
    if height > MAX_PIE_HEIGHT:
        raise ValueError('The chart is too tall')
    image = Image.new('RGB', (960, height), 'white')
    draw = ImageDraw.Draw(image)
    ink = '#20313b'
    for index, line in enumerate(title_lines):
        draw.text((32, 16 + 39 * index), line, fill=ink, font=heading)
    bounds = (36, top + 10, 358, top + 332)
    angle = Decimal(-90)
    y = top + 10
    for (lines, value, number), color in zip(entries, PIE_COLORS):
        share = number / total
        end = angle + share * 360
        if number == total:
            draw.ellipse(bounds, fill=color)
        elif end > angle:
            draw.pieslice(bounds, float(angle), float(end), fill=color, outline='white', width=2)
        angle = end
        draw.rounded_rectangle((401, y + 3, 422, y + 24), radius=4, fill=color)
        for line in lines:
            draw.text((436, y), line, fill=ink, font=font)
            y += 28
        percentage = f'{share:.1%}'.replace('.0%', '%')
        draw.text((436, y), f'{value} · {percentage}', fill=ink, font=font)
        y += 48
    return image


if __name__ == '__main__':
    data = json.loads(sys.stdin.buffer.read(16 * 1024 + 1))
    try:
        image = pie_image(data['title'], data['rows'])
    except ValueError:
        raise SystemExit(2) from None
    image.save(sys.stdout.buffer, format='PNG')

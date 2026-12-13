"""Draw charts from verified scalar tables."""
from decimal import Decimal, InvalidOperation
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryFile
from time import monotonic

from PIL import Image, ImageDraw

from flowcraft.artifacts.chart_renderer import MAX_PIE_HEIGHT, PIE_COLORS, chart_font, label_lines
from flowcraft.artifacts.data_transform import read_data_table
from flowcraft.artifacts.tables import resolve_column
from flowcraft.execution.file_policy import Denied, Unsupported
from flowcraft.execution.process_environment import helper_environment


def _chart_rows(suffix, raw, args, check, row_limit):
    table = read_data_table(suffix, raw, args.get('record_mapping'), require_cached_values=True)
    label_name = resolve_column(table.columns, args['label_column'])
    value_name = resolve_column(table.columns, args['value_column'])
    if label_name == value_name or not 1 <= len(table.rows) <= row_limit:
        raise Denied(f'Choose separate chart columns and one to {row_limit} rows; filter or group a larger table first')
    label_index, value_index = table.columns.index(label_name), table.columns.index(value_name)
    rows = []
    for row in table.rows:
        check()
        label = row[label_index]
        value = row[value_index]
        if label is None or value is None or isinstance(value, bool):
            raise Denied('Chart categories and numeric values must be present; filter missing rows first')
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            raise Denied('Chart values must be numeric') from None
        if not number.is_finite() or abs(number) > Decimal('1e100') or len(str(value)) > 40:
            raise Denied('A chart value exceeds the supported numeric range')
        label = str(label).strip()
        if not label or len(label) > 160:
            raise Denied('Choose nonempty category labels up to 160 characters')
        rows.append((label, str(value), number))
    title = args.get('title') or f'{value_name} · {label_name}'
    return title, rows


def bar_chart(suffix, raw, args, *, limit, check):
    title, rows = _chart_rows(suffix, raw, args, check, 64)
    font, heading = chart_font(19), chart_font(27)
    bars = [(label_lines(label, font, 280), value, number) for label, value, number in rows]
    title_lines = label_lines(title, heading, 1100)
    top = 30 + 36 * len(title_lines)
    heights = [max(36, 25 * len(lines) + 8) for lines, _, _ in bars]
    height = top + sum(heights) + 28
    if height > 6100:
        raise Denied('The chart is too tall to read; choose fewer rows or shorter labels')
    image = Image.new('RGB', (1160, height), 'white')
    draw = ImageDraw.Draw(image)
    for index, line in enumerate(title_lines):
        draw.text((24, 12+36*index), line, fill='#20313b', font=heading)
    low = min(Decimal(0), *(v for _, _, v in bars))
    high = max(Decimal(0), *(v for _, _, v in bars))
    span = high-low or Decimal(1)
    chart_right = min(1058, 1136 - max(font.getlength(value) for _, value, _ in bars) - 10)
    if chart_right < 500:
        raise Denied('The displayed numeric values leave insufficient space for a readable chart')
    def xpos(number):
        return round(315 + float((number-low)/span)*(chart_right-315))
    baseline = xpos(Decimal(0))
    draw.line((baseline,top,baseline,image.height-22),fill='#60727c',width=1)
    for (lines, value, number), height in zip(bars, heights, strict=True):
        check()
        center = top + height//2
        for line_no, line in enumerate(lines):
            draw.text((24, center-12*len(lines)+line_no*25),line,font=font,fill='#20313b')
        end = xpos(number)
        if end != baseline:
            draw.rectangle((min(end,baseline),center-9,max(end,baseline),center+9),
                           fill='#206b68' if number >= 0 else '#a44733')
        draw.text((chart_right+10,center),value,font=font,anchor='lm',fill='#20313b')
        top += height
    output=BytesIO()
    image.save(output,format='PNG')
    raw=output.getvalue()
    if len(raw) > limit:
        raise Denied('The chart exceeds the output file limit')
    with Image.open(BytesIO(raw)) as verified:
        verified.load()
        if verified.format != 'PNG' or verified.size != image.size or verified.tobytes() != image.tobytes():
            raise Denied('Rendered chart did not pass PNG readback')
    return raw


def pie_chart(suffix, raw, args, *, limit, check, directory):
    title, rows = _chart_rows(suffix, raw, args, check, len(PIE_COLORS))
    if any(number < 0 for _, _, number in rows) or not any(number > 0 for _, _, number in rows):
        raise Denied('A pie chart requires nonnegative values and a positive total')
    if len({label for label, _, _ in rows}) != len(rows):
        raise Denied('Group repeated categories before drawing a pie chart')
    payload = json.dumps({'title': title, 'rows': [(label, value) for label, value, _ in rows]},
                         ensure_ascii=False).encode('utf-8')
    command = [sys.executable, '-I', str(Path(__file__).with_name('chart_renderer.py').resolve())]
    with TemporaryFile(dir=directory) as source, TemporaryFile(dir=directory) as result:
        source.write(payload)
        source.seek(0)
        check()
        with subprocess.Popen(command, stdin=source, stdout=result, stderr=subprocess.DEVNULL, cwd=directory,
                              env=helper_environment(), creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
            try:
                deadline = monotonic() + 20
                while process.poll() is None:
                    check()
                    if monotonic() >= deadline:
                        raise Unsupported('The local chart renderer timed out')
                    try:
                        process.wait(timeout=.15)
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
        if process.returncode == 2:
            raise Denied('The chart is too tall to read; choose shorter labels')
        if process.returncode:
            raise Unsupported('The local chart renderer did not produce a result')
        result.seek(0)
        png = result.read(limit + 1)
    if not png or len(png) > limit:
        raise Denied('The chart exceeds the output file limit')
    with Image.open(BytesIO(png)) as verified:
        if verified.format != 'PNG' or verified.width != 960 or not 1 <= verified.height <= MAX_PIE_HEIGHT:
            raise Denied('Rendered chart did not pass PNG readback')
        verified.load()
    return png

"""Single-page Poppler rendering and Tesseract OCR in a private scratch directory."""
import csv
from hashlib import sha256
from io import BytesIO, StringIO
import math
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time

from PIL import Image, UnidentifiedImageError

from flowcraft.artifacts.data_reconciliation import encode_json
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Denied
from flowcraft.execution.process_environment import helper_environment


DOCUMENT_BACKENDS = {'pdf.render_page':'pdftoppm', 'ocr.read':'tesseract'}


def image_backend(tool):
    name = DOCUMENT_BACKENDS[tool]
    executable = shutil.which(name)
    roots = ([Path(os.environ[k]) for k in ('ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432', 'SystemRoot') if os.environ.get(k)]
             if os.name == 'nt' else [Path('/usr'), Path('/opt'), Path('/bin')])
    if executable:
        path = Path(executable).resolve()
        if (path.is_file() and (os.name != 'nt' or path.suffix.lower() == '.exe')
                and any(path.is_relative_to(root.resolve()) for root in roots)):
            return path
    return None


def vision_availability(name):
    if name not in DOCUMENT_BACKENDS:
        return {}
    return {'backend': {'name': DOCUMENT_BACKENDS[name], 'status': 'available' if image_backend(name) else 'unavailable'}}


def _run(executable, args, work, check, output, limit):
    deadline = time.monotonic() + 30
    env = helper_environment()
    env['OMP_THREAD_LIMIT'] = '2'
    with subprocess.Popen([str(executable), *args], cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, env=env,
                          creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0) as proc:
        try:
            while True:
                check()
                if time.monotonic() >= deadline or (output.exists() and output.stat().st_size > limit):
                    raise Denied('Document backend exceeded the time or output bound')
                try:
                    code = proc.wait(timeout=.15)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
    if code or not output.is_file():
        raise Denied('Local document backend rejected the input, page, or language')
    with output.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise Denied('Document backend exceeded the output bound')
    return raw


def _decode_image(raw):
    try:
        with Image.open(BytesIO(raw), formats=('PNG','JPEG')) as image:
            if image.width * image.height > 12_000_000 or getattr(image, 'n_frames', 1) != 1:
                raise Denied('Select a single bounded image for OCR')
            image.load()
            return image.format, image.size
    except (OSError, ValueError, Image.DecompressionBombError, UnidentifiedImageError) as error:
        raise Denied('The selected input did not decode as a valid image') from error


def document_vision(tool, raw, args, *, directory, limit, check, sparse_text=False):
    executable = image_backend(tool)
    if executable is None:
        raise tagged(Denied('A trusted local document backend is unavailable'), 'APPLICATION_UNAVAILABLE')
    with TemporaryDirectory(prefix='document-', dir=directory) as staging:
        work = Path(staging)
        if tool == 'pdf.render_page':
            page = args['page']
            if not raw.startswith(b'%PDF-'):
                raise Denied('Select a PDF document to render')
            (work/'source.pdf').write_bytes(raw)
            output = _run(executable, ['-f',page,'-l',page,'-scale-to','1800','-singlefile','-png','source.pdf','page'],
                          work, check, work/'page.png', limit)
            fmt, (width,height) = _decode_image(output)
            if fmt != 'PNG' or max(width,height) > 1800:
                raise Denied('Rendered page dimensions disagree with the requested raster bound')
            return output
        fmt, (width,height) = _decode_image(raw)
        filename = 'source.' + ('png' if fmt == 'PNG' else 'jpg')
        (work/filename).write_bytes(raw)
        layout = ['--psm', '11'] if sparse_text else []
        result = _run(executable, [filename, 'words', '-l',args['language'],*layout,'tsv'], work, check,
                      work/'words.tsv', min(limit, 1024*1024))
    words = []
    for item in csv.DictReader(StringIO(result.decode('utf-8-sig')), delimiter='\t', quoting=csv.QUOTE_NONE):
        if item.get('level') != '5' or not item.get('text','').strip():
            continue
        check()
        left,top,w,h = (int(item[key]) for key in ('left','top','width','height'))
        confidence = float(item['conf'])
        if (min(left,top,w,h) < 0 or left+w > width or top+h > height or not math.isfinite(confidence)
                or not 0 <= confidence <= 100 or len(words) >= 8192):
            raise Denied('OCR returned invalid positions or too many words')
        words.append({'text':item['text'], 'box':[left,top,w,h], 'confidence':confidence,
                      'line':[int(item[key]) for key in ('block_num','par_num','line_num')]})
    return encode_json({'language':args['language'], 'source_sha256':sha256(raw).hexdigest(), 'width':width,
                        'height':height, 'words':words, 'text':' '.join(w['text'] for w in words)}, limit)

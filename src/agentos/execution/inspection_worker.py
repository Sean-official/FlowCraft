"""Fixed local inspector process. Inputs are private staged files chosen by the parent."""
import json
from pathlib import Path
import sys
import wave


def metadata(kind, path):
    if kind == 'wave':
        with wave.open(str(path), 'rb') as audio:
            rate, frames = audio.getframerate(), audio.getnframes()
            if rate < 1 or frames * audio.getsampwidth() * audio.getnchannels() > path.stat().st_size:
                raise ValueError('Invalid PCM stream')
            return {'sample_rate_hz': rate, 'frames': frames, 'channels': audio.getnchannels(),
                    'sample_width_bytes': audio.getsampwidth(), 'duration_seconds': frames/rate}
    if kind == 'pdf':
        from pypdf import PdfReader
        with PdfReader(path, strict=True, xref_stream_maximum_entries=100_000) as document:
            if document.is_encrypted or not 1 <= len(document.pages) <= 512:
                raise ValueError('Unsupported document')
            return {'page_count': len(document.pages),
                    'pages': [{'width_pt': float(p.mediabox.width), 'height_pt': float(p.mediabox.height)}
                              for p in document.pages]}
    raise ValueError('Unregistered inspection type')


if __name__ == '__main__':
    kind, source, output = sys.argv[1:]
    path = Path(source)
    result = {'format': kind, 'size': path.stat().st_size, **metadata(kind, path)}
    Path(output).write_text(json.dumps(result, allow_nan=False), encoding='utf-8')

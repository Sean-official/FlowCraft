"""Fixed offline media commands operating on one privately staged bound resource."""
from importlib import metadata, util
import json
import locale
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import wave

from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Conflict, Denied, Unsupported
from flowcraft.execution.process_environment import helper_environment


def ffmpeg_binary():
    try:
        distribution = metadata.distribution('imageio-ffmpeg')
    except metadata.PackageNotFoundError:
        return None
    for item in distribution.files or ():
        if item.parent.as_posix() == 'imageio_ffmpeg/binaries' and item.name.startswith('ffmpeg-'):
            path = Path(distribution.locate_file(item)).resolve()
            if path.is_file() and os.access(path, os.X_OK) and (os.name != 'nt' or path.suffix == '.exe'):
                return path
    return None


def _sapi_engines():
    if os.name != 'nt':
        return {}
    import winreg
    engines = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Speech\Recognizers\Tokens') as tokens:
            for index in range(winreg.QueryInfoKey(tokens)[0]):
                try:
                    name = winreg.EnumKey(tokens,index)
                    if not re.fullmatch(r'MS-[0-9]+-[0-9]+-DESK',name,re.I):
                        continue
                    with winreg.OpenKey(tokens,name) as token:
                        clsid, _ = winreg.QueryValueEx(token,'CLSID')
                    if clsid.upper() != '{DAC9F469-0C67-4643-9258-87EC128C5941}':
                        continue
                    with winreg.OpenKey(tokens, name + r'\Attributes') as attributes:
                        if winreg.QueryValueEx(attributes,'Vendor')[0] != 'Microsoft':
                            continue
                        ids, _ = winreg.QueryValueEx(attributes,'Language')
                    for item in ids.split(';'):
                        culture = locale.windows_locale.get(int(item,16),'').replace('_','-').casefold() if item else ''
                        if culture:
                            engines.setdefault(culture,name)
                except (OSError, TypeError, ValueError):
                    continue
    except OSError:
        pass
    return engines


def sapi_languages():
    return set(_sapi_engines())


def backend_status(operation):
    if operation in {'media.clip_video', 'media.extract_frame'}:
        return {'backend':{'status':'available' if ffmpeg_binary() else 'unavailable',
                           'name':'imageio-ffmpeg', 'format':'png' if operation == 'media.extract_frame' else 'mp4'}}
    if operation != 'media.transcribe':
        return {}
    languages = sapi_languages()
    if util.find_spec('pocketsphinx'):
        languages.add('en-us')
    return {'backend':{'status':'available' if languages else 'unavailable', 'name':'offline_speech',
                       'languages':sorted(languages), 'input':'pcm_wave'}}


def _run(argv, directory, check, *, seconds=60):
    stdout = directory / 'stdout.log'
    with stdout.open('wb') as captured, subprocess.Popen(
        [str(value) for value in argv], cwd=directory, env=helper_environment(),
        stdin=subprocess.DEVNULL, stdout=captured, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
    ) as process:
        deadline = time.monotonic() + seconds
        try:
            while process.poll() is None:
                check()
                if time.monotonic() >= deadline or stdout.stat().st_size > 128 * 1024:
                    raise Denied('Media command exceeded its execution or response bound')
                try:
                    process.wait(timeout=.2)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
    if process.returncode or stdout.stat().st_size > 128 * 1024:
        raise tagged(Denied('The offline media backend rejected this input'), 'INPUT_FORMAT', field='source')
    return stdout.read_bytes()


def _video_decoder(raw):
    binary = ffmpeg_binary()
    if binary is None:
        raise Unsupported('The project offline video decoder is unavailable')
    if len(raw) < 12 or raw[4:8] != b'ftyp':
        raise Denied('Expected an MP4-family container with a file type box')
    # The MOV demuxer may only read this staged file. External track references are disabled.
    return [binary, '-nostdin', '-hide_banner', '-loglevel', 'error', '-threads', '1',
            '-protocol_whitelist', 'file', '-f', 'mov', '-enable_drefs', '0',
            '-use_absolute_path', '0', '-max_pixels', '8388608']


def extract_frame(raw, at_ms, *, directory, limit, check):
    fixed = _video_decoder(raw)
    if not re.fullmatch(r'[0-9]{1,10}', str(at_ms)):
        raise Denied('Select a nonnegative video timestamp in milliseconds')
    check()
    with TemporaryDirectory(dir=directory, prefix='video-frame-') as folder:
        work = Path(folder)
        source, output = work / 'input.mp4', work / 'frame.png'
        source.write_bytes(raw)
        _run([*fixed, '-ss', f'{int(at_ms)/1000:.3f}', '-i', source, '-map', '0:V:0',
              '-map_metadata', '-1', '-an', '-sn', '-dn', '-frames:v', '1',
              '-fps_mode', 'passthrough', '-threads', '1', '-c:v', 'png', '-f', 'image2',
              '-update', '1', '-fs', str(limit+1), output], work, check)
        if not output.is_file() or output.stat().st_size == 0:
            raise tagged(Denied('No video frame at the requested time'), 'VIDEO_FRAME_UNAVAILABLE')
        if output.stat().st_size > limit:
            raise Conflict('Decoded PNG exceeds the output limit')
        return output.read_bytes()


def clip_video(raw, start_ms, end_ms, *, directory, limit, check):
    fixed = _video_decoder(raw)
    start, end = int(start_ms), int(end_ms)
    if not 0 <= start < end or end - start > 120_000:
        raise Denied('Select an increasing video interval of at most 120 seconds')
    check()
    with TemporaryDirectory(dir=directory, prefix='video-clip-') as folder:
        work=Path(folder)
        source, output = work/'input.mp4', work/'output.mp4'
        source.write_bytes(raw)
        _run([*fixed,'-ss',f'{start/1000:.3f}','-i',source,'-t',f'{(end-start)/1000:.3f}',
              '-map','0:v:0','-map','0:a:0?','-map_metadata','-1','-map_chapters','-1','-sn','-dn',
              '-filter_threads','1','-vf','pad=ceil(iw/2)*2:ceil(ih/2)*2','-threads','1','-c:v','libx264',
              '-pix_fmt','yuv420p','-preset','veryfast','-c:a','aac','-fs',str(limit+1),
              '-movflags','+faststart','-f','mp4',output], work, check)
        if not output.is_file() or not 0 < output.stat().st_size <= limit:
            raise Conflict('Video clip exceeds the output limit or is missing')
        progress = _run([*fixed,'-i',output,'-map','0:v:0','-an','-progress','pipe:1','-nostats','-f','null','-'],
                        work,check)
        frames = re.findall(rb'(?m)^frame=(\d+)\s*$',progress)
        times = re.findall(rb'(?m)^out_time_us=(\d+)\s*$',progress)
        if not frames or not times or int(frames[-1]) < 1 or int(times[-1]) <= 0:
            raise Conflict('Video clip has no independently decoded frames')
        duration_ms=int(times[-1])/1000
        frame_ms=duration_ms/int(frames[-1])
        if abs(duration_ms-(end-start)) > max(2,frame_ms+2):
            raise Conflict('Decoded clip does not cover the requested time interval')
        return output.read_bytes()


def _speech_backend(engine, language):
    if engine in {'auto','pocketsphinx'} and language.casefold() == 'en-us' and util.find_spec('pocketsphinx'):
        return 'pocketsphinx'
    if engine in {'auto','windows_sapi'} and language.casefold() in sapi_languages():
        return 'windows_sapi'
    raise Unsupported('No configured offline speech engine supports the selected language')


def transcribe_wave(raw, language, engine, *, directory, limit, check):
    backend = _speech_backend(engine, language)
    with TemporaryDirectory(dir=directory,prefix='speech-') as folder:
        work=Path(folder)
        source, output = work/'input.wav', work/'timed.json'
        source.write_bytes(raw)
        try:
            with wave.open(str(source),'rb') as wav:
                rate, frames = wav.getframerate(), wav.getnframes()
                if (not 8000 <= rate <= 96000 or wav.getsampwidth() not in (1,2,3,4) or
                        wav.getnchannels() not in (1,2) or wav.getcomptype() != 'NONE' or
                        frames * wav.getsampwidth()*wav.getnchannels() > len(raw)):
                    raise ValueError
                duration = round(frames*1000/rate)
        except (EOFError, ValueError, wave.Error):
            raise Denied('Select mono or stereo PCM WAV at 8 to 96 kHz') from None
        check()
        if backend == 'pocketsphinx':
            argv = [sys.executable,'-I',Path(__file__).with_name('speech_worker.py'),source,output]
        else:
            shell = Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
            recognizer = _sapi_engines().get(language.casefold())
            if recognizer is None:
                raise Unsupported('The registered local speech engine is no longer available')
            argv = [shell,'-NoProfile','-NonInteractive','-File',Path(__file__).with_name('speech_worker.ps1'),
                    '-InputFile',source,'-OutputFile',output,'-RecognizerId',recognizer]
        _run(argv,work,check,seconds=90)
        if not output.is_file() or output.stat().st_size > limit:
            raise Conflict('The speech engine returned an oversized or missing result')
        words = json.loads(output.read_bytes().decode('utf-8-sig'))
        if not isinstance(words,list):
            raise Conflict('Invalid timed transcript')
        previous=0
        for word in words:
            if (not isinstance(word,dict) or set(word) != {'text','start_ms','end_ms'}
                    or type(word['start_ms']) is not int or type(word['end_ms']) is not int
                    or not 0 <= previous <= word['start_ms'] < word['end_ms'] <= duration + 20
                    or word['start_ms'] >= duration
                    or not isinstance(word['text'],str) or not word['text'].strip()):
                raise Conflict('Timed speech segments did not pass source duration checks')
            previous = word['start_ms']
            word['end_ms'] = min(word['end_ms'],duration)
            word['start_ms'] = min(word['start_ms'],duration)
        return {'language':language,'backend':backend,'duration_ms':duration,'segments':words,
                'timing_unit':'word' if backend=='pocketsphinx' else 'phrase',
                'text':('' if language.casefold().startswith('zh') else ' ').join(w['text'] for w in words)}

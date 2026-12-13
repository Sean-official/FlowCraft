"""Local renderer for markup already fetched by the public HTTPS transport."""
from contextlib import contextmanager, suppress
import json
import os
from queue import Empty, Queue
import shutil
import subprocess
from threading import Thread
from time import monotonic

from flowcraft.execution.file_policy import ReplayBlocked
from flowcraft.paths import PROJECT_ROOT
from flowcraft.execution.process_environment import helper_environment

from .errors import PublicPageUnavailable


WORKER = PROJECT_ROOT / 'scripts/public_page_worker.mjs'
MAX_TEXT = 4500
TIMEOUT = 15
# Windows can take more than 15 seconds to finish closing the owned browser.
# Keep its helper alive until it can report cleanup.
RENDER_CLEANUP_TIMEOUT = 22


@contextmanager
def public_page_renderer(check):
    """Keep one offline browser for a sequence and verify its cleanup on exit."""
    node = shutil.which('node')
    if not node or not WORKER.is_file() or not (PROJECT_ROOT / 'frontend/node_modules/playwright/index.mjs').is_file():
        raise PublicPageUnavailable('本地后台浏览器组件尚未安装')
    check()
    try:
        process = subprocess.Popen([node, str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, cwd=PROJECT_ROOT, env=helper_environment(),
                                   text=True, encoding='utf-8',
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    except OSError:
        raise PublicPageUnavailable('无法启动后台浏览器组件') from None
    receipts = Queue()
    cleanup = []

    def read_receipts():
        try:
            with process.stdout as stream:
                while (line := stream.readline(196608)) and line.endswith('\n'):
                    message = json.loads(line)
                    if not isinstance(message, dict):
                        break
                    if 'cleanup_confirmed' in message:
                        cleanup.append(message['cleanup_confirmed'])
                    else:
                        receipts.put(message)
        except (OSError, ValueError):
            pass
        finally:
            receipts.put({})

    def send(message):
        process.stdin.write(json.dumps(message) + '\n')
        process.stdin.flush()

    def render(markup, url, offset=0, *, interaction=None):
        check()
        try:
            send({'markup': markup, 'url': url, 'offset': offset, 'limit': MAX_TEXT, 'interaction': interaction})
        except (OSError, ValueError):
            raise PublicPageUnavailable('后台浏览器未收到页面') from None
        deadline = monotonic() + TIMEOUT
        while monotonic() < deadline:
            check()
            try:
                message = receipts.get(timeout=0.05)
            except Empty:
                continue
            if isinstance(message.get('page'), dict):
                return message['page']
            raise PublicPageUnavailable('后台浏览器未能读取该页面')
        raise PublicPageUnavailable('后台浏览器处理超时')

    reader = Thread(target=read_receipts, daemon=True)
    reader.start()
    try:
        yield render
    finally:
        try:
            if process.poll() is None:
                with suppress(OSError, ValueError):
                    send({'close': True})
            with suppress(OSError):
                process.stdin.close()
            process.wait(timeout=RENDER_CLEANUP_TIMEOUT)
        except subprocess.TimeoutExpired:
            # Terminate only the helper whose Popen handle we own.
            with suppress(OSError, subprocess.SubprocessError):
                process.kill()
                process.wait(timeout=2)
            raise ReplayBlocked('后台浏览器资源回收未确认，需要核对') from None
        finally:
            reader.join(timeout=2)
        if reader.is_alive() or len(cleanup) != 1 or cleanup[0] is not True:
            raise ReplayBlocked('后台浏览器资源回收未确认，需要核对')

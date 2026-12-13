"""Closed offline HTML-table capability using an owned headless Edge process.

This adapter never attaches to a user's browser. The caller owns path policy and
durable action intent; this layer requires new outputs and verifies the worker's
CSV independently. HTML is passed only to the local helper, never to a model.
"""
from __future__ import annotations

import csv
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import time
import unicodedata

from flowcraft.execution.file_policy import Conflict, Denied, ReplayBlocked, Unsupported
from flowcraft.execution.process_environment import helper_environment


from flowcraft.paths import PROJECT_ROOT as ROOT
WORKER = ROOT / "scripts/browser_worker.mjs"
MAX_HTML_BYTES = 32 * 1024
MAX_CSV_BYTES = 64 * 1024
MAX_PNG_BYTES = 4 * 1024 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _safe_path(value: Path) -> Path:
    path = Path(value).absolute()
    for part in (path, *path.parents):
        if part.is_symlink() or getattr(part, "is_junction", lambda: False)():
            raise Denied("Browser task paths cannot be links")
    return path


def _category(value: str) -> str:
    category = value.strip()
    if (not category or len(category) > 80 or category[0] in "=+-@"
            or any(unicodedata.category(c) in {"Cc", "Cf"} for c in category)
            or any(c in "*?~" for c in category)):
        raise Denied("Table category is outside the supported literal schema")
    return category


def _amount(value: str) -> str:
    try:
        amount = Decimal(value)
        if not amount.is_finite() or abs(amount) > Decimal("1000000"):
            raise ValueError
        if amount != amount.quantize(Decimal("0.01")):
            raise ValueError
    except (InvalidOperation, ValueError):
        raise Denied("Table amount is outside the two-decimal bound") from None
    return format(amount.quantize(Decimal("0.01")), ".2f")


def inspect_table_csv(path: Path) -> dict:
    """Independent bounded file oracle; returns metadata, never cell contents."""
    path = _safe_path(path)
    if path.stat().st_size > MAX_CSV_BYTES:
        raise Conflict("Browser CSV exceeds its byte bound")
    raw = path.read_bytes()
    if len(raw) > MAX_CSV_BYTES:
        raise Conflict("Browser CSV exceeds its byte bound")
    try:
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8"), newline="")))
    except (UnicodeError, csv.Error):
        raise Conflict("Browser CSV is not valid UTF-8 data") from None
    if not rows or rows[0] != ["category", "amount"] or not 1 <= len(rows) - 1 <= 100:
        raise Conflict("Browser CSV does not match the bounded table schema")
    for row in rows[1:]:
        if len(row) != 2 or _category(row[0]) != row[0] or _amount(row[1]) != row[1]:
            raise Conflict("Browser CSV contains noncanonical cells")
    return {"rows": len(rows) - 1, "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}


def _cancel_helper(process) -> bool:
    """Ask this helper to close its own browser, then bound its remaining life."""
    if process.poll() is None:
        try:
            process.stdin.write('{"cancel":true}\n')
            process.stdin.flush()
        except (OSError, ValueError):
            pass
    try:
        process.wait(timeout=6)
        stdout, _ = process.communicate(timeout=2)
        if len(stdout.encode('utf-8')) > 4096:
            return False
        metadata = json.loads(stdout)
        return isinstance(metadata,dict) and metadata.get('cleanup_confirmed') is True
    except subprocess.TimeoutExpired:
        # Popen's owned process handle qualifies this exact Node helper. Never
        # enumerate or kill Edge processes, including a user's existing Edge.
        try:
            process.kill()
            process.wait(timeout=3)
        except (OSError,subprocess.SubprocessError):
            pass
        return False
    except (OSError,ValueError,TypeError):
        return False


def run_browser_table(source: Path, output: Path, screenshot: Path, *, check=lambda: None,
                      timeout_s: float = 30) -> dict:
    """Extract one category/amount table from local HTML using actual Edge.

    Page JavaScript and page network requests are disabled. This is not an
    internet browsing capability. ``rows`` in the result is a count.
    """
    if not isinstance(timeout_s, (int, float)) or isinstance(timeout_s, bool) or not math.isfinite(timeout_s) or not 0 < timeout_s <= 120:
        raise ValueError("Browser timeout must be finite and between 0 and 120 seconds")
    check()
    source, output, screenshot = (_safe_path(p) for p in (source, output, screenshot))
    if len({source, output, screenshot}) != 3:
        raise Denied("Browser inputs and outputs must be separate files")
    if not source.is_file() or source.stat().st_size > MAX_HTML_BYTES:
        raise Denied("Browser HTML input is missing or exceeds 32 KiB")
    if not output.parent.is_dir() or not screenshot.parent.is_dir() or output.exists() or screenshot.exists():
        raise Conflict("Browser output must be a new file in an existing directory")
    raw = source.read_bytes()
    if len(raw) > MAX_HTML_BYTES:
        raise Denied("Browser HTML input exceeds 32 KiB")
    try:
        html = raw.decode("utf-8-sig")
    except UnicodeError:
        raise Denied("Browser HTML must be UTF-8") from None
    if "\0" in html:
        raise Denied("Browser HTML cannot contain NUL")
    node = shutil.which("node")
    if node is None or not WORKER.is_file() or not (ROOT / "frontend/node_modules/playwright/index.mjs").is_file():
        raise Unsupported("The local Edge automation helper is not installed")
    check()
    request = {"html": html, "output": str(output), "screenshot": str(screenshot),
               "timeout_ms": max(1, int(timeout_s * 1000))}
    process = subprocess.Popen([node, str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", cwd=ROOT, env=helper_environment(),
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    try:
        process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
        process.stdin.flush()
        deadline = time.monotonic() + timeout_s
        while process.poll() is None:
            check()
            if time.monotonic() >= deadline:
                raise TimeoutError("Browser task exceeded its deadline")
            time.sleep(0.04)
        stdout, _ = process.communicate(timeout=2)
        if len(stdout.encode("utf-8")) > 4096:
            raise Conflict("Browser helper returned oversized metadata")
        try:
            metadata = json.loads(stdout)
        except (ValueError, TypeError):
            raise Conflict("Browser helper did not confirm its outcome") from None
        if not isinstance(metadata,dict) or process.returncode or not metadata.get("ok") or metadata.get("cleanup_confirmed") is not True:
            raise Conflict("Browser task failed or cleanup could not be confirmed")
        check()
        if hashlib.sha256(source.read_bytes()).hexdigest() != hashlib.sha256(raw).hexdigest():
            raise Conflict("Browser source changed while it was being processed")
        oracle = inspect_table_csv(output)
        if metadata.get("rows") != oracle["rows"] or metadata.get("sha256") != oracle["sha256"]:
            raise Conflict("Browser output does not match its reported result")
        if screenshot.stat().st_size > MAX_PNG_BYTES:
            raise Conflict("Browser preview exceeds its byte bound")
        png = screenshot.read_bytes()
        if not 33 <= len(png) <= MAX_PNG_BYTES or png[:8] != PNG_SIGNATURE:
            raise Conflict("Browser preview is not a bounded PNG")
        if not isinstance(metadata.get("version"), str) or not 1 <= len(metadata["version"]) <= 100:
            raise Conflict("Browser version metadata is invalid")
        return {**oracle, "application": "Microsoft Edge", "version": metadata["version"],
                "execution": "browser", "cleanup_confirmed": True,
                "source_sha256": hashlib.sha256(raw).hexdigest(),
                "screenshot_sha256": hashlib.sha256(png).hexdigest(),
                "page_requests_blocked": metadata.get("page_requests_blocked", 0)}
    finally:
        cleanup_confirmed = True
        try:
            if process.poll() is None:
                cleanup_confirmed = _cancel_helper(process)
        finally:
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    try:stream.close()
                    except OSError:cleanup_confirmed=False
        if not cleanup_confirmed:
            raise ReplayBlocked('Browser cleanup could not be confirmed; do not replay this task')

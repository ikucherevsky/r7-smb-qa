#!/usr/bin/env python3
"""Drive a real R7 desktop session and check the saved DOCX over SMB."""

import argparse
import hashlib
from html import escape
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile
import time
import traceback
from uuid import uuid4
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from cdp import CdpError, Page, targets

NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
FOCUS_EDITOR = """(() => {
    const input = window.AscCommon?.g_inputContext;
    const area = input?.HtmlArea;
    if (!input?.Api?.WordControl?.m_oLogicDocument || !area) return false;
    area.focus();
    return document.activeElement === area;
})()"""


def command(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=8).stdout.strip()


def xdo(*args):
    return command("xdotool", *args)


def wait_for(check, description, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.25)
    raise TimeoutError(description)


def fixture(path, text):
    from docx import Document

    doc = Document()
    doc.add_paragraph(text)
    doc.save(path)


def docx_text(path):
    # ZipFile seeks and can issue large reads. Stage locally using bounded reads on GVFS.
    with path.open("rb", buffering=0) as remote, TemporaryFile() as local:
        while chunk := remote.read(64 * 1024):
            local.write(chunk)
        local.seek(0)
        with ZipFile(local) as archive:
            root = ElementTree.fromstring(archive.read("word/document.xml"))
    paragraphs = root.findall("./w:body/w:p", NS)
    return "\n".join("".join(node.text or "" for node in p.findall(".//w:t", NS))
                     for p in paragraphs)


def verify_saved(path, original, marker, timeout):
    expected = f"{original}\n{marker}"
    observed = None

    def matches():
        nonlocal observed
        try:
            observed = docx_text(path)
        except (OSError, BadZipFile, KeyError, ElementTree.ParseError) as error:
            observed = str(error)
            return False
        return observed == expected

    try:
        wait_for(matches, f"Не дождались корректного DOCX: {path}", timeout)
    except TimeoutError as error:
        raise AssertionError(f"{error}\nОжидалось: {expected!r}\nПолучено: {observed!r}") from error


def open_editor(source, args):
    previous = {target["id"] for target in targets(args.port)}
    subprocess.Popen([args.editor, str(source)], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)

    def ready():
        for target in targets(args.port):
            if target["id"] in previous:
                continue
            with Page(target, args.port) as page:
                try:
                    context = page.editor_context()
                    if context is not None and page.evaluate(FOCUS_EDITOR, context):
                        return target
                except CdpError:
                    # The iframe can be replaced during document startup.
                    continue
        return None

    return wait_for(ready, f"Нет готовой вкладки DOCX для {source.name}", args.timeout)


def edit(source, marker, args):
    target = open_editor(source, args)
    with Page(target, args.port) as page:
        page.call("Page.bringToFront")
        context = page.editor_context()
        if context is None or not page.evaluate(FOCUS_EDITOR, context):
            raise RuntimeError("Не удалось установить фокус в редакторе")
        for key, code, virtual_key, modifiers in (("End", "End", 35, 2),
                                                   ("Enter", "Enter", 13, 0)):
            params = dict(key=key, code=code, windowsVirtualKeyCode=virtual_key,
                          modifiers=modifiers)
            page.call("Input.dispatchKeyEvent", type="rawKeyDown", **params)
            page.call("Input.dispatchKeyEvent", type="keyUp", **params)
        for char in marker:
            page.call("Input.insertText", text=char)
    # Guard the native keystrokes against a different foreground application.
    def editor_window():
        window = xdo("getactivewindow")
        return window if source.stem in xdo("getwindowname", window) else None

    return wait_for(editor_window, f"Активное окно не содержит {source.stem}", args.timeout)


def save_dialog(editor_window, destination, args):
    if xdo("getactivewindow") != editor_window:
        raise RuntimeError("Окно редактора потеряло фокус")
    xdo("key", "--clearmodifiers", "ctrl+shift+s")

    def active_dialog():
        window = xdo("getactivewindow")
        if window != editor_window and re.search(args.dialog_title, xdo("getwindowname", window)):
            return window
        return None

    dialog = wait_for(active_dialog, "Не открылся нативный диалог «Сохранить как»", args.timeout)
    if xdo("getactivewindow") != dialog:
        raise RuntimeError("Диалог потерял фокус")
    xdo("key", "--clearmodifiers", "ctrl+a")
    if args.backend == "gvfs":
        subprocess.run(["xclip", "-selection", "clipboard", "-in"],
                       input=str(destination).encode("utf-8"), stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=True, timeout=8)
        xdo("key", "--clearmodifiers", "ctrl+v")
    else:
        xdo("type", "--clearmodifiers", "--delay", "10", str(destination))
    xdo("key", "--clearmodifiers", "Return")


def preflight(args):
    mount = json.loads(command(
        "findmnt", "--json", "-o", "FSTYPE,SOURCE,TARGET,OPTIONS", "-T", str(args.mount)
    ))["filesystems"][0]
    filesystem, source = mount["fstype"], mount["source"]
    options = mount["options"].split(",")
    if args.backend == "gvfs":
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
        root = (runtime / "gvfs").resolve()
        relative = args.mount.relative_to(root) if args.mount.is_relative_to(root) else Path()
        if (filesystem != "fuse.gvfsd-fuse" or Path(mount["target"]) != root
                or not relative.parts or not relative.parts[0].startswith("smb-share:")
                or "rw" not in options):
            raise RuntimeError(f"Нужен доступный для записи SMB-каталог GVFS текущей сессии под {root}.")
        # Check access before launching the editor, including expiration of session credentials.
        with os.scandir(args.mount) as entries:
            next(entries, None)
    elif (filesystem not in {"cifs", "smb3"} or source != args.share
          or "rw" not in options or "cache=none" not in options):
        raise RuntimeError(f"Нужно CIFS-монтирование {args.share}, rw, cache=none. "
                           f"Получено: {filesystem} {source} {mount['options']}")
    if not targets(args.port):
        raise RuntimeError("CDP не показывает вкладки Р7")
    xdo("getactivewindow")
    return f"{args.backend} · {filesystem} · {args.mount}"


def report(path, rows, run_id):
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(f"<tr><th scope='row'>{escape(name)}</th><td>{status}</td>"
                   f"<td>{elapsed:.2f}</td><td><pre>{escape(details)}</pre></td></tr>"
                   for name, status, elapsed, details in rows)
    path.write_text(f"""<!doctype html>
<html lang="ru"><meta charset="utf-8"><title>Р7 Офис · SMB</title>
<style>
body{{font:16px system-ui;margin:2rem}}table{{border-collapse:collapse;width:100%}}
th,td{{padding:.7rem;border:1px solid #ddd;text-align:left;vertical-align:top}}
pre{{white-space:pre-wrap;overflow-wrap:anywhere;margin:0}}
</style>
<h1>Р7 Офис · сохранение по SMB</h1><p>Прогон {escape(run_id)}</p>
<table><thead><tr><th>Проверка</th><th>Результат</th><th>Секунды</th><th>Детали</th></tr></thead>
<tbody>{body}</tbody></table></html>
""", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("cifs", "gvfs"), default="cifs")
    parser.add_argument("--mount", type=Path)
    parser.add_argument("--share", default="//127.0.0.1/r7qa")
    parser.add_argument("--port", type=int, default=9222)
    parser.add_argument("--editor", default="r7-office")
    parser.add_argument("--dialog-title", default=r"(?i)сохранение|сохранить|save")
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--report", type=Path, default=Path("reports/report.html"))
    args = parser.parse_args()
    if args.mount is None:
        if args.backend == "gvfs":
            parser.error("--backend gvfs требует --mount с путём внутри SMB-ресурса")
        args.mount = Path("/mnt/r7-smb-qa")
    args.mount = args.mount.resolve()
    run_id = uuid4().hex[:12]
    rows = []
    original = f"R7 fixture {run_id}"

    def run(name, check):
        start = time.monotonic()
        try:
            details = check()
            status = "PASS"
        except Exception:
            details, status = traceback.format_exc(), "FAIL"
        rows.append((name, status, time.monotonic() - start, details))
        return status == "PASS"

    def in_place():
        path = args.mount / f"r7-{run_id}-original.docx"
        marker = f"SMB save {run_id}"
        fixture(path, original)
        editor_window = edit(path, marker, args)
        if xdo("getactivewindow") != editor_window:
            raise RuntimeError("Окно редактора потеряло фокус")
        xdo("key", "--clearmodifiers", "ctrl+s")
        verify_saved(path, original, marker, args.timeout)
        return f"{path}\nПроверены исходный текст и маркер {marker}"

    def save_as():
        name = f"r7-{run_id}-копия.docx" if args.backend == "gvfs" else f"r7-{run_id}-copy.docx"
        path = args.mount / name
        marker = f"SMB save as {run_id}"
        with TemporaryDirectory(prefix="r7-smb-qa-") as local:
            source = Path(local) / f"r7-{run_id}-local.docx"
            fixture(source, original)
            source_hash = hashlib.sha256(source.read_bytes()).digest()
            editor_window = edit(source, marker, args)
            save_dialog(editor_window, path, args)
            verify_saved(path, original, marker, args.timeout)
            if hashlib.sha256(source.read_bytes()).digest() != source_hash:
                raise AssertionError("«Сохранить как» изменило исходный локальный файл")
        return f"{path}\nПроверен маркер {marker}, SHA-256 локального оригинала совпадает"

    checks = [("Ctrl+S · файл открыт с шары", in_place),
              ("Сохранить как · локальный DOCX на шару", save_as)]
    try:
        if run(f"Подготовка · {args.backend}, CDP и X11", lambda: preflight(args)):
            for name, check in checks:
                run(name, check)
        else:
            rows.extend((name, "SKIP", 0, "Подготовка завершилась ошибкой") for name, _ in checks)
    finally:
        report(args.report, rows, run_id)
    print(args.report.resolve())
    return int(any(status != "PASS" for _, status, _, _ in rows))


if __name__ == "__main__":
    raise SystemExit(main())

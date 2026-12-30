"""Open a workbook in Tableau Desktop (macOS or Windows) and report whether it loads, using Tableau's own log.

Tableau logs `Error(line,col): ...` details to ~/Documents/My Tableau Repository/Logs/log*.txt only
when its error dialog is closed (which we cannot do without OS-level UI automation). When Tableau
rejects a file without details, we fall back to validating against Tableau's published XSD.
"""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys
import time

import safety

IS_MAC = sys.platform == "darwin"
IS_WINDOWS = sys.platform == "win32"


def _log_dir() -> str:
    """Tableau's log folder. Override with TABLEAU_LOG_DIR. On Windows the Documents folder is often
    redirected (OneDrive), so try the usual candidates."""
    env = os.environ.get("TABLEAU_LOG_DIR")
    if env:
        return env
    home = os.path.expanduser("~")
    cands = [os.path.join(home, "Documents", "My Tableau Repository", "Logs")]
    if IS_WINDOWS:
        for root in (os.environ.get("OneDrive"), os.path.join(home, "OneDrive")):
            if root:
                cands.append(os.path.join(root, "Documents", "My Tableau Repository", "Logs"))
    for c in cands:
        if os.path.isdir(c):
            return c
    return cands[0]


LOG_DIR = _log_dir()


def _find_app() -> str | None:
    """Path of the Tableau Desktop executable (override with TABLEAU_EXE)."""
    env = os.environ.get("TABLEAU_EXE")
    if env and os.path.exists(env):
        return env
    if IS_MAC:
        apps = sorted(glob.glob("/Applications/Tableau Desktop*.app"))
        return apps[-1] if apps else None
    if IS_WINDOWS:
        roots = [os.environ.get("ProgramFiles", r"C:\Program Files"),
                 os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")]
        found = []
        for r in roots:
            found += glob.glob(os.path.join(r, "Tableau", "Tableau *", "bin", "tableau.exe"))

        def ver(p):  # newest version last
            m = re.search(r"Tableau (\d+)\.(\d+)", p)
            return (int(m.group(1)), int(m.group(2))) if m else (0, 0)
        found.sort(key=ver)
        return found[-1] if found else None
    return None


def _launch(app: str, path: str) -> None:
    """Start Tableau on `path`. macOS: always a fresh instance (`open -n`)."""
    if IS_MAC:
        subprocess.run(["open", "-n", "-a", app, path], check=False)
    elif IS_WINDOWS:
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen([app, path], creationflags=flags, close_fds=True)
    else:
        raise RuntimeError("tableau_verify_workbook supports macOS and Windows only")


def _terminate(pid: int) -> None:
    # The pid comes from a log file. 0, 1 and negative numbers address whole groups of processes.
    if not str(pid).isdigit() or int(pid) <= 1:
        raise ValueError(f"refusing to close process {pid!r}")
    cmd = ["taskkill", "/PID", str(pid), "/T", "/F"] if IS_WINDOWS else ["kill", str(pid)]
    if subprocess.run(cmd, capture_output=True).returncode != 0:
        raise ValueError(f"process {pid} could not be closed")


def _same_path(text: str, path: str) -> bool:
    """Is `path` mentioned inside log `text`? Slash- and (on Windows) case-insensitive. The whole
    name has to match: a.twb is not a.twbx."""
    norm = (lambda x: x.replace("\\", "/").lower()) if IS_WINDOWS else (lambda x: x)
    return re.search(r"(?<![\w).-])" + re.escape(norm(path)) + r"(?!\w)", norm(text)) is not None


def _is_startup_line(row: dict) -> bool:
    """The line in which a new Tableau logs its own command. A file name can contain "argv[0]" too, so
    nothing that looks like a path may come before it."""
    return re.match(r"[^/\\]*argv\[0\]", str(row.get("v", ""))) is not None


def _now_ts() -> str:
    """Timestamp in the same local-time ISO format Tableau logs use."""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def _new_rows(since_ts: str, path: str, since_epoch: float):
    """Return (pid, rows) for log lines written at/after `since_ts` by the Tableau process that
    was launched for `path` (identified by its argv line). Tableau rotates log files on every
    launch, so we look at every recently modified log and filter by timestamp, not by offset.

    A Tableau that was already running may just have finished opening another workbook, so apart
    from its argv lines only what it logged after it was handed `path` is returned."""
    rows = []
    for f in glob.glob(os.path.join(LOG_DIR, "log*.txt")):
        if "_bk" in f:
            continue
        try:
            if os.path.getmtime(f) < since_epoch - 1:
                continue
            with open(f, "r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    # line starts: {"ts":"2026-12-08T09:37:23.979",...
                    if line.startswith('{"ts":"') and line[7:26] >= since_ts:
                        try:
                            rows.append(json.loads(line))
                        except ValueError:
                            pass
        except OSError:
            continue
    rows.sort(key=lambda r: str(r.get("ts")))
    pid, opened = None, {}
    for i, r in enumerate(rows):
        v = str(r.get("v", ""))
        # The file reaches Tableau either as argv[1] (cold start) or as a FileOpen event.
        if _same_path(v, path) and ("argv[1]" in v or "FileOpen event" in v):
            pid = r.get("pid")
            opened.setdefault(pid, i)
    if pid is None:
        return None, []
    # If two Tableaus opened this workbook we can't tell which one is ours: without its argv[0]
    # line the caller leaves it open.
    return pid, [r for i, r in enumerate(rows) if r.get("pid") == pid
                 and (len(opened) == 1 if _is_startup_line(r) else i >= opened[pid])]


def _fits(line: str, col: int, msg: str):
    """Return the character position in `line` that Tableau's error (line,col) refers to, or
    None. Tableau's columns drift by a few characters from ours, so search a small window."""
    for p in range(min(col + 6, len(line)), max(col - 45, 0), -1):
        before = line[:p]
        m = re.match(r"missing required attribute '([^']+)'", msg)
        if m:
            tag = before[before.rfind("<"):]
            owner = {"datatype": "<column "}.get(m.group(1))  # attributes owned by one element
            if before.endswith(">") and f' {m.group(1)}="' not in tag and (owner is None or tag.startswith(owner)):
                return p
            continue
        m = re.match(r"value '([^']*)' not in enumeration", msg)
        if m:
            if before.endswith(f'"{m.group(1)}"') or before.endswith(f'"{m.group(1)}"/'):
                return p
            continue
        return p if len(line) > 200 else None
    return None


def _locate(path: str, errors: list[str]) -> list[dict]:
    """Best-effort mapping of Error(line,col) to the worksheet / snippet in the saved .twb.
    Tableau's line numbers are offset from physical lines, so search forward for a line that
    fits the error text."""
    try:
        twb = safety.read_twb(path).decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001
        return [{"error": e} for e in errors]
    lines = twb.split("\n")
    owner_re = re.compile(r'<(?:worksheet|dashboard)\b[^>]*?\bname="([^"]*)"')
    out = []
    for e in errors:
        m = re.match(r"Error\((\d+),(\d+)\): (.*)", e)
        item = {"error": e}
        if m:
            ln, col = int(m.group(1)), int(m.group(2))
            for cand in range(max(0, ln - 5), min(len(lines), ln + 200)):
                p = _fits(lines[cand], col, m.group(3))
                if p is None:
                    continue
                item["snippet"] = lines[cand][max(0, p - 70): p + 25]
                found = None
                for k in range(cand, -1, -1):
                    text = lines[k][:p] if k == cand else lines[k]
                    hits = owner_re.findall(text)
                    if hits:
                        found = hits[-1]
                        break
                item["near"] = found
                break
        out.append(item)
    return out


def _schema_details(path: str) -> list[str]:
    """Offline details for a rejected file, from Tableau's published workbook schema."""
    try:
        import schema_check
        return schema_check.schema_errors(schema_check.parse_workbook_xml(safety.read_twb(path)).getroot())
    except Exception as e:  # noqa: BLE001
        return [f"(schema check unavailable: {type(e).__name__}: {e})"]


def verify(path: str, timeout: int = 60, close: bool = True) -> dict:
    path = os.path.realpath(os.path.expanduser(path))  # Tableau logs resolved paths (/private/var, not /var)
    if not os.path.exists(path):
        return {"status": "error", "message": f"File not found: {path}"}
    app = _find_app()
    if not app:
        return {"status": "error", "message": "Tableau Desktop not found (set TABLEAU_EXE to its path)"}

    t0 = time.time()
    since_ts = _now_ts()
    _launch(app, path)

    pid, rows = None, []
    dialog_at = None
    status = "timeout"
    while time.time() - t0 < timeout:
        time.sleep(1.0)
        pid, rows = _new_rows(since_ts, path, t0)
        keys = {r.get("k") for r in rows}
        if "end-workspace.open-workbook" in keys:
            status = "loaded"
            break
        dlg = [r for r in rows if "show-detailed-error-dialog" in (str(r.get("a")) + str(r.get("v")))]
        if dlg:
            # Tableau shows a dialog. It only writes the details to its log when the dialog is
            # closed, and the OS blocks us from closing it (no UI-automation access), so wait a few
            # seconds in case details appear, then report. "Warnings occurred" = it loaded the
            # workbook but with problems; "Errors occurred" = it refused to load it.
            dialog_at = dialog_at or time.time()
            if time.time() - dialog_at > 5:
                status = "warnings" if "Warnings occurred" in (str(dlg[0].get("a")) + str(dlg[0].get("v"))) else "rejected"
                break
    errors = []
    for r in rows:
        if r.get("k") == "detailed-error-msg":
            for d in (r.get("v") or {}).get("details", []):
                errors.extend(x for x in d.split("\n") if x.strip())
    if errors:
        status = "error"

    result = {"status": status, "pid": pid, "seconds": round(time.time() - t0, 1),
              "errors": _locate(path, errors)}
    if status in ("rejected", "warnings", "timeout") and not errors:
        result["schema"] = _schema_details(path)

    if close and pid:
        # Only terminate a Tableau process we started ourselves: its startup lines (argv[0]) appear
        # in the log after we launched it. If the file was opened inside an already-running Tableau
        # (possible on Windows), leave it alone so nobody's other work is lost.
        started_by_us = any(_is_startup_line(r) for r in rows)
        if started_by_us:
            try:
                _terminate(pid)
                result["closed"] = True
            except ValueError as e:
                result["closed"] = False
                result["note"] = f"Tableau was left open: {e}."
        else:
            result["closed"] = False
            result["note"] = "Opened inside an already-running Tableau; close that window yourself."
    return result


def format_result(path: str, r: dict) -> str:
    head = {"loaded": "✅ Tableau loaded the workbook with no errors",
            "error": "❌ Tableau reported load errors",
            "rejected": "❌ Tableau rejected the workbook (error dialog; it hides the details until the dialog is closed)",
            "warnings": "⚠️ Tableau loaded the workbook but showed a warnings dialog (details hidden until it is closed)",
            "timeout": "⚠️ No load result within the timeout"}.get(r["status"], f"⚠️ {r['status']}")
    if r.get("message"):  # Tableau never started, so it reported nothing about the workbook
        head = f"⚠️ Not checked: {r['message']}"
    lines = [f"{head}: `{os.path.basename(path)}` ({r.get('seconds', '?')}s)"]
    for e in r.get("errors", []):
        lines.append(f"- {e['error']}" + (f"  (near **{e['near']}**)" if e.get("near") else ""))
        if e.get("snippet"):
            lines.append(f"  `…{e['snippet']}…`")
    if r.get("note"):
        lines.append(r["note"])
    if r.get("schema"):
        lines.append("Schema check of the saved file (likely cause):")
        lines.extend(f"- {m[:260]}" for m in r["schema"][:10])
        if len(r["schema"]) > 10:
            lines.append(f"- (+{len(r['schema']) - 10} more)")
    return "\n".join(lines)

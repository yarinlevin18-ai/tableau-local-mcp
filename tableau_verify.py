"""Open a workbook in Tableau Desktop (macOS) and report whether it loads, using Tableau's own log.

Tableau logs `Error(line,col): ...` details to ~/Documents/My Tableau Repository/Logs/log*.txt only
when its error dialog is closed (which we cannot do without macOS assistive access). When Tableau
rejects a file without details, we fall back to validating against Tableau's published XSD.
"""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import time
import zipfile

LOG_DIR = os.path.expanduser("~/Documents/My Tableau Repository/Logs")


def _find_app() -> str | None:
    apps = sorted(glob.glob("/Applications/Tableau Desktop*.app"))
    return apps[-1] if apps else None


def _osascript(script: str, timeout: int = 10) -> str:
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
        return (r.stdout or r.stderr).strip()
    except Exception as e:  # noqa: BLE001
        return f"osascript failed: {e}"


def _now_ts() -> str:
    """Timestamp in the same local-time ISO format Tableau logs use."""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def _new_rows(since_ts: str, path: str, since_epoch: float):
    """Return (pid, rows) for log lines written at/after `since_ts` by the Tableau process that
    was launched for `path` (identified by its argv line). Tableau rotates log files on every
    launch, so we look at every recently modified log and filter by timestamp, not by offset."""
    rows = []
    for f in glob.glob(os.path.join(LOG_DIR, "log*.txt")):
        if "_bk" in f or os.path.getmtime(f) < since_epoch - 1:
            continue
        try:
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
    pid = None
    for r in rows:
        v = str(r.get("v", ""))
        # The file reaches Tableau either as argv[1] (cold start) or as a FileOpen event.
        if path in v and ("argv[1]" in v or "FileOpen event" in v):
            pid = r.get("pid")
    return pid, [r for r in rows if pid is not None and r.get("pid") == pid]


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
        if path.endswith(".twbx"):
            z = zipfile.ZipFile(path)
            twb = z.read([n for n in z.namelist() if n.endswith(".twb")][0]).decode("utf-8", "ignore")
        else:
            twb = open(path, encoding="utf-8", errors="ignore").read()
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
        from lxml import etree
        import schema_check
        if path.endswith(".twbx"):
            z = zipfile.ZipFile(path)
            data = z.read([n for n in z.namelist() if n.endswith(".twb")][0])
        else:
            data = open(path, "rb").read()
        return schema_check.schema_errors(etree.fromstring(data))
    except Exception as e:  # noqa: BLE001
        return [f"(schema check unavailable: {type(e).__name__}: {e})"]


def verify(path: str, timeout: int = 60, close: bool = True) -> dict:
    path = os.path.realpath(os.path.expanduser(path))  # Tableau logs resolved paths (/private/var, not /var)
    if not os.path.exists(path):
        return {"status": "error", "message": f"File not found: {path}"}
    app = _find_app()
    if not app:
        return {"status": "error", "message": "Tableau Desktop not found in /Applications"}

    t0 = time.time()
    since_ts = _now_ts()
    subprocess.run(["open", "-n", "-a", app, path], check=False)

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
            # closed, and macOS blocks us from closing it (no assistive access), so wait a few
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
        # Quit the instance we launched. (Cmd+W / a graceful quit is not possible while a modal
        # error dialog is up, so just terminate it; the workbook was opened read-only by us.)
        subprocess.run(["kill", str(pid)], capture_output=True)
        for _ in range(5):
            time.sleep(0.5)
            if subprocess.run(["kill", "-0", str(pid)], capture_output=True).returncode != 0:
                break
        else:
            subprocess.run(["kill", "-9", str(pid)], capture_output=True)
        result["closed"] = True
    return result


def format_result(path: str, r: dict) -> str:
    head = {"loaded": "✅ Tableau loaded the workbook with no errors",
            "error": "❌ Tableau reported load errors",
            "rejected": "❌ Tableau rejected the workbook (error dialog; it hides the details until the dialog is closed)",
            "warnings": "⚠️ Tableau loaded the workbook but showed a warnings dialog (details hidden until it is closed)",
            "timeout": "⚠️ No load result within the timeout"}.get(r["status"], f"⚠️ {r.get('message', r['status'])}")
    lines = [f"{head}: `{os.path.basename(path)}` ({r.get('seconds', '?')}s)"]
    for e in r.get("errors", []):
        lines.append(f"- {e['error']}" + (f"  (near **{e['near']}**)" if e.get("near") else ""))
        if e.get("snippet"):
            lines.append(f"  `…{e['snippet']}…`")
    if r.get("schema"):
        lines.append("Schema check of the saved file (likely cause):")
        lines.extend(f"- {m[:260]}" for m in r["schema"][:10])
        if len(r["schema"]) > 10:
            lines.append(f"- (+{len(r['schema']) - 10} more)")
    return "\n".join(lines)

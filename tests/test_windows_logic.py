"""Simulates the Windows branches of tableau_verify (path matching, exe discovery, close rules).
Runs anywhere; it does NOT launch Tableau.   .venv/bin/python tests/test_windows_logic.py
"""
import os, sys, tempfile
from types import SimpleNamespace
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import tableau_verify as tv

fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond: fails.append(name)

tv.IS_WINDOWS, tv.IS_MAC = True, False

# 1. path matching ignores slash style and case on Windows
log_text = 'File:C:/Users/Dana/סדנת מספרים/Book1.twbx'
check("slashes+case", tv._same_path(log_text, r"c:\users\dana\סדנת מספרים\book1.twbx"))
check("different file not matched", not tv._same_path(log_text, r"C:\Users\Dana\other.twbx"))

check("a.twb is not a.twbx", not tv._same_path(log_text, r"C:\Users\Dana\סדנת מספרים\Book1.twb"))

# 2. exe discovery picks the newest installed version under Program Files
root = tempfile.mkdtemp()
for v in ("2025.3", "2026.3", "2026.1"):
    d = os.path.join(root, "Tableau", f"Tableau {v}", "bin"); os.makedirs(d); open(os.path.join(d, "tableau.exe"), "w").close()
os.environ["ProgramFiles"] = root; os.environ["ProgramFiles(x86)"] = os.path.join(root, "none"); os.environ.pop("TABLEAU_EXE", None)
check("newest Tableau version chosen", "2026.3" in (tv._find_app() or ""))
os.environ["TABLEAU_EXE"] = os.path.join(root, "Tableau", "Tableau 2025.3", "bin", "tableau.exe")
check("TABLEAU_EXE override", "2025.3" in (tv._find_app() or ""))

# 3. taskkill is used on Windows, and only for a process we started
calls = []
tv.subprocess.run = lambda cmd, **k: calls.append(cmd) or SimpleNamespace(returncode=0)
tv._terminate(1234)
check("uses taskkill /T /F", calls and calls[0][:2] == ["taskkill", "/PID"] and "/F" in calls[0])

# 4. log dir override
os.environ["TABLEAU_LOG_DIR"] = root
check("TABLEAU_LOG_DIR override", tv._log_dir() == root)

print("\nALL PASS" if not fails else f"\nFAILED: {fails}")
sys.exit(1 if fails else 0)

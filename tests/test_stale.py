"""Stale-file protection: the server must never silently overwrite changes made outside it.
    .venv/bin/python tests/test_stale.py /path/to/sample.twbx
"""
import asyncio, os, shutil, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import server as s

DS = "Sample - Superstore"
fails = []
def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  {detail}" if detail and not cond else ""))
    if not cond: fails.append(name)

async def main(src):
    tmp = tempfile.mkdtemp(); f = os.path.join(tmp, "a.twbx"); shutil.copy(src, f)
    def count(txt): return int(txt.split("**Worksheets (")[1].split(")")[0])
    base = count(await s.tableau_list_worksheets(s.ListWorksheetsInput(filepath=f)))

    # 1. file changed on disk (e.g. saved in Tableau), cache holds NO edits -> must re-read
    other = os.path.join(tmp, "b.twbx"); shutil.copy(f, other)
    await s.tableau_create_worksheet(s.CreateWorksheetInput(filepath=other, datasource_name=DS, worksheet_name="FromElsewhere", rows=["Category"], cols=["Sales"]))
    await s.tableau_save_workbook(s.SaveWorkbookInput(filepath=other, create_backup=False))
    time.sleep(0.05); shutil.copy(other, f)                       # file on disk now has +1 sheet
    check("clean cache re-reads changed file", count(await s.tableau_list_worksheets(s.ListWorksheetsInput(filepath=f))) == base + 1)

    # 2. unsaved edits in memory, then the file changes on disk -> must refuse, not overwrite
    await s.tableau_create_worksheet(s.CreateWorksheetInput(filepath=f, datasource_name=DS, worksheet_name="Mine", rows=["Region"], cols=["Profit"]))
    shutil.copy(src, other); time.sleep(0.05); shutil.copy(other, f)  # someone replaces the file
    r = await s.tableau_list_worksheets(s.ListWorksheetsInput(filepath=f))
    check("conflict detected on read", "changed on disk" in r, r[:120])
    r = await s.tableau_save_workbook(s.SaveWorkbookInput(filepath=f, create_backup=False))
    check("save refused while file changed", "changed on disk" in r, r[:120])
    check("file untouched by refused save", disk_sheets(f) == base)
    r = await s.tableau_save_workbook(s.SaveWorkbookInput(filepath=f, create_backup=False, force=True))
    check("force=true overrides", r.startswith("Workbook saved") and disk_sheets(f) == base + 2, r[:120])

def disk_sheets(path):
    import zipfile, re
    z = zipfile.ZipFile(path)
    twb = z.read([n for n in z.namelist() if n.endswith(".twb")][0]).decode("utf-8", "ignore")
    return len(re.findall(r"<worksheet\b", twb)) - len(re.findall(r"<worksheet\b[^>]*>\s*</worksheet>", twb))

if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
    print("\nALL PASS" if not fails else f"\nFAILED: {fails}")
    sys.exit(1 if fails else 0)

"""Ask Tableau Desktop which <mark class="..."> values it accepts.
Builds one sheet per candidate class on a copy of a sample workbook, then loads it in Tableau;
the enumeration errors it reports are the rejected classes. Usage:
    .venv/bin/python tests/probe_marks.py /path/to/sample.twbx
"""
import asyncio, os, re, shutil, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server as s
import tableau_verify as tv

CANDIDATES = ["Text", "Shape", "Pie", "Gantt Bar", "GanttBar", "Polygon", "Density", "Map",
              "Multipolygon", "bar", "automatic", "Square", "Circle", "Line", "Area", "Bar", "Automatic"]

async def main(src):
    d = tempfile.mkdtemp(prefix="probe_marks_")
    f = os.path.join(d, "probe.twbx"); shutil.copy(src, f)
    ds = None
    names = {}
    for i, c in enumerate(CANDIDATES):
        n = f"P{i:02d}"; names[n] = c
        r = await s.tableau_create_worksheet(s.CreateWorksheetInput(
            filepath=f, worksheet_name=n, datasource_name=ds or "Sample - Superstore",
            rows=["Category"], cols=["Sales"], mark_type="Automatic"))
        assert r.startswith("✅"), r
    # write the raw candidate class into each sheet (bypasses normalisation on purpose)
    tree = s._parse_workbook(f)
    for w in tree.getroot().iter("worksheet"):
        if w.get("name") in names:
            w.find("table/panes/pane/mark").set("class", names[w.get("name")])
    print(await s.tableau_save_workbook(s.SaveWorkbookInput(filepath=f, create_backup=False, force=True)))
    r = tv.verify(f, timeout=90)
    print(tv.format_result(f, r))
    if r["status"] not in ("loaded", "error"):
        sys.exit("\nNo clear answer from Tableau, so nothing is reported as accepted.")
    bad = set(re.findall(r"value '([^']*)' not in enumeration", " ".join(e["error"] for e in r["errors"])))
    ok = [c for c in CANDIDATES if c not in bad]
    print("\nREJECTED:", sorted(bad)); print("ACCEPTED:", ok)

if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))

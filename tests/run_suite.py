"""Reference test suite: build one workbook per feature with the MCP tools, then load each in
Tableau Desktop and record Tableau's verdict.

    .venv/bin/python tests/run_suite.py /path/to/Superstore-sample.twbx [case_name ...]

Needs macOS + Tableau Desktop. Each case launches (and closes) a Tableau instance, ~8-15 s.
Writes tests/RESULTS.md. A case passes only if every tool call succeeded, the pre-save checks
passed, and Tableau reported no load errors.
"""
import asyncio, os, re, shutil, sys, tempfile, time

for _stream in (sys.stdout, sys.stderr):      # Windows consoles default to a legacy code page
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import server as s            # noqa: E402
import tableau_verify as tv   # noqa: E402

DS = "Sample - Superstore"
W = s.CreateWorksheetInput


def ws(f, name, **kw):
    return s.tableau_create_worksheet(W(filepath=f, worksheet_name=name, datasource_name=DS, **kw))


# ---- cases: async fn(f) -> list of tool-result strings -------------------------------------
async def bar(f):            return [await ws(f, "Bar", rows=["Category"], cols=["Sales"], mark_type="Bar")]
async def line(f):           return [await ws(f, "Line", rows=["Sales"], cols=["yr:Order Date:ok"], mark_type="Line")]
async def text_table(f):     return [await ws(f, "Text", rows=["Category", "Sub-Category"], cols=["Region"], label="Sales", mark_type="Text")]
async def pie(f):            return [await ws(f, "Pie", color="Category", size="Sales", mark_type="Pie")]
async def scatter(f):        return [await ws(f, "Scatter", rows=["Profit"], cols=["Sales"], detail=["Sub-Category"], color="Region", mark_type="Circle")]
async def gantt(f):          return [await ws(f, "Gantt", rows=["Category"], cols=["Sales"], mark_type="Gantt Bar")]
async def kpi(f):            return [await ws(f, "KPI", measure_filter=["Sales", "Profit"])]
async def map_polygon(f):    return [await ws(f, "Map", rows=["Latitude (generated)"], cols=["Longitude (generated)"], detail=["State/Province"], color="Sales", mark_type="Map")]


async def combo(f):
    return [await s.tableau_create_combo_chart(s.CreateComboChartInput(
        filepath=f, worksheet_name="Combo", datasource_name=DS, dimensions=["yr:Order Date:ok"],
        measure_1="Sales", measure_1_mark="Bar", measure_2="Profit", measure_2_mark="Line"))]


async def calc_field(f):
    return [await s.tableau_add_calculated_field(s.AddCalculatedFieldInput(
                filepath=f, datasource_name=DS, field_name="Profit Ratio X", formula="SUM([Profit])/SUM([Sales])", datatype="real")),
            await ws(f, "UsesCalc", rows=["Category"], cols=["Profit Ratio X"], mark_type="Bar")]


async def parameter(f):
    return [await s.tableau_add_parameter(s.AddParameterInput(
        filepath=f, param_name="Target X", datatype="real", current_value="100", domain_type="range",
        min_value="0", max_value="500", step_size="10"))]


async def filter_sort(f):
    return [await ws(f, "FS", rows=["Category"], cols=["Sales"], mark_type="Bar"),
            await s.tableau_add_worksheet_filter(s.AddWorksheetFilterInput(
                filepath=f, worksheet_name="FS", field_name="Region", filter_type="categorical", values=["West", "East"], datasource_name=DS)),
            await s.tableau_add_sort(s.AddSortInput(
                filepath=f, worksheet_name="FS", field_name="Category", direction="DESC", sort_type="field",
                sort_by_field="Sales", datasource_name=DS))]


async def ref_line(f):
    return [await ws(f, "RL", rows=["Category"], cols=["Sales"], mark_type="Bar"),
            await s.tableau_add_reference_line(s.AddReferenceLineInput(
                filepath=f, worksheet_name="RL", axis_field="Sales", formula="average", datasource_name=DS))]


async def totals(f):
    return [await ws(f, "Tot", rows=["Category"], cols=["Region"], label="Sales", mark_type="Text"),
            await s.tableau_add_totals(s.AddTotalsInput(filepath=f, worksheet_name="Tot", row_totals=True, col_totals=True))]


async def dashboard(f):
    return [await ws(f, "D1", rows=["Category"], cols=["Sales"], mark_type="Bar"),
            await ws(f, "D2", rows=["Region"], cols=["Profit"], mark_type="Bar"),
            await s.tableau_create_dashboard(s.CreateDashboardInput(
                filepath=f, dashboard_name="Dash", layout="horizontal",
                worksheets=[s.DashboardZoneInput(worksheet_name="D1"), s.DashboardZoneInput(worksheet_name="D2")])),
            await s.tableau_add_dashboard_filter(s.AddDashboardFilterInput(
                filepath=f, dashboard_name="Dash", worksheet_name="D1", field_name="Region"))]


async def dup_modify(f):
    return [await ws(f, "Src", rows=["Category"], cols=["Sales"], mark_type="Bar"),
            await s.tableau_duplicate_worksheet(s.DuplicateWorksheetInput(filepath=f, source_worksheet="Src", new_name="Copy1")),
            await s.tableau_modify_worksheet(s.ModifyWorksheetInput(filepath=f, worksheet_name="Copy1", mark_type="Line", title="Copied")),
            await s.tableau_set_mark_type(s.SetMarkTypeInput(filepath=f, worksheet_name="Src", mark_type="Gantt Bar"))]


async def set_bin_group(f):
    return [await s.tableau_add_set(s.AddSetInput(filepath=f, datasource_name=DS, set_name="Top Subs", field_name="Sub-Category",
                                                  top_n=5, top_direction="top", top_by_field="Sales")),
            await s.tableau_add_bin(s.AddBinInput(filepath=f, datasource_name=DS, field_name="Sales", bin_size=100.0, bin_name="Sales (bin) X")),
            await s.tableau_add_group(s.AddGroupInput(filepath=f, datasource_name=DS, group_name="Cat Group", field_name="Category",
                                                      groups={"Tech+Furn": ["Technology", "Furniture"]}))]


async def axis_title(f):
    return [await ws(f, "AT", rows=["Category"], cols=["Sales"], mark_type="Bar"),
            await s.tableau_set_axis(s.SetAxisInput(filepath=f, worksheet_name="AT", field_name="Sales", title="Sales (USD)", fixed_range_min=0, fixed_range_max=500000)),
            await s.tableau_set_worksheet_title(s.SetWorksheetTitleInput(filepath=f, worksheet_name="AT", title_text="My Title", font_size="14"))]


CASES = [bar, line, text_table, pie, scatter, gantt, kpi, map_polygon, combo, calc_field, parameter,
         filter_sort, ref_line, totals, dashboard, dup_modify, set_bin_group, axis_title]


def ok(r):
    r = str(r)
    return not r.lstrip().startswith(("Error", "❌")) and not re.search("Could not|not found", r[:80])


async def run_case(case, src, tmp):
    f = os.path.join(tmp, case.__name__ + ".twbx")
    shutil.copy(src, f)
    t0 = time.time()
    try:
        results = await case(f)
    except Exception as e:                       # noqa: BLE001
        return "TOOL-CRASH", f"{type(e).__name__}: {e}"
    bad = [r for r in results if not ok(r)]
    if bad:
        first = str(bad[0]).splitlines()[0][:200]
        return ("UNSUPPORTED" if "not supported" in first else "TOOL-ERROR"), first
    sv = await s.tableau_save_workbook(s.SaveWorkbookInput(filepath=f, create_backup=False))
    if not sv.startswith("Workbook saved"):
        return "SAVE-REFUSED", sv.replace("\n", " ")[:300]
    r = await asyncio.to_thread(tv.verify, f, 75)
    if r["status"] == "loaded":
        return "PASS", f"loaded in {r['seconds']}s"
    msgs = "; ".join(f"{e['error']} [{e.get('near')}]" for e in r.get("errors", [])[:3]) or r.get("message") or r["status"]
    return "TABLEAU-" + r["status"].upper(), msgs[:300]


async def main(src, only):
    tmp = tempfile.mkdtemp(prefix="suite_")
    rows = []
    for case in CASES:
        if only and case.__name__ not in only:
            continue
        status, detail = await run_case(case, src, tmp)
        rows.append((case.__name__, status, detail))
        icon = {"PASS": "✅", "UNSUPPORTED": "➖"}.get(status, "❌")
        print(f"{icon} {case.__name__:14} {status:16} {detail}", flush=True)
    with open(os.path.join(HERE, "RESULTS.md"), "w", encoding="utf-8") as fh:
        fh.write(f"# Reference suite results ({time.strftime('%Y-%m-%d %H:%M')})\n\n| case | status | detail |\n|---|---|---|\n")
        for n, st, d in rows:
            fh.write(f"| {n} | {st} | {d.replace('|', '/')} |\n")
    ran = [r for r in rows if r[1] != "UNSUPPORTED"]
    print(f"\n{sum(r[1] == 'PASS' for r in ran)}/{len(ran)} passed ({len(rows) - len(ran)} unsupported) -> tests/RESULTS.md")
    return all(r[1] == "PASS" for r in ran)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main(sys.argv[1], set(sys.argv[2:]))) else 1)

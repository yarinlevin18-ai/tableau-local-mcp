"""Editing tools do what they report, or change nothing. Real server code, no Tableau needed.
   .venv/bin/python -m pytest tests/test_edit_tools.py
"""
import asyncio, os, sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import server as s

FIELDS = [("Category", "string", "dimension", "nominal"), ("Region", "string", "dimension", "nominal"),
          ("Order Date", "date", "dimension", "ordinal"), ("Sales", "real", "measure", "quantitative"),
          ("Sales Tax", "real", "measure", "quantitative"), ("Profit", "real", "measure", "quantitative")]
COLS = "".join(f"<column caption='{n}' datatype='{d}' name='[{n}]' role='{r}' type='{t}'/>" for n, d, r, t in FIELDS)


def source(name, conns=1):
    named = "".join(f"<named-connection caption='c{i}' name='n{i}'><connection class='sqlserver' server='old{i}'/>"
                    "</named-connection>" for i in range(conns))
    return (f"<datasource caption='{name}' inline='true' name='federated.{name}' version='18.1'><connection class='federated'>"
            f"<named-connections>{named}</named-connections></connection>{COLS}</datasource>")


SHEET = ("<worksheet name='Base'><table><view><datasources/><aggregation value='true'/></view><style/><panes><pane><view>"
         "<breakdown value='auto'/></view><mark class='Automatic'/></pane></panes><rows/><cols/></table>"
         "<simple-id uuid='{11111111-1111-1111-1111-111111111111}'/></worksheet>")


@pytest.fixture
def book(tmp_path):
    def make(*sources):
        p = tmp_path / f"w{len(list(tmp_path.iterdir()))}.twb"
        p.write_text("<?xml version='1.0' encoding='utf-8'?>\n<workbook version='18.1' source-build='2026.3.0' source-platform='mac' "
                     "xmlns:user='http://www.tableausoftware.com/xml/user'><datasources>" + "".join(sources or [source("D")]) +
                     "</datasources><worksheets>" + SHEET + "</worksheets><windows><window class='worksheet' name='Base'><cards/>"
                     "<simple-id uuid='{22222222-2222-2222-2222-222222222222}'/></window></windows></workbook>", encoding="utf-8")
        return str(p)
    return make


def call(tool, model, path, **kw):
    return asyncio.run(getattr(s, "tableau_" + tool)(getattr(s, model)(filepath=path, **kw)))


def done(r):
    assert s._DONE.match(r), r
    return r


def save(path):
    r = asyncio.run(s.tableau_save_workbook(s.SaveWorkbookInput(filepath=path)))
    assert r.startswith("Workbook saved"), r


def root(path):
    return s._parse_workbook(path).getroot()


def xml(path):
    return s.etree.tostring(root(path))


def sheet(path, name="W", **kw):
    done(call("create_worksheet", "CreateWorksheetInput", path, worksheet_name=name, datasource_name="D",
              **{"rows": ["Category"], "cols": ["Sales"], **kw}))


def dashboard(path, name="Dash"):
    done(call("create_dashboard", "CreateDashboardInput", path, dashboard_name=name,
              worksheets=[s.DashboardZoneInput(worksheet_name="Base")]))


def wfilter(path, field="Category", **kw):
    return call("add_worksheet_filter", "AddWorksheetFilterInput", path, worksheet_name="W", field_name=field,
                **{"filter_type": "categorical", "mode": "all", **kw})


# ---- all or nothing ----------------------------------------------------------------------------
@pytest.mark.parametrize("tool, model, kw", [
    ("add_worksheet_filter", "AddWorksheetFilterInput", dict(worksheet_name="W", field_name="Category", filter_type="bad", mode="all")),
    ("add_worksheet_filter", "AddWorksheetFilterInput", dict(worksheet_name="W", field_name="Category", filter_type="categorical", mode="include")),
    ("add_sort", "AddSortInput", dict(worksheet_name="W", field_name="Category", direction="BAD")),
    ("add_sort", "AddSortInput", dict(worksheet_name="W", field_name="Category", sort_type="manual")),
    ("add_set", "AddSetInput", dict(set_name="S", field_name="Category")),
    ("apply_theme", "ApplyThemeInput", dict(theme_name="x")),
    ("create_combo_chart", "CreateComboChartInput", dict(worksheet_name="C", dimensions=["Category"], measure_1="Sales", measure_2="Profit", measure_2_mark="nope")),
    ("add_action", "AddActionInput", dict(dashboard_name="Dash", action_name="A", action_type="url", source_worksheets=["Base"])),
    ("add_action", "AddActionInput", dict(dashboard_name="Dash", action_name="A", action_type="filter", source_worksheets=["Base"], field_mappings={"Category": "Region"})),
    ("rename_dashboard", "RenameDashboardInput", dict(old_name="Dash", new_name="Dash2")),
    ("add_reference_line", "AddReferenceLineInput", dict(worksheet_name="W", axis_field="Sales", formula="custom")),
    ("modify_worksheet", "ModifyWorksheetInput", dict(worksheet_name="W", add_rows=["Region", "No Such Field"])),
    # the result of these is not in Tableau's file format, so the next save would have been refused
    ("add_reference_line", "AddReferenceLineInput", dict(worksheet_name="W", axis_field="Sales", fill_above="#ff0000")),
    ("add_annotation", "AddAnnotationInput", dict(worksheet_name="W", text="hi")),
    ("add_table_calculation", "AddTableCalculationInput", dict(field_name="T", formula="INDEX()", addressing="Category")),
    ("add_relative_date_filter", "AddRelativeDateFilterInput", dict(worksheet_name="W", field_name="Order Date", period_type="months", range_type="current")),
    ("set_legend", "SetLegendInput", dict(worksheet_name="W")),
    ("set_worksheet_size", "SetWorksheetSizeInput", dict(worksheet_name="W")),
])
def test_failed_edit_changes_nothing(book, tool, model, kw):
    p = book(); sheet(p); dashboard(p); dashboard(p, "Dash2")
    done(wfilter(p))
    done(call("add_sort", "AddSortInput", p, worksheet_name="W", field_name="Category"))
    done(call("set_worksheet_format", "SetWorksheetFormatInput", p, worksheet_name="W", font_color="#111111"))
    before = xml(p)
    r = call(tool, model, p, **kw)
    assert not s._DONE.match(r), r
    assert xml(p) == before
    save(p)


# ---- the right thing is changed ----------------------------------------------------------------
def test_excluded_values_are_excluded(book):
    p = book()
    done(call("add_datasource_filter", "AddDatasourceFilterInput", p, field_name="Region", exclude_values=["West", "East"]))
    f = root(p).find("datasources/datasource/filter/groupfilter")
    assert f.get("function") == "except" and f[0].get("function") == "level-members"
    assert [m.get("member") for m in f[1]] == ['"West"', '"East"']
    save(p)


def test_datasource_range_filter_can_be_saved(book):
    p = book()
    done(call("add_datasource_filter", "AddDatasourceFilterInput", p, field_name="Sales", min_value="100"))
    assert root(p).findtext("datasources/datasource/filter/min") == "100"
    save(p)


def test_removing_a_filter_leaves_similar_names(book):
    p = book(); sheet(p)
    for f in ("Sales", "Sales Tax"):
        done(wfilter(p, f, filter_type="quantitative", mode="min", min_value="1"))
    done(call("remove_worksheet_filter", "RemoveWorksheetFilterInput", p, worksheet_name="W", field_name="sales"))
    assert [f.get("column") for f in root(p).iter("filter")] == ["[federated.D].[sum:Sales Tax:qk]"]
    save(p)


def test_datasource_filter_removal_asks_which_datasource(book):
    p = book(source("D"), source("E"))
    for d in "DE":
        done(call("add_datasource_filter", "AddDatasourceFilterInput", p, datasource_name=d, field_name="Region", include_values=["West"]))
    r = call("remove_datasource_filter", "RemoveDatasourceFilterInput", p, field_name="Region")
    assert not s._DONE.match(r) and len(root(p).findall("datasources/datasource/filter")) == 2
    done(call("remove_datasource_filter", "RemoveDatasourceFilterInput", p, field_name="Region", datasource_name="E"))
    assert root(p).find("datasources/datasource[@name='federated.D']/filter") is not None
    assert root(p).find("datasources/datasource[@name='federated.E']/filter") is None


def test_connection_change_reaches_the_real_connection(book):
    p = book()
    assert "old0" in done(call("modify_connection", "ModifyConnectionInput", p, server="new"))
    c = root(p).find("datasources/datasource/connection")
    assert c.get("server") is None and c.find("named-connections/named-connection/connection").get("server") == "new"
    r = call("modify_connection", "ModifyConnectionInput", book(source("D", conns=2)), server="new")
    assert "c0, c1" in r and r.startswith("Error")


def test_similar_field_names_get_their_own_internal_name(book):
    p = book()
    for n in ("A-B", "A B", "A/B"):
        done(call("add_calculated_field", "AddCalculatedFieldInput", p, field_name=n, formula="1", datatype="integer"))
        done(call("add_table_calculation", "AddTableCalculationInput", p, field_name="T " + n, formula="INDEX()"))
    names = [c.get("name") for c in root(p).findall("datasources/datasource/column")]
    assert len(names) == len(set(names))
    save(p)


def test_sort_can_be_removed(book):
    p = book(); sheet(p)
    for kw in (dict(), dict(sort_type="field", sort_by_field="Sales"), dict(sort_type="manual", manual_order=["B", "A"])):
        done(call("add_sort", "AddSortInput", p, worksheet_name="W", field_name="Category", **kw))
        assert "Removed 1" in call("remove_sort", "RemoveSortInput", p, worksheet_name="W", field_name="Category")
    save(p)


@pytest.mark.parametrize("shelf, tag", [("color", "color"), ("size", "size"), ("label", "text"), ("detail", "lod"),
                                        ("shape", "shape"), ("tooltip", "tooltip")])
def test_encodings(book, shelf, tag):
    p = book(); sheet(p)
    for field in ("Region", "Profit"):
        done(call("add_encoding", "AddEncodingInput", p, worksheet_name="W", encoding_type=shelf, field_name=field))
    enc = root(p).find("worksheets/worksheet[@name='W']/table/panes/pane/encodings")
    assert len(enc.findall(tag)) == (2 if shelf in ("detail", "tooltip") else 1)
    save(p)
    done(call("remove_encoding", "RemoveEncodingInput", p, worksheet_name="W", encoding_type=shelf))
    assert not list(root(p).iter(tag))
    save(p)


def test_added_shelf_fields_are_declared(book):
    p = book(); sheet(p)
    done(call("modify_worksheet", "ModifyWorksheetInput", p, worksheet_name="W", add_rows=["Region"], add_cols=["Profit"]))
    t = root(p).find("worksheets/worksheet[@name='W']/table")
    assert t.findtext("rows") == "([federated.D].[none:Category:nk] / [federated.D].[none:Region:nk])"
    declared = {c.get("name") for c in t.iter("column-instance")}
    assert {"[none:Region:nk]", "[sum:Profit:qk]"} <= declared
    save(p)


def test_combo_chart_finds_the_only_datasource(book):
    p = book()
    done(call("create_combo_chart", "CreateComboChartInput", p, worksheet_name="C", dimensions=["Category"], measure_1="Sales", measure_2="Profit"))
    save(p)


def test_theme_replaces_only_what_it_sets(book):
    p = book(); sheet(p)
    done(call("set_worksheet_format", "SetWorksheetFormatInput", p, worksheet_name="W", background_color="#eeeeee",
              font_color="#111111", header_font_color="#222222"))
    done(call("apply_theme", "ApplyThemeInput", p, theme_name="x", worksheet_names=["W"], font_family="Arial", text_color="#333333"))
    got = {(f.getparent().get("element"), f.get("attr")): f.get("value") for f in root(p).iter("format")}
    assert got["worksheet", "background-color"] == "#eeeeee" and got["header", "color"] == "#222222"
    assert got["cell", "color"] == "#333333"
    save(p)


def test_dashboard_edits_can_be_saved(book):
    p = book(); dashboard(p); save(p)
    done(call("modify_dashboard", "ModifyDashboardInput", p, dashboard_name="Dash", title="New title"))
    assert root(p).findtext("dashboards/dashboard/layout-options/title/formatted-text/run") == "New title"
    for kw in (dict(size_type="automatic"), dict(size_type="fixed", width=1200, height=800)):
        done(call("set_dashboard_size", "SetDashboardDeviceInput", p, dashboard_name="Dash", **kw))
    assert root(p).find("dashboards/dashboard/size").get("sizing-mode") == "fixed"
    done(call("build_layout_tree", "BuildLayoutTreeInput", p, dashboard_name="Dash", layout_tree={
        "type": "vert", "children": [{"type": "text", "text": "hi"}, {"type": "horz", "children": [
            {"type": "worksheet", "name": "Base", "w": 70000}, {"type": "text", "text": "x"}]}]}))
    zones = [tuple(int(z.get(k)) for k in "xywh") for z in root(p).iter("zone")]
    assert zones == [(0, 0, 100000, 100000), (0, 0, 100000, 50000), (0, 50000, 100000, 50000),
                     (0, 50000, 70000, 50000), (50000, 50000, 50000, 50000)]
    save(p)


# ---- reading -----------------------------------------------------------------------------------
def test_listings(book):
    p = book(); sheet(p)
    done(call("add_calculated_field", "AddCalculatedFieldInput", p, field_name="X", formula="1", datatype="integer"))
    r = call("read_workbook_structure", "ReadWorkbookInput", p)
    assert "Datasources (1)" in r and "Calculated fields: 1" in r
    done(call("add_set", "AddSetInput", p, set_name="Top", field_name="Category", top_n=3, top_by_field="Sales"))
    r = call("list_sets", "DatasourceSelector", p)
    assert "**Field:** [Category]" in r and "SUM([Sales])" in r

"""Security and data-safety checks on the real server code. Needs the packages in requirements.txt,
not Tableau.   .venv/bin/python -m pytest tests/test_security.py
"""
import asyncio, os, sys, time, zipfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import safety
import schema_check
import server as s
import tableau_verify
import wb_guard

TWB = (
    "<?xml version='1.0' encoding='utf-8'?>\n"
    "<workbook version='18.1' source-build='2026.3.0 (20263.26.0000.0000)' source-platform='mac' "
    "xmlns:user='http://www.tableausoftware.com/xml/user'>"
    "<datasources><datasource caption='D' inline='true' name='federated.1' version='18.1'>"
    "<connection class='federated'/>"
    "<column caption='Sales' datatype='real' name='[Sales]' role='measure' type='quantitative'/>"
    "<column caption='Category' datatype='string' name='[Category]' role='dimension' type='nominal'/>"
    "</datasource></datasources>"
    "<worksheets><worksheet name='{sheet}'><table><view><datasources/><aggregation value='true'/></view>"
    "<style/><panes><pane><view><breakdown value='auto'/></view><mark class='Automatic'/></pane></panes>"
    "<rows/><cols/></table></worksheet></worksheets></workbook>"
)


def run(coro):
    return asyncio.run(coro)


def twb(path, sheet="Sheet"):
    path.write_text(TWB.format(sheet=sheet), encoding="utf-8")
    return str(path)


def twbx(path, sheet="Sheet", inner="book.twb", files=()):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Data/", b"")
        z.writestr(inner, TWB.format(sheet=sheet))
        for name, data in files:
            z.writestr(name, data)
    return str(path)


def sheets(path):
    return run(s.tableau_list_worksheets(s.ListWorksheetsInput(filepath=path)))


def edit(path, title="Edited"):
    name = s._parse_workbook(path).getroot().find("worksheets/worksheet").get("name")
    r = run(s.tableau_set_worksheet_title(s.SetWorksheetTitleInput(filepath=path, worksheet_name=name, title_text=title)))
    assert r.startswith("✅"), r


def save(path, **kw):
    return run(s.tableau_save_workbook(s.SaveWorkbookInput(filepath=path, **kw)))


# ---- XML -------------------------------------------------------------------------------------
@pytest.mark.parametrize("dtd, body", [
    ("<!ENTITY e SYSTEM 'file://{secret}'>", "&e;"),
    ("<!ENTITY e 'inline'>", "&e;"),
    ("<!ENTITY % p SYSTEM 'file://{secret}'> %p;", ""),
    ("<!ENTITY a 'aaaaaaaaaa'><!ENTITY b '&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;'><!ENTITY e '&b;&b;&b;&b;&b;&b;'>", "&e;"),
])
def test_doctype_is_refused(tmp_path, dtd, body):
    secret = tmp_path / "secret.txt"; secret.write_text("CANARY")
    f = tmp_path / "x.twb"
    f.write_text(f"<!DOCTYPE w [{dtd.format(secret=secret)}]><workbook><worksheet name='a'>{body}</worksheet></workbook>")
    r = sheets(str(f))
    assert r.startswith("Error") and "CANARY" not in r


# ---- .twbx archives --------------------------------------------------------------------------
@pytest.mark.parametrize("style", ["absolute", "dotdot", "backslash"])
@pytest.mark.parametrize("ext", [".twb", ".hyper"])
def test_archive_names_never_reach_the_disk(tmp_path, style, ext):
    victim = tmp_path / f"private{ext}"
    victim.write_text(TWB.format(sheet="PRIVATE"))
    name = {"absolute": str(victim), "dotdot": "../" * 20 + str(victim).lstrip("/"),
            "backslash": "..\\..\\private" + ext}[style]
    if ext == ".twb":
        r = sheets(twbx(tmp_path / "evil.twbx", inner=name))
        assert r.startswith("Error") and "PRIVATE" not in r
    else:
        p = twbx(tmp_path / "evil.twbx", files=[(name, b"x")])
        with pytest.raises(ValueError, match="unsafe entry name"):
            s._resolve_hyper_path(p)


def test_oversized_xml_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(safety, "MAX_TWB_BYTES", 100)
    assert "too large" in sheets(twbx(tmp_path / "big.twbx"))
    assert "too large" in sheets(twb(tmp_path / "big.twb"))


def test_extract_that_would_fill_the_disk_is_refused(tmp_path, monkeypatch):
    p = twbx(tmp_path / "a.twbx", files=[("Data/x.hyper", b"0" * 1000)])
    monkeypatch.setattr(safety, "MIN_FREE_BYTES", 1 << 62)
    with pytest.raises(ValueError, match="disk space"):
        s._resolve_hyper_path(p)
    assert not [d for d in s._temp_dirs if "tableau_hyper_" in d and os.listdir(d) == []]


def test_two_workbooks_in_one_archive_are_refused(tmp_path):
    p = twbx(tmp_path / "two.twbx", files=[("other.twb", TWB.format(sheet="Hidden"))])
    assert "exactly one .twb" in sheets(p)
    p = twbx(tmp_path / "finder.twbx", files=[("__MACOSX/._book.twb", b"junk")])
    assert "**Sheet**" in sheets(p)


def test_only_workbooks_are_parsed(tmp_path):
    f = tmp_path / "config.xml"; f.write_text("<workbook><worksheet name='a'/></workbook>")
    assert "must be a .twb or .twbx" in sheets(str(f))


def test_extract_is_read_again_after_the_workbook_changes(tmp_path):
    p = twbx(tmp_path / "a.twbx", files=[("Data/x.hyper", b"OLD")])
    first = s._resolve_hyper_path(p)
    assert open(first, "rb").read() == b"OLD" and s._resolve_hyper_path(p) == first
    time.sleep(0.02); twbx(tmp_path / "a.twbx", files=[("Data/x.hyper", b"NEW")])
    second = s._resolve_hyper_path(p)
    assert open(second, "rb").read() == b"NEW" and not os.path.exists(first)
    s._remove_temp_dirs()
    assert not os.path.exists(second)


# ---- saving ----------------------------------------------------------------------------------
def test_saved_twbx_is_complete(tmp_path):
    p = twbx(tmp_path / "a.twbx", files=[("Data/x.hyper", os.urandom(3_000_000)), ("Image/i.png", b"PNG")])
    before = {i.filename: i.CRC for i in zipfile.ZipFile(p).infolist() if i.filename != "book.twb"}
    os.chmod(p, 0o640); edit(p)
    assert save(p).startswith("Workbook saved")
    z = zipfile.ZipFile(p)
    assert z.testzip() is None and {i.filename: i.CRC for i in z.infolist() if i.filename != "book.twb"} == before
    assert b"Edited" in z.read("book.twb")
    if os.name == "posix":
        assert os.stat(p).st_mode & 0o777 == 0o640
    assert sorted(f.suffix for f in tmp_path.iterdir()) == [".bak", ".twbx"]


def test_saving_over_another_workbook_keeps_the_edited_workbooks_data(tmp_path):
    a = twbx(tmp_path / "a.twbx", "A", files=[("Data/x.csv", b"DATA-OF-A")])
    b = twbx(tmp_path / "b.twbx", "B", files=[("Data/x.csv", b"DATA-OF-B"), ("Data/only-b.csv", b"B")])
    edit(a)
    r = save(a, output_path=b)
    assert r.startswith("Workbook saved") and "Backup created" in r
    z = zipfile.ZipFile(b)
    assert z.read("Data/x.csv") == b"DATA-OF-A" and "Data/only-b.csv" not in z.namelist()
    backup = next(tmp_path.glob("b.twbx.*.bak"))
    assert zipfile.ZipFile(backup).read("Data/x.csv") == b"DATA-OF-B"


def test_another_workbook_is_not_replaced_without_a_backup(tmp_path):
    a, b = twb(tmp_path / "a.twb", "A"), twb(tmp_path / "b.twb", "MINE")
    edit(a)
    assert "different workbook" in save(a, output_path=b, create_backup=False)
    assert "MINE" in open(b).read()
    assert save(a, output_path=b, create_backup=False, force=True).startswith("Workbook saved")
    assert "MINE" in next(tmp_path.glob("b.twb.*.bak")).read_text()


@pytest.mark.parametrize("via", ["output_path", "symlinked folder", "dotted path"])
def test_manual_changes_are_never_overwritten_silently(tmp_path, via):
    real = tmp_path / "real"; real.mkdir()
    folder = real
    if via == "symlinked folder":          # what /tmp and /var are on macOS
        folder = tmp_path / "link"
        try:
            folder.symlink_to(real, target_is_directory=True)
        except OSError:
            pytest.skip("no symlinks here")
    p = twb(folder / "w.twb", "One")
    edit(p)
    time.sleep(0.02); twb(real / "w.twb", "MY-MANUAL-WORK")
    out = os.path.join(str(folder), "..", folder.name, "w.twb") if via == "dotted path" else p
    assert "changed on disk" in save(p, output_path=out)
    assert "MY-MANUAL-WORK" in open(p).read()
    # force=true may replace it, but never without keeping a copy and saying so
    r = save(p, output_path=out, create_backup=False, force=True)
    assert r.startswith("Workbook saved") and "replaced changes" in r
    assert any("MY-MANUAL-WORK" in b.read_text() for b in real.glob("*.bak"))


def test_change_during_the_checks_is_noticed(tmp_path, monkeypatch):
    p = twb(tmp_path / "w.twb"); edit(p)
    check = wb_guard.validate_tree

    def slow(*a):
        r = check(*a); time.sleep(0.02); twb(tmp_path / "w.twb", "MY-MANUAL-WORK"); return r
    monkeypatch.setattr(wb_guard, "validate_tree", slow)
    assert "changed on disk" in save(p) and "MY-MANUAL-WORK" in open(p).read()


def test_failed_write_leaves_the_original(tmp_path, monkeypatch):
    p = twbx(tmp_path / "a.twbx", files=[("Data/x.csv", b"1")]); before = open(p, "rb").read(); edit(p)
    monkeypatch.setattr(safety, "copy_member", lambda *a: 1 / 0)
    assert save(p, create_backup=False).startswith("Error saving workbook")
    assert open(p, "rb").read() == before and [f.name for f in tmp_path.iterdir()] == ["a.twbx"]


def test_backups_do_not_overwrite_each_other(tmp_path):
    p = twb(tmp_path / "w.twb", "One")
    assert len({s._backup(p) for _ in range(4)}) == 4


@pytest.mark.parametrize("ext", ["twbx", "TWBX"])
def test_file_type_follows_the_name(tmp_path, ext):
    p = twb(tmp_path / "a.twb"); edit(p)
    assert "can't be saved as a .twbx" in save(p, output_path=str(tmp_path / f"b.{ext}"))
    p = twbx(tmp_path / "c.twbx", files=[("Data/x.csv", b"DATA")]); edit(p)
    out = tmp_path / f"d.{ext}"
    assert save(p, output_path=str(out)).startswith("Workbook saved")
    assert zipfile.ZipFile(out).read("Data/x.csv") == b"DATA"
    edit(p)
    assert "holds no data" in save(p, output_path=str(tmp_path / f"e.{ext[:3]}"))


# ---- the check against Tableau's rules ---------------------------------------------------------
def test_invalid_workbook_is_not_saved(tmp_path):
    p = twb(tmp_path / "w.twb"); before = open(p).read()
    s.etree.SubElement(s._parse_workbook(p).getroot(), "nonsense")
    assert "Tableau would reject" in save(p) and open(p).read() == before


@pytest.mark.parametrize("breakage", ["crash", "missing schema"])
def test_no_save_when_the_check_cannot_run(tmp_path, monkeypatch, breakage):
    p = twb(tmp_path / "w.twb"); before = open(p).read(); edit(p)
    if breakage == "crash":
        monkeypatch.setattr(schema_check, "schema_errors", lambda root: 1 / 0)
    else:
        monkeypatch.setattr(schema_check, "XSD_PATH", str(tmp_path / "gone.xsd"))
        monkeypatch.setattr(schema_check, "_schema", None)
    assert "could not run" in save(p) and open(p).read() == before
    assert save(p, force=True).startswith("Workbook saved")


# ---- small ones ------------------------------------------------------------------------------
@pytest.mark.parametrize("pid", [0, 1, -1, "-1", None, "12; rm", True])
def test_only_a_real_process_id_is_closed(monkeypatch, pid):
    monkeypatch.setattr(tableau_verify.subprocess, "run", lambda *a, **k: pytest.fail("ran " + str(a)))
    with pytest.raises(ValueError):
        tableau_verify._terminate(pid)


def test_a_tableau_left_open_is_mentioned():
    r = {"status": "loaded", "errors": [], "closed": False, "note": "Tableau was left open."}
    assert "left open" in tableau_verify.format_result("w.twb", r)


def test_shelves_resolve_plain_columns(tmp_path):
    p = twb(tmp_path / "w.twb")
    run(s.tableau_reorder_shelves(s.ReorderShelvesInput(filepath=p, worksheet_name="Sheet", rows=["Category"], cols=["Sales"])))
    t = s._parse_workbook(p).getroot().find("worksheets/worksheet/table")
    assert t.findtext("rows") == "[federated.1].[none:Category:nk]" and t.findtext("cols") == "[federated.1].[sum:Sales:qk]"


def test_axis_range_is_not_reported_as_done(tmp_path):
    p = twb(tmp_path / "w.twb")
    r = run(s.tableau_set_axis(s.SetAxisInput(filepath=p, worksheet_name="Sheet", field_name="Sales", fixed_range_min=0)))
    assert r.startswith("Error") and "not supported" in r


def test_names_with_quotes(tmp_path):
    p = tmp_path / "w.twb"
    p.write_text(TWB.format(sheet="S").replace("</workbook>", "<windows/></workbook>"))
    p = str(p)
    for name in ("Bob's", 'say "hi"'):
        assert run(s.tableau_create_dashboard(s.CreateDashboardInput(filepath=p, dashboard_name=name))).startswith("✅")
        assert run(s.tableau_build_layout_tree(s.BuildLayoutTreeInput(
            filepath=p, dashboard_name=name, layout_tree={"type": "vert"}))).startswith("Successfully")


# ---- Findings from the CodeRabbit review of the whole codebase ---------------------------------
@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_output_link_to_another_kind_of_file(tmp_path):
    p = twb(tmp_path / "a.twb"); edit(p)
    (tmp_path / "config.xml").write_text("keep"); os.symlink(tmp_path / "config.xml", tmp_path / "export.twb")
    assert "after following links" in save(p, output_path=str(tmp_path / "export.twb"))
    assert (tmp_path / "config.xml").read_text() == "keep"


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_backup_never_writes_through_a_link(tmp_path, monkeypatch):
    p = twb(tmp_path / "a.twb"); (tmp_path / "victim").write_text("keep")

    class Clock(s.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 1)
    monkeypatch.setattr(s, "datetime", Clock)
    os.symlink(tmp_path / "victim", p + ".20260101_000000.bak")
    backup = s._backup(p)
    assert (tmp_path / "victim").read_text() == "keep"
    assert backup.endswith("_1.bak") and open(backup).read() == open(p).read()


@pytest.mark.parametrize("existed", [False, True])
def test_file_written_by_others_during_save_as_is_kept(tmp_path, monkeypatch, existed):
    p = twb(tmp_path / "a.twb"); out = tmp_path / "b.twb"
    if existed:
        twb(out, sheet="Old")
    edit(p)
    write = s._write_beside

    def slow(*a):
        tmp = write(*a); out.write_text("written by another program"); return tmp
    monkeypatch.setattr(s, "_write_beside", slow)
    assert "another program" in save(p, output_path=str(out))
    assert out.read_text() == "written by another program"
    assert not [f for f in os.listdir(tmp_path) if f.endswith(".tmp")]


def test_existing_marks_and_view_children_the_schema_allows(tmp_path):
    p = tmp_path / "a.twb"
    p.write_text(TWB.format(sheet="S").replace("class='Automatic'", "class='Heatmap'")
                 .replace("<aggregation value='true'/>", "<aggregation value='true'/><calcs-on-densified-marks/>"))
    edit(str(p))
    r = save(str(p))
    assert "mark class" not in r and "<aggregation>" not in r


def test_schema_error_names_the_right_sheet_on_one_line():
    ws = "<worksheet name='{}'><table><view><datasources/><aggregation value='true'/></view><style/><panes>" \
         "<pane><view><breakdown value='auto'/></view><mark class='{}'/></pane></panes><rows/><cols/></table></worksheet>"
    xml = TWB.format(sheet="x")
    head, tail = xml.split("<worksheets>")[0], "</worksheets></workbook>"
    root = schema_check.parse_workbook_xml((head + "<worksheets>" + ws.format("Bad", "Nope") + ws.format("Good", "Bar") + tail).encode()).getroot()
    hits = [e for e in schema_check.schema_errors(root) if "Nope" in e]
    assert hits and all("worksheet 'Bad'" in e for e in hits)


def log(tmp_path, monkeypatch, rows):
    import json
    with open(tmp_path / "log.txt", "w") as f:
        f.writelines('{"ts":"2030-01-01T00:00:%02d.000",%s\n' % (i, json.dumps(r)[1:]) for i, r in enumerate(rows))
    monkeypatch.setattr(tableau_verify, "LOG_DIR", str(tmp_path))
    return lambda path: tableau_verify._new_rows("2026", path, 0)


def test_verify_reads_only_its_own_workbook_in_the_log(tmp_path, monkeypatch):
    new_rows = log(tmp_path, monkeypatch, [
        {"pid": 5, "k": "x", "v": "argv[0]: Tableau"},
        {"pid": 5, "k": "open", "v": "FileOpen event /w/Other.twb"},
        {"pid": 5, "k": "end-workspace.open-workbook", "v": ""},
        {"pid": 5, "k": "open", "v": "FileOpen event /w/Book.twb"},
        {"pid": 6, "k": "open", "v": "FileOpen event /w/Book.twbx"},
    ])
    pid, rows = new_rows("/w/Book.twb")
    assert pid == 5 and "end-workspace.open-workbook" not in {r["k"] for r in rows}
    assert any("argv[0]" in r["v"] for r in rows)


def test_verify_leaves_tableau_open_when_two_opened_the_file(tmp_path, monkeypatch):
    new_rows = log(tmp_path, monkeypatch, [
        {"pid": p, "k": "x", "v": v} for p in (5, 6) for v in ("argv[0]: Tableau", "argv[1]: /w/Book.twb")])
    pid, rows = new_rows("/w/Book.twb")
    assert pid == 6 and not any("argv[0]" in r["v"] for r in rows)


def test_failed_close_and_setup_errors_are_reported(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(tableau_verify.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1))
    with pytest.raises(ValueError):
        tableau_verify._terminate(4321)
    r = tableau_verify.format_result("w.twb", {"status": "error", "message": "Tableau Desktop not found"})
    assert "Tableau Desktop not found" in r and "load errors" not in r


# ---- Findings from a second attack on the fixed code -------------------------------------------
def test_copy_never_mixes_two_versions_silently(tmp_path, monkeypatch):
    p = twbx(tmp_path / "a.twbx", files=[("Data/x.csv", b"OLD")]); edit(p)
    time.sleep(0.02); twbx(tmp_path / "a.twbx", files=[("Data/x.csv", b"NEW")])
    out = tmp_path / "c.twbx"
    assert "changed on disk" in save(p, output_path=str(out)) and not out.exists()
    assert "combined" in save(p, output_path=str(out), force=True)
    # the same when the original changes while the copy is being written
    p = twbx(tmp_path / "b.twbx", files=[("Data/x.csv", b"OLD")]); edit(p); write = s._write_beside

    def slow(*a):
        tmp = write(*a); time.sleep(0.02); twbx(tmp_path / "b.twbx", files=[("Data/x.csv", b"NEW")]); return tmp
    monkeypatch.setattr(s, "_write_beside", slow)
    assert "changed on disk" in save(p, output_path=str(tmp_path / "d.twbx")) and not (tmp_path / "d.twbx").exists()


def test_change_during_a_forced_save_is_kept(tmp_path, monkeypatch):
    p = twb(tmp_path / "w.twb"); edit(p); write = s._write_beside

    def slow(*a):
        tmp = write(*a); time.sleep(0.02); twb(tmp_path / "w.twb", "MY-MANUAL-WORK"); return tmp
    monkeypatch.setattr(s, "_write_beside", slow)
    assert "another program" in save(p, force=True) and "MY-MANUAL-WORK" in open(p).read()


@pytest.mark.parametrize("kind", [twb, twbx])
def test_change_that_keeps_size_and_time_is_noticed(tmp_path, kind):
    p = kind(tmp_path / ("w." + kind.__name__), "Sheet-A"); st = os.stat(p); edit(p)
    kind(tmp_path / ("w." + kind.__name__), "Sheet-B"); os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert os.stat(p).st_size == st.st_size
    assert "changed on disk" in save(p, create_backup=False)


def test_utf8_names_in_the_archive_survive(tmp_path):
    name = "Data/מכירות.csv"; stand_in = "Data/" + "x" * len("מכירות".encode()) + ".csv"
    p = twbx(tmp_path / "a.twbx", files=[(stand_in, b"1")])
    raw = open(p, "rb").read().replace(stand_in.encode(), name.encode()); open(p, "wb").write(raw)  # no UTF-8 flag
    edit(p)
    assert save(p).startswith("Workbook saved")
    assert name in zipfile.ZipFile(p).namelist()


def test_tiny_file_cannot_fill_the_memory(tmp_path):
    p = tmp_path / "bomb.twbx"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("w.twb", b"<w>" + b"<a/>" * (safety.MAX_XML_NODES + 1) + b"</w>")
    assert "too many elements" in sheets(str(p))


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_default_save_does_not_follow_a_link_to_another_kind_of_file(tmp_path):
    target = tmp_path / "settings.xml"; twb(target); before = target.read_text()
    p = tmp_path / "w.twb"; os.symlink(target, p); edit(str(p))
    assert "is a link to a file" in save(str(p)) and target.read_text() == before


def test_read_only_workbook_is_left_alone(tmp_path, monkeypatch):
    p = twb(tmp_path / "w.twb"); edit(p); before = open(p).read()
    monkeypatch.setattr(s.os, "access", lambda *a: False)  # chmod does not stop root
    assert "read-only" in save(p) and open(p).read() == before


def test_other_extracts_are_mentioned(tmp_path):
    from tableauhyperapi import Connection, CreateMode, HyperProcess, SqlType, TableDefinition, Telemetry
    h = str(tmp_path / "e.hyper")
    with HyperProcess(Telemetry.DO_NOT_SEND_USAGE_DATA_TO_TABLEAU, parameters={"log_config": ""}) as hp:
        with Connection(hp.endpoint, h, CreateMode.CREATE_AND_REPLACE) as c:
            c.catalog.create_table(TableDefinition("t", [TableDefinition.Column("a", SqlType.int())]))
    data = open(h, "rb").read()
    p = twbx(tmp_path / "a.twbx", files=[("Data/first.hyper", data), ("Data/second.hyper", data)])
    r = run(s.tableau_list_hyper_tables(s.HyperFileInput(filepath=p)))
    assert "packs 2 extracts" in r and "`Data/second.hyper`" in r


@pytest.mark.parametrize("rows", [
    [{"pid": 5, "k": "o", "v": "FileOpen event /w/{name}"}],                                     # already running
    [{"pid": 5, "k": "o", "v": "argv[0]: T"}, {"pid": 5, "k": "o", "v": "argv[1]: /Volumes/Bak/w/{name}"}],
])
def test_verify_never_closes_someone_elses_tableau(tmp_path, monkeypatch, rows):
    name = "Sales argv[0].twb"
    new_rows = log(tmp_path, monkeypatch, [{**r, "v": r["v"].replace("{name}", name)} for r in rows])
    pid, found = new_rows("/w/" + name)
    assert pid is None or not any(tableau_verify._is_startup_line(r) for r in found)

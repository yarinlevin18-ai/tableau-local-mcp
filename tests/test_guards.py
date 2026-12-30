"""Guards on tableau_save_workbook's output_path and tableau_query_hyper's SQL.
Runs anywhere, no Tableau or Hyper needed.   .venv/bin/python tests/test_guards.py   (or pytest)
"""
import os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import safety


def _refused(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except ValueError:
        return True
    return False


def test_output_path():
    root = tempfile.mkdtemp()
    wb_dir = os.path.join(root, "books"); os.makedirs(wb_dir)
    extra = os.path.join(root, "exports"); os.makedirs(extra)
    src = os.path.join(wb_dir, "a.twbx")
    assert safety.check_output_path(src, os.path.join(wb_dir, "copy.twbx"), allowed_dir="").endswith("copy.twbx")
    assert safety.check_output_path(src, os.path.join(wb_dir, "sub", "b.twb"), allowed_dir="")
    assert _refused(safety.check_output_path, src, os.path.join(wb_dir, "evil.py"), allowed_dir="")
    assert _refused(safety.check_output_path, src, os.path.join(root, "outside.twbx"), allowed_dir="")
    assert _refused(safety.check_output_path, src, os.path.join(wb_dir, "..", "outside.twb"), allowed_dir="")
    assert safety.check_output_path(src, os.path.join(extra, "c.twbx"), allowed_dir=extra)
    assert _refused(safety.check_output_path, src, os.path.join(root, "d.twbx"), allowed_dir=extra)
    # a symlink inside the folder that points outside it is refused
    link = os.path.join(wb_dir, "link")
    try:
        os.symlink(root, link)
    except (OSError, NotImplementedError):
        return
    assert _refused(safety.check_output_path, src, os.path.join(link, "e.twbx"), allowed_dir="")


def test_read_only_sql():
    ok = [
        'SELECT "Category", SUM("Sales") FROM "Extract"."Extract" GROUP BY "Category";',
        'with t as (select 1 as x) select x from t',
        '(SELECT 1)',
        "SELECT 'a; DROP TABLE x' AS s",
        'SELECT "Update", "Set" FROM "Extract"."Extract"',
        'SELECT 1 -- delete me later',
        'SELECT 1 OFFSET 2',
    ]
    for q in ok:
        assert not _refused(safety.check_read_only_sql, q), q
    bad = [
        'SELECT 1; DROP TABLE "Extract"."Extract"',
        'DELETE FROM "Extract"."Extract"',
        'UPDATE "Extract"."Extract" SET "Sales" = 0',
        'CREATE TABLE t AS SELECT 1',
        'WITH d AS (DELETE FROM "Extract"."Extract" RETURNING *) SELECT * FROM d',
        "SELECT * FROM external('/etc/passwd')",
        'SELECT * INTO t2 FROM "Extract"."Extract"',
        "COPY t TO '/tmp/x.csv'",
        'SELECT 1 /* unterminated',
        "SELECT 'unterminated",
        'SELECT 1;/* */ DROP TABLE t',
    ]
    for q in bad:
        assert _refused(safety.check_read_only_sql, q), q
    assert safety.check_read_only_sql("SELECT 1 ;; ") == "SELECT 1"


if __name__ == "__main__":
    fails = []
    for t in (test_output_path, test_read_only_sql):
        try:
            t(); print("PASS " + t.__name__)
        except AssertionError as e:
            print(f"FAIL {t.__name__}  {e}"); fails.append(t.__name__)
    sys.exit(1 if fails else 0)

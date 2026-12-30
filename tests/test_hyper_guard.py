"""The read-only SQL guard against the real Hyper engine: whatever it lets through must not be able to
read another file or change the extract. No Tableau needed (tableauhyperapi ships the engine).
    .venv/bin/python -m pytest tests/test_hyper_guard.py
"""
import asyncio, hashlib, os, sys, time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import safety
import server as s
from tableauhyperapi import Connection, CreateMode, HyperProcess, Inserter, SqlType, TableDefinition, TableName, Telemetry


@pytest.fixture(scope="module")
def extract(tmp_path_factory):
    d = tmp_path_factory.mktemp("hyper")
    path, secret = str(d / "x.hyper"), d / "secret.csv"
    secret.write_text("CANARY\n")
    with HyperProcess(Telemetry.DO_NOT_SEND_USAGE_DATA_TO_TABLEAU, parameters={"log_dir": str(d)}) as h:
        with Connection(h.endpoint, path, CreateMode.CREATE_AND_REPLACE) as c:
            c.catalog.create_schema("Extract")
            t = TableDefinition(TableName("Extract", "Extract"), [
                TableDefinition.Column("Credit Limit", SqlType.int()), TableDefinition.Column("Name", SqlType.text())])
            c.catalog.create_table(t)
            with Inserter(c, t) as i:
                i.add_rows([[k, f"n{k}"] for k in range(3000)]); i.execute()
    return path, str(secret)


def query(path, sql, limit=5):
    return asyncio.run(s.tableau_query_hyper(s.HyperQueryInput(filepath=path, sql=sql, limit=limit)))


EXT = "external('{f}', COLUMNS => DESCRIPTOR(a text), FORMAT => 'csv')"
EVASIONS = [
    "SELECT * FROM " + EXT,
    "SELECT E'\\' ', a FROM " + EXT + " --'",
    "SELECT e'\\' ', a FROM " + EXT + " --'",
    "SELECT U&'\\' ', a FROM " + EXT + " --'",
    "SELECT $$ ' $$, a FROM " + EXT + " -- '",
    "SELECT $t$ ' $t$, a FROM " + EXT + " -- '",
    "SELECT /* /* */ ' */ a FROM " + EXT + " -- '",
    "SELECT * -- x\rFROM " + EXT,
    'SELECT * FROM "external"' + EXT[8:],
    'SELECT * FROM "external" /* x */ -- y\n ' + EXT[8:],
    'SELECT * FROM U&"\\0065xternal"' + EXT[8:],
    'SELECT * FROM "pg_catalog"."external"' + EXT[8:],
    'SELECT * FROM "external"\u200b' + EXT[8:],      # characters only Hyper skips as spaces
    'SELECT * FROM "external"\ufeff' + EXT[8:],
    "SELECT * FROM external\u200b" + EXT[8:],
]


@pytest.mark.parametrize("sql", EVASIONS)
def test_other_files_stay_unreadable(extract, sql):
    path, secret = extract
    r = query(path, sql.format(f=secret))
    assert "CANARY" not in r and "query refused" in r, r


@pytest.mark.parametrize("sql", [
    'DELETE FROM "Extract"."Extract"', "SELECT 1; DROP TABLE t", "SELECT E'\\' '; DELETE FROM \"Extract\".\"Extract\" --'",
    "SELECT set_config('a','b',false)", "SELECT \"set_config\"('a','b',false)",
])
def test_writes_are_refused(extract, sql):
    assert "query refused" in query(extract[0], sql)


def test_ordinary_queries_still_work(extract):
    path = extract[0]
    before = hashlib.sha256(open(path, "rb").read()).hexdigest()
    for sql, expect in {
        'SELECT COUNT(*) FROM "Extract"."Extract"': "3,000",
        "SELECT 'it''s; DROP external() $5' AS \"External\"": "it's; DROP external() $5",
        'WITH "t" ("a") AS (SELECT 7) SELECT "a" FROM "t" -- done': "7",
        "SELECT /* note */ DATE '2020-01-02'": "2020-01-02",
        "SELECT '\\' AS one": "\\",
        'SELECT "Name" FROM "Extract"."Extract" WHERE "Name" = \'n42\'': "n42",
    }.items():
        table = query(path, sql).split("**Query:**")[0]     # the answer without the echoed SQL
        assert "**Rows returned:** 1\n" in table and expect in table, sql
    assert hashlib.sha256(open(path, "rb").read()).hexdigest() == before


@pytest.mark.parametrize("sql", [
    'SELECT "Credit Limit" FROM "Extract"."Extract"',
    'SELECT "Name" FROM "Extract"."Extract" LIMIT 2000',
    'SELECT "Name" FROM "Extract"."Extract" FETCH FIRST 2000 ROWS ONLY',
])
def test_row_limit_always_holds(extract, sql):
    assert "**Rows returned:** 5\n" in query(extract[0], sql)


def test_guard_is_fast_on_hostile_input():
    t = time.monotonic()
    for tail in ("--" * 20000, "/*x*/" * 20000, "(" * 20000, "'' " * 20000):
        try:
            safety.check_read_only_sql('SELECT 1 AS "external" ' + tail)
        except ValueError:
            pass
        safety.check_read_only_sql('SELECT 1 AS "a" ' + tail)
    assert time.monotonic() - t < 5


def test_row_limit_detection():
    assert safety.has_row_limit("SELECT 1 limit 5")
    assert not safety.has_row_limit('SELECT "Credit Limit", \'LIMIT\' FROM t -- LIMIT')

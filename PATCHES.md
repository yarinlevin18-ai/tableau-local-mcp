# Patches on top of upstream tableau-local-mcp

Verified against Tableau Desktop 2026.3 with `tests/run_suite.py` (17 cases, results in `tests/RESULTS.md`).

- **New modules**: `wb_guard.py` (stale-file protection, mark classes, pre-save checks), `schema_check.py`
  (validates against Tableau's published XSD in `schema/`, Apache-2.0, https://github.com/tableau/tableau-document-schemas),
  `tableau_verify.py` (opens a workbook in Tableau Desktop and reads its log).
- **New tool** `tableau_verify_workbook`. `tableau_save_workbook` now has `force` and refuses (a) if the file changed
  on disk since it was loaded, (b) if the edit introduces schema violations Tableau would reject.
- **Fixed**: KPI sheets (measure filter escaping, column datatype, `Square`), polygon maps (generated lat/long,
  Multipolygon + geometry), datasource lookup (nested references counted as duplicates), calculated fields/sets/bins/groups
  (inserted in schema order), Top-N sets, worksheet filters (quoted members + dependency), sorts (`computed-sort` /
  `manual-sort` before `<aggregation>`), reference lines (inside `<pane>`), combo charts (dual axis), duplicate worksheet
  (unique `simple-id`), worksheet title/axis styles (`layout-options`, `table/style`), mark classes (shared map; Tableau
  rejects `Map`, `Density`, `Gantt Bar`, lowercase).
- **Unsupported on purpose**: `tableau_add_totals` (no known valid representation; it made Tableau reject the file).
- **Security** (`safety.py`): `tableau_save_workbook` only writes a `.twb`/`.twbx` `output_path` inside the input
  workbook's folder or `TABLEAU_ALLOWED_DIR` (symlinks resolved); `tableau_query_hyper` runs one read-only `SELECT`/`WITH`
  statement only (no chained statements, DML/DDL, `INTO` or `external()`).
- Tests: `tests/run_suite.py`, `tests/probe_marks.py`, `tests/test_stale.py`, `tests/test_guards.py`.

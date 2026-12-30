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
- **Security and data-safety audit** (30 Dec 2026):
  - Query guard: refuses SQL syntax that Hyper reads differently from the guard; the row limit always applies.
  - `.twbx`: entry names never decide where files are read or written; sizes are checked; one `.twb` only; extracted
    data is deleted when the server exits, and read again when the workbook changes.
  - XML: no DOCTYPE, entities, DTDs or network. Needs `lxml` 6.1.0+, `mcp` 1.28.1+, `pydantic` 2.4.0+.
  - Saves: atomic; the data always comes from the edited workbook, not from the file being replaced; the
    "changed on disk" check also works through symlinks and `output_path`; `force=true` always leaves a backup of
    changes it replaces; no save when the schema check can't run; a `.twb` is no longer written under a `.twbx` name.
  - Saves also notice: a copy that would combine new data with older sheets, a change made during the save or with the
    same size and time, a read-only file, and links that lead to another kind of file.
  - Verify only closes a Tableau it can tell it started, and matches the whole workbook path.
  - `tableau_save_workbook` and `tableau_verify_workbook` no longer describe themselves as harmless to MCP clients.
  - Fixed: `tableau_reorder_shelves` wrote bare field names; `tableau_set_axis` reported a fixed range it never wrote;
    dashboard names with an apostrophe crashed two tools.
- **Editing tools** (30 Dec 2026):
  - An edit that fails, or whose result Tableau's schema rejects, is undone and reported at once.
  - Changed the wrong thing before: excluding values with a datasource filter included them; removing the filter on
    "Sales" also removed "Sales Tax"; removing a datasource filter without naming the datasource hit all of them;
    `tableau_modify_connection` changed the wrapper instead of the real connection; two similar field names shared one
    internal name; a theme cleared colours it did not set.
  - Could not be saved before: the first dashboard in a workbook, dashboard titles, `tableau_build_layout_tree`,
    `tableau_add_encoding`, text colours, datasource range filters.
  - Did nothing before: `tableau_remove_sort`, `tableau_remove_encoding`, combo charts without a datasource name.
  - Fields added to a shelf are declared in the sheet and joined the way Tableau writes them.
- Tests: `tests/run_suite.py`, `tests/probe_marks.py`, `tests/test_stale.py`, `tests/test_guards.py`,
  `tests/test_security.py`, `tests/test_hyper_guard.py`, `tests/test_edit_tools.py`.

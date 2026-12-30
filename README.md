# Tableau Local MCP (patched, with verification)

> Patched and maintained by **Yarin Levin** · [yarinlevin.site](https://yarinlevin.site)

<!-- Demo GIF: save it as docs/demo.gif, then remove the comment markers on the next line. -->
<!-- ![Demo](docs/demo.gif) -->

An MCP server that lets Claude Code build and edit **Tableau workbooks** (`.twb` / `.twbx`) for you:
worksheets, dashboards, calculated fields, filters, sorts, reference lines, KPI tiles, maps, dual-axis charts and more.
It is the community project [`tableau-local-mcp`](https://github.com/Evgenzh2007/tableau-local-mcp) plus fixes
and a safety net so the files it writes actually open in Tableau.

Works on **macOS and Windows**.

> Tableau Desktop has no API. This server edits the workbook **file**; you open the saved file in Tableau to see the result.

## What this version adds

- **It checks its own work.** Before saving, every edit is validated against Tableau's published workbook schema.
  If the check finds a problem, or can't run, the save is refused with the reason instead of writing a broken
  workbook (override with `force=true`).
- **`tableau_verify_workbook` (new tool).** Opens a saved workbook in Tableau Desktop, reads Tableau's own log,
  and tells Claude whether it loaded cleanly.
- **It won't overwrite your work.** If you changed and saved the workbook in Tableau after Claude loaded it,
  Claude's next save is refused instead of silently erasing your changes. `force=true` overrides this, and even
  then your version is kept in a `.bak` file and the result says so.
- **Edits are all or nothing.** If a tool fails halfway, or its result breaks Tableau's file rules, the workbook in
  memory goes back to what it was and Claude gets the reason right away.
- **Many tools fixed.** KPI tiles, filled-state maps, calculated fields, sets/bins/groups, filters, sorts,
  reference lines, dual-axis combo charts, duplicated sheets, titles and axis styles.
  See [PATCHES.md](PATCHES.md) for the list.

Tested with **Tableau Desktop 2026.3**: 17 feature workbooks are built and each is loaded in real Tableau
(see [tests/RESULTS.md](tests/RESULTS.md)). Rendering was not checked visually, only that Tableau loads the files
without errors or warnings.

> **Platform status:** everything was run end-to-end on **macOS**. The **Windows** support (installing, editing
> workbooks, saving, schema checks) uses the same code. The only Windows-specific part is how
> `tableau_verify_workbook` finds, starts and closes Tableau; that logic is covered by a simulated test
> (`tests/test_windows_logic.py`) but **has not been run against a real Windows Tableau yet**.
> If it misbehaves for you, see Troubleshooting and please report what you saw.

## Requirements

| | macOS | Windows |
|---|---|---|
| Python | 3.10+ (`python3`) | 3.10+ from python.org (tick "Add Python to PATH"), command `py -3` |
| Claude Code | `claude` command | `claude` command (PowerShell or cmd) |
| Tableau Desktop | for opening results and `tableau_verify_workbook` | same |

The editing tools are plain file edits; Tableau Desktop is only needed to look at results and to use the verify tool.

## Install

### macOS (Terminal)

```bash
cd tableau-local-mcp                       # the unzipped folder
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
claude mcp add --scope user tableau-local -- "$PWD/.venv/bin/python" "$PWD/server.py"
claude mcp list                            # tableau-local should show as connected
```

### Windows (PowerShell)

```powershell
cd tableau-local-mcp                       # the unzipped folder
py -3 -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
claude mcp add --scope user tableau-local -- "$PWD\.venv\Scripts\python.exe" "$PWD\server.py"
claude mcp list                            # tableau-local should show as connected
```
(In cmd.exe use `%CD%` instead of `$PWD`. If PowerShell blocks scripts you don't need to activate the venv; the
commands above call the venv's Python directly.)

If you change the code later, restart the server: in Claude Code run `/mcp` and choose **Reconnect**
for `tableau-local` (the server only reads its code when it starts).

### Optional settings (environment variables)

Only needed if auto-detection fails. Pass them when registering, for example
`claude mcp add --scope user -e TABLEAU_EXE="C:\Program Files\Tableau\Tableau 2026.3\bin\tableau.exe" tableau-local -- ...`

| Variable | Meaning | Default |
|---|---|---|
| `TABLEAU_EXE` | Tableau Desktop executable (Windows: `...\bin\tableau.exe`; macOS: the `.app`) | newest install found in `C:\Program Files\Tableau\Tableau *\bin` (Windows) or `/Applications/Tableau Desktop*.app` (macOS) |
| `TABLEAU_LOG_DIR` | Folder with Tableau's `log.txt` | `Documents\My Tableau Repository\Logs` (also checks a OneDrive-redirected Documents on Windows) |
| `TABLEAU_ALLOWED_DIR` | Extra folder that `tableau_save_workbook` may write an `output_path` into | none: `output_path` must be a `.twb`/`.twbx` inside the input workbook's folder |

### First-time check (optional but recommended)

macOS shown; on Windows use `.\.venv\Scripts\python` and backslash paths.

```bash
# Safety checks (no Tableau needed)
.venv/bin/python tests/test_stale.py /path/to/Superstore-sample.twbx
.venv/bin/python tests/test_windows_logic.py
.venv/bin/pip install pytest && .venv/bin/python -m pytest tests/test_guards.py tests/test_security.py tests/test_hyper_guard.py tests/test_edit_tools.py

# Full test: builds 17 workbooks and opens each in Tableau Desktop (~3 minutes).
# Tableau windows will open and close by themselves; don't use Tableau meanwhile.
.venv/bin/python tests/run_suite.py /path/to/Superstore-sample.twbx
```
Use the **Superstore** sample workbook that ships with Tableau Desktop.
Expected result: `17/17 passed (1 unsupported)`.

## Using it

Start Claude Code and ask in plain language, giving the path of a workbook, for example:

> Open `~/Documents/Superstore.twbx`, add a sheet with sales by category as bars sorted high to low,
> filtered to West and East, with an average line. Put it on a dashboard called "Overview", save it as
> `overview.twbx` in the same folder, then verify it loads in Tableau.

Windows paths work too (`C:\Users\you\Documents\Superstore.twbx`). Workbook, sheet and field names in other
languages (e.g. Hebrew) are fine; the server reads and writes UTF-8.

Good to know:

1. Claude edits the workbook **in memory** and writes it when it calls `tableau_save_workbook`.
   Always work on a **copy** of an important workbook, or save to a new name with `output_path`.
   A copy goes in the original's folder, or in `TABLEAU_ALLOWED_DIR` if you set it.
2. After saving, ask Claude to run **`tableau_verify_workbook`** on the saved file, or just open it in Tableau.
3. If you edit the workbook in Tableau too, **save in Claude before you switch**, and the other way around.
   The server detects the change and refuses to overwrite it.

## Security

This server runs on your computer with your permissions, and talks only to the Claude app that started it (stdio, no
network port). Workbooks you get from other people are treated as untrusted:

- A `.twbx` is read without unpacking it to paths it chooses, and XML with a DOCTYPE or entities is refused.
- Extract queries are limited to one read-only `SELECT` that can't open other files.
- Saves go only to a `.twb`/`.twbx` in the workbook's folder or `TABLEAU_ALLOWED_DIR`.

Two things to keep in mind. Text inside a workbook (names, captions, tooltips, SQL) is shown to Claude, so a hostile
file can try to give Claude instructions: keep Claude's permission prompts on when you open files you don't trust.
And `tableau_verify_workbook` opens the file in Tableau Desktop, with everything it contains, so use it only on files
you would open yourself.

Found a problem? Please report it privately through the repository's Security tab if it is enabled, otherwise open
an issue without the details.

## Limitations

- **Not supported; the tools say so and change nothing.** Set these in Tableau: fixed axis ranges, annotations, relative
  date filters, legend visibility, worksheet fit, reference lines at a fixed value or with a fill, table calculation
  addressing, number formats on a field, and actions that map a field to one with another name.
- `tableau_set_axis` applies to every axis of the sheet, also when you name a field.
- A datasource that combines several connections can't be edited with `tableau_modify_connection`.

- **Grand totals** (`tableau_add_totals`) are not supported. Tableau's file format for them is unknown,
  and the previous implementation produced files Tableau rejected. Turn them on in Tableau instead
  (Analysis > Totals).
- `tableau_verify_workbook` starts its own Tableau instance and closes it again, but **only an instance it started
  itself**. If Tableau (Windows) opens the file inside a Tableau that was already running, it leaves that one alone
  and says so. Tableau shows an error dialog for files it rejects, and the OS prevents scripts from closing that
  dialog, so for rejected files the exact error comes from the offline schema check instead.
- Only tested on Tableau 2026.3 and the Superstore sample. Other versions may differ; the bundled schema is `2026.3`.
  To update it, add a newer file from the [Tableau schemas repo](https://github.com/tableau/tableau-document-schemas)
  to `schema/`, put its name in `XSD_PATH` in `schema_check.py`, and restart the server.
- Linux: the editing tools work; `tableau_verify_workbook` reports that it is unsupported (Tableau Desktop has no Linux version).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `claude mcp list` shows `tableau-local` failed | Run the server by hand (`.venv/bin/python server.py` / `.\.venv\Scripts\python server.py`) and read the error. Usually a dependency is missing (re-run the pip step) or `mcp` 2.x was installed (`requirements.txt` pins `mcp<2`). |
| Claude doesn't see the new tools | `/mcp` > Reconnect, or restart Claude Code. |
| Save says "the file changed on disk" | You (or Tableau) changed the file after Claude loaded it. Save a `.twb` to a different `output_path`, reconnect the server (`/mcp` > Reconnect) to drop Claude's edits and read the new version, or tell Claude to use `force=true` (your version is kept as a backup). |
| Save says "not saved - Tableau would reject this workbook" | Working as intended. The message names the problem; tell Claude to fix that part. |
| Verify: "Tableau Desktop not found" | Set `TABLEAU_EXE` (see above). |
| Verify: "No load result within the timeout" | Tableau may be slow, blocked on a dialog, or the log folder differs. Close stray Tableau windows, check `TABLEAU_LOG_DIR`, or raise the timeout. |
| Verify says it "opened inside an already-running Tableau" | Expected on Windows when Tableau is already open. The result is still valid; close that Tableau window yourself. |
| macOS asks to let Terminal control "System Events" | Not needed any more; you can decline. |

## Credits and licenses

- Upstream server: **tableau-local-mcp** by Evgeny Ovchar (MIT, see `LICENSE`). Its original README is `README-upstream.md`.
- Tableau workbook schema in `schema/`: **tableau-document-schemas**, Copyright Salesforce, Inc.,
  Apache License 2.0 (see `schema/LICENSE-Apache-2.0.txt`).
  `schema/user_stub.xsd` is a small stub for the schema's `user:` namespace, and `schema/xml.xsd` is the W3C `xml:` schema.
- Tableau is a trademark of Salesforce, Inc. This project is not affiliated with or endorsed by Salesforce or Tableau.

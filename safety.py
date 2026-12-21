"""Guards for the two tools that reach outside the workbook being edited.

1. check_output_path(): tableau_save_workbook's output_path must be a .twb/.twbx file inside the
   input workbook's folder, or inside TABLEAU_ALLOWED_DIR when that is set, so a save can never
   write an arbitrary file elsewhere on disk.
2. check_read_only_sql(): tableau_query_hyper runs one read-only SELECT/WITH statement only - no
   chained statements, no DML/DDL, no external() file reads.

Both raise ValueError with a message meant to be shown to the user. Kept free of lxml/MCP/Hyper
imports so the tests run without them.
"""
from __future__ import annotations

import os
import re
from typing import Optional

ALLOWED_DIR_ENV = "TABLEAU_ALLOWED_DIR"
WORKBOOK_EXTS = (".twb", ".twbx")


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.expanduser(path)))


def _inside(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # different drives on Windows
        return False


def check_output_path(input_path: str, output_path: str, allowed_dir: Optional[str] = None) -> str:
    """Return the resolved output path, or raise ValueError if it may not be written."""
    if allowed_dir is None:
        allowed_dir = os.environ.get(ALLOWED_DIR_ENV) or None
    if not output_path.lower().endswith(WORKBOOK_EXTS):
        raise ValueError("output_path must end in .twb or .twbx")
    out = os.path.realpath(os.path.expanduser(output_path))
    roots = [os.path.dirname(_norm(input_path))]
    if allowed_dir:
        roots.append(_norm(allowed_dir))
    if not any(_inside(os.path.normcase(out), r) for r in roots):
        where = "the input workbook's folder" + (f" or {ALLOWED_DIR_ENV}" if allowed_dir else "")
        raise ValueError(
            f"output_path must be inside {where}. Set {ALLOWED_DIR_ENV} to allow another folder."
        )
    return out


_FORBIDDEN = (
    "INSERT", "UPDATE", "DELETE", "MERGE", "UPSERT", "CREATE", "DROP", "ALTER", "TRUNCATE", "RENAME",
    "COPY", "GRANT", "REVOKE", "ATTACH", "DETACH", "VACUUM", "CHECKPOINT", "SET", "RESET", "INTO",
    "CALL", "EXECUTE", "PREPARE", "DEALLOCATE", "BEGIN", "COMMIT", "ROLLBACK", "START", "LOCK",
    "UNLOAD", "LOAD", "EXTERNAL",
)
_FORBIDDEN_RE = re.compile(r"\b(" + "|".join(_FORBIDDEN) + r")\b", re.IGNORECASE)


def _skeleton(sql: str) -> str:
    """The SQL with string literals, quoted identifiers and comments blanked out."""
    out, i, n = [], 0, len(sql)
    while i < n:
        c = sql[i]
        if c in ("'", '"'):
            j = i + 1
            while True:
                if j >= n:
                    raise ValueError("unterminated quote in SQL")
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:  # doubled quote escapes itself
                        j += 2
                        continue
                    break
                j += 1
            out.append(" '' " if c == "'" else ' "" ')
            i = j + 1
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j
            out.append(" ")
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            if j < 0:
                raise ValueError("unterminated comment in SQL")
            i = j + 2
            out.append(" ")
        else:
            out.append(c)
            i += 1
    return "".join(out)


def check_read_only_sql(sql: str) -> str:
    """Return the statement without trailing semicolons, or raise ValueError if not read-only."""
    stmt = sql.strip()
    while stmt.endswith(";"):
        stmt = stmt[:-1].rstrip()
    skel = _skeleton(stmt)
    if ";" in skel:
        raise ValueError("only one SQL statement is allowed")
    first = re.match(r"[\s(]*([A-Za-z]+)", skel)
    if not first or first.group(1).upper() not in ("SELECT", "WITH"):
        raise ValueError("only read-only SELECT or WITH queries are allowed")
    bad = _FORBIDDEN_RE.search(skel)
    if bad:
        raise ValueError(f"'{bad.group(1).upper()}' is not allowed in a read-only query")
    return stmt

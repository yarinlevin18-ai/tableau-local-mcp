"""Guards for everything that reaches outside the workbook being edited.

1. check_output_path(): tableau_save_workbook's output_path must be a .twb/.twbx file inside the
   input workbook's folder, or inside TABLEAU_ALLOWED_DIR when that is set, so a save can never
   write an arbitrary file elsewhere on disk.
2. check_read_only_sql(): tableau_query_hyper runs one read-only SELECT/WITH statement only - no
   chained statements, no DML/DDL, no external() file reads.
3. twbx_members() / read_twb() / copy_member(): a .twbx is a ZIP from an unknown sender. Entries
   are never written to, or read back from, a path taken from the archive, and sizes are checked
   before anything is unpacked.

All raise ValueError with a message meant to be shown to the user. Kept free of lxml/MCP/Hyper
imports so the tests run without them.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import zipfile
from typing import IO, Optional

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
    if not out.lower().endswith(WORKBOOK_EXTS):  # a link named x.twb that leads to another kind of file
        raise ValueError("output_path must end in .twb or .twbx, also after following links")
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
    "UNLOAD", "LOAD", "EXTERNAL", "SET_CONFIG",
)
# Functions that stay callable as a quoted identifier ("external"(...)). Refused wherever the name
# appears, because deciding "is this a call?" means knowing everything Hyper skips before the '('.
# Quoted names are case-sensitive, so a column called "External" is not affected.
_FORBIDDEN_CALLS = {"external", "set_config"}
_FORBIDDEN_RE = re.compile(r"\b(" + "|".join(_FORBIDDEN) + r")\b", re.IGNORECASE)


def _skeleton(sql: str) -> str:
    """The SQL with string literals, quoted identifiers and comments blanked out.

    The guard is only as good as its agreement with Hyper on where a literal or comment ends, so
    syntax that Hyper reads differently (escape strings, Unicode escapes, dollar quoting) is
    refused instead of guessed at. A normal query never needs it."""
    out, i, n = [], 0, len(sql)
    while i < n:
        c = sql[i]
        if c == "$":
            raise ValueError("'$' outside quotes is not allowed (dollar-quoted text and parameters)")
        if c in ("'", '"'):
            if re.search(r"(?:^|[^A-Za-z0-9_])(?:[eE]|[uU]&)$", sql[max(0, i - 3):i]):
                raise ValueError("escape strings (E'...' and U&'...') are not allowed; use plain quotes")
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
            if c == '"' and sql[i + 1:j] in _FORBIDDEN_CALLS:
                raise ValueError(f'"{sql[i + 1:j]}" is not allowed in a read-only query')
            out.append(" '' " if c == "'" else ' "" ')
            i = j + 1
        elif sql.startswith("--", i):
            m = re.compile(r"[\r\n]").search(sql, i)  # Hyper ends the comment at either one
            i = m.start() if m else n
            out.append(" ")
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            if j < 0:
                raise ValueError("unterminated comment in SQL")
            if "/*" in sql[i + 2:j]:
                raise ValueError("nested comments are not allowed")
            i = j + 2
            out.append(" ")
        elif not (c.isalnum() if ord(c) > 126 else c.isprintable() or c in "\t\r\n"):
            raise ValueError(f"unexpected character U+{ord(c):04X} outside quotes")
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


def has_row_limit(sql: str) -> bool:
    """Does the query itself limit its rows? Names and strings that merely contain 'limit' don't count."""
    return re.search(r"\b(LIMIT|FETCH)\b", _skeleton(sql), re.IGNORECASE) is not None


# ---------------------------------------------------------------- .twbx archives
MAX_TWB_BYTES = 256 * 1024 * 1024  # a workbook's XML; real ones are a few MB
MAX_XML_NODES = 10_000_000  # tags and attributes; each takes far more memory than its few bytes of XML
MIN_FREE_BYTES = 512 * 1024 * 1024  # left on the disk after unpacking an extract


def _unsafe_name(name: str) -> bool:
    parts = name.replace("\\", "/").split("/")
    return parts[0] == "" or re.match(r"[A-Za-z]:", name) is not None or ".." in parts


def twbx_members(z: zipfile.ZipFile, ext: str) -> list[zipfile.ZipInfo]:
    """Entries of the archive with this extension. Refuses archives whose entry names point outside
    the archive. Skips the __MACOSX/._* companions Finder adds when it zips a folder."""
    for item in z.infolist():
        if _unsafe_name(item.filename):
            raise ValueError(f"unsafe entry name in the .twbx: {item.filename[:120]!r}")
    return [i for i in z.infolist() if i.filename.lower().endswith(ext)
            and not i.filename.startswith("__MACOSX/") and not os.path.basename(i.filename).startswith("._")]


def twb_member(z: zipfile.ZipFile) -> zipfile.ZipInfo:
    """The one .twb inside a .twbx."""
    found = twbx_members(z, ".twb")
    if len(found) != 1:
        raise ValueError(f"expected exactly one .twb inside the .twbx, found {len(found)}")
    if found[0].file_size > MAX_TWB_BYTES:
        raise ValueError(f"the .twb inside the .twbx is too large ({found[0].file_size:,} bytes unpacked)")
    return found[0]


def read_twb(path: str) -> bytes:
    """The workbook XML of a .twb or .twbx, read without unpacking anything to disk."""
    if path.endswith(".twbx"):
        with zipfile.ZipFile(path) as z:
            data = z.read(twb_member(z))
    elif not path.endswith(".twb"):
        raise ValueError("File must be a .twb or .twbx file")
    elif os.path.getsize(path) > MAX_TWB_BYTES:
        raise ValueError(f"the .twb is too large ({os.path.getsize(path):,} bytes)")
    else:
        with open(path, "rb") as fh:
            data = fh.read()
    if data.count(b"<") + data.count(b"=") > MAX_XML_NODES:
        raise ValueError("the workbook XML has too many elements to open safely")
    return data


def fingerprint(path: str) -> str:
    """A cheap summary of what a workbook contains: for a .twbx the checksums the ZIP already stores."""
    if path.endswith(".twbx"):
        with zipfile.ZipFile(path) as z:
            found = repr([(i.filename, i.CRC, i.file_size) for i in z.infolist()]).encode("utf-8", "replace")
    else:
        with open(path, "rb") as fh:
            found = fh.read()
    return hashlib.sha256(found).hexdigest()


def entry_name(item: zipfile.ZipInfo) -> str:
    """Name of a ZIP entry. Some tools write UTF-8 names without saying so, which zipfile then
    reads as cp437 and would write back garbled."""
    if not item.flag_bits & 0x800:
        try:
            return item.filename.encode("cp437").decode("utf-8")
        except UnicodeError:
            pass
    return item.filename


def check_disk_space(folder: str, needed: int) -> None:
    """Refuse to unpack `needed` bytes into `folder` when they would fill the disk."""
    if needed > shutil.disk_usage(folder).free - MIN_FREE_BYTES:
        raise ValueError(f"not enough free disk space to unpack {needed:,} bytes")


def copy_member(z: zipfile.ZipFile, item: zipfile.ZipInfo, dst: IO[bytes]) -> None:
    """Unpack one entry into an open file (the size in the ZIP header is what zipfile will read)."""
    with z.open(item) as src:
        shutil.copyfileobj(src, dst, 1024 * 1024)

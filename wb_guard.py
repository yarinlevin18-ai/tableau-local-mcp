"""Safety helpers for the Tableau MCP server.

1. Stale-file tracking: remember what a workbook looked like on disk when it was parsed, so
   we never silently overwrite changes made in Tableau (or reuse an out-of-date cache entry).
2. Mark-class normalisation shared by every tool that writes <mark class="...">.
3. validate_tree(): pre-save checks for mistakes Tableau rejects at load time. The rules come
   from real Tableau-authored workbooks and from errors Tableau itself reported (see tests/).
"""
from __future__ import annotations

import hashlib
import os
from typing import Optional

from lxml import etree


class WorkbookConflictError(RuntimeError):
    """The file changed on disk while unsaved edits are held in memory."""


import re as _re
_FCP_PREFIX = _re.compile(r"^_\.fcp\.[^.]+\.(true|false)\.\.\.")


def strip_fcp(tag) -> str:
    """Tableau marks feature-flagged elements as `_.fcp.<Flag>.true...<name>`; return <name>."""
    return _FCP_PREFIX.sub("", tag) if isinstance(tag, str) else ""


# ---------------------------------------------------------------- stale-file tracking
_meta: dict[str, tuple[tuple[int, int], str]] = {}


def _sig(path: str) -> tuple[int, int]:
    st = os.stat(path)
    return (st.st_mtime_ns, st.st_size)


def _digest(tree: etree._ElementTree) -> str:
    return hashlib.sha1(etree.tostring(tree.getroot())).hexdigest()


def record(path: str, tree: etree._ElementTree) -> None:
    """Call right after parsing `path` from disk."""
    _meta[path] = (_sig(path), _digest(tree))


def forget(path: str) -> None:
    _meta.pop(path, None)


def disk_changed(path: str) -> bool:
    m = _meta.get(path)
    return bool(m) and os.path.exists(path) and _sig(path) != m[0]


def has_unsaved_edits(path: str, tree: etree._ElementTree) -> bool:
    m = _meta.get(path)
    return bool(m) and _digest(tree) != m[1]


def check_cached(path: str, tree: etree._ElementTree) -> bool:
    """For a cache hit. True -> cache is usable; False -> file changed on disk and the cache
    holds no unsaved edits, so the caller should drop it and re-parse.
    Raises WorkbookConflictError if the file changed AND there are unsaved edits."""
    if not disk_changed(path):
        return True
    if has_unsaved_edits(path, tree):
        raise WorkbookConflictError(
            f"'{os.path.basename(path)}' was changed on disk (e.g. saved from Tableau) after this "
            "server loaded it, and this server also holds unsaved edits. Refusing to continue so "
            "neither set of changes is lost. Save with force=true to overwrite the file with the "
            "in-memory version, or re-open the workbook to discard the in-memory edits."
        )
    return False


# ---------------------------------------------------------------- mark classes
# Verified by loading probe sheets in Tableau Desktop 2026.3 (tests/probe_marks.py):
# Tableau ACCEPTS exactly these spellings and REJECTS 'Gantt Bar', 'Density', 'Map', 'bar', 'automatic'.
# Keys are lower-case user input; values are what Tableau writes.
MARK_CLASSES: dict[str, str] = {
    "automatic": "Automatic", "bar": "Bar", "line": "Line", "area": "Area", "circle": "Circle",
    "square": "Square", "text": "Text", "shape": "Shape", "pie": "Pie", "polygon": "Polygon",
    "multipolygon": "Multipolygon", "ganttbar": "GanttBar", "gantt bar": "GanttBar", "gantt": "GanttBar",
}
# 'Map' is not a mark class: Tableau draws a map from Automatic + Latitude/Longitude on the shelves
# (or Multipolygon for filled shapes, which create_worksheet builds for generated lat/long).
MARK_ALIASES: dict[str, str] = {"map": "Automatic"}


def normalize_mark(name: Optional[str]) -> str:
    """Return Tableau's spelling of a mark class, or raise ValueError listing valid ones."""
    key = (name or "automatic").strip().lower()
    key = MARK_ALIASES.get(key, key).lower()
    if key in MARK_CLASSES:
        return MARK_CLASSES[key]
    raise ValueError(f"Unknown mark type '{name}'. Valid: {', '.join(sorted(set(MARK_CLASSES.values())))}")


# ---------------------------------------------------------------- pre-save validation
_TABLE_ORDER = ["view", "style", "panes", "rows", "cols", "subtotals", "tooltip-style",
                "forecast-specification", "format"]


def validate_tree(root: etree._Element, baseline: Optional[etree._Element] = None) -> list[str]:
    """Return human-readable problems Tableau would reject (empty list = looks fine).

    `baseline` is the workbook as it was on disk before our edits; schema violations that were
    already there are not reported, so a workbook with old quirks can still be saved."""
    problems: list[str] = []
    valid_marks = set(MARK_CLASSES.values())
    sheet_names = {w.get("name") for w in root.iter("worksheet")}

    for ws in root.iter("worksheet"):
        name = ws.get("name", "?")
        table = ws.find("table")
        if table is None:
            continue
        view = table.find("view")

        if view is not None:
            for col in view.findall("datasource-dependencies/column"):
                for attr in ("datatype", "name"):
                    if col.get(attr) is None:
                        problems.append(f"[{name}] <column {col.get('name')}> is missing required attribute '{attr}'")
            for ci in view.findall("datasource-dependencies/column-instance"):
                if (ci.get("column") or "").startswith("[["):
                    problems.append(f"[{name}] column-instance has doubled brackets: {ci.get('column')}")
            tags = [c.tag for c in view]
            if "aggregation" in tags and tags[-1] != "aggregation":
                problems.append(f"[{name}] <view>: <aggregation> must be the last child, found {tags}")

        if table.find("filter") is not None:
            problems.append(f"[{name}] <filter> must live inside <view>, not directly in <table>")

        order = [_TABLE_ORDER.index(c.tag) for c in table if c.tag in _TABLE_ORDER]
        if order != sorted(order):
            problems.append(f"[{name}] <table> children out of order: {[c.tag for c in table]}")

        for mark in table.iter("mark"):
            cls = mark.get("class")
            if cls is not None and cls not in valid_marks:
                problems.append(f"[{name}] mark class '{cls}' is not a known Tableau class")

        for gf in table.iter("groupfilter"):
            member = gf.get("member") or ""
            if "&quot;" in member or "&amp;" in member:
                problems.append(f"[{name}] groupfilter member is double-escaped: {member[:60]}")

    for zone in root.iter("zone"):
        zn = zone.get("name")
        if zn and zone.get("type-v2") is None and zone.get("type") is None and zn not in sheet_names:
            problems.append(f"dashboard zone references missing worksheet '{zn}'")

    # Full check against Tableau's published workbook schema (new violations only).
    try:
        import collections
        import schema_check
        before = collections.Counter(schema_check.schema_errors(baseline)) if baseline is not None else collections.Counter()
        now = collections.Counter(schema_check.schema_errors(root))
        for msg, n in now.items():
            if n > before.get(msg, 0):
                problems.append("schema: " + msg[:300])
    except Exception:  # noqa: BLE001 - never block a save because the checker itself broke
        pass
    return problems

"""Validate a workbook against Tableau's published workbook schema (schema/twb_2026.3.0.xsd).

Source: https://github.com/tableau/tableau-document-schemas (Apache-2.0, (c) Salesforce).
Tableau-authored files carry feature-flag markers in element/attribute names
(`_.fcp.<Flag>.true...<name>`) and `user:` extension attributes; Tableau resolves/ignores those
before validating, so we do the same.
"""
from __future__ import annotations

import os
import re
from typing import Optional

from lxml import etree

_HERE = os.path.dirname(os.path.abspath(__file__))
XSD_PATH = os.path.join(_HERE, "schema", "twb_2026.3.0.xsd")
_FCP = re.compile(r"^_\.fcp\.[^.]+\.(true|false)\.\.\.")
_USER_NS = "{http://www.tableausoftware.com/xml/user}"
_schema: Optional[etree.XMLSchema] = None


def parse_workbook_xml(data: bytes) -> etree._ElementTree:
    """Parse workbook XML from an unknown sender: no DTD, no entities, no network. Tableau never
    writes a DOCTYPE, so a file that has one is refused rather than cleaned up."""
    parser = etree.XMLParser(remove_blank_text=False, strip_cdata=False, resolve_entities=False,
                             load_dtd=False, no_network=True)
    root = etree.fromstring(data, parser)
    tree = root.getroottree()
    if tree.docinfo.internalDTD is not None:
        raise ValueError("the workbook XML has a DOCTYPE, which Tableau never writes; refusing to read it")
    return tree


def _get_schema() -> etree.XMLSchema:
    global _schema
    if _schema is None:
        if not os.path.exists(XSD_PATH):
            raise FileNotFoundError(f"Tableau's schema is missing: {XSD_PATH}")
        _schema = etree.XMLSchema(etree.parse(XSD_PATH))
    return _schema


def normalize(root: etree._Element) -> etree._Element:
    """Return a normalised COPY of the tree, ready for schema validation."""
    root = etree.fromstring(etree.tostring(root))
    drop = []
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        m = _FCP.match(el.tag)
        if m:
            if m.group(1) == "false":
                drop.append(el)
                continue
            el.tag = el.tag[m.end():]
        for a in list(el.attrib):
            if a.startswith(_USER_NS):
                del el.attrib[a]
                continue
            m = _FCP.match(a)
            if m:
                v = el.attrib.pop(a)
                if m.group(1) == "true":
                    el.set(a[m.end():], v)
    for el in drop:
        if el.getparent() is not None:
            el.getparent().remove(el)
    return root


def _owner(el: etree._Element) -> str:
    """Name of the worksheet/dashboard an element sits in (for readable messages)."""
    while el is not None:
        if el.tag in ("worksheet", "dashboard", "datasource") and el.get("name"):
            return f"{el.tag} '{el.get('name')}'"
        el = el.getparent()
    return "workbook"


def schema_errors(root: etree._Element) -> list[str]:
    """Schema violations in `root`, each prefixed with the sheet it is in. [] if valid. Raises if
    the schema can't be loaded, so that "not checked" is never mistaken for "valid"."""
    sch = _get_schema()
    doc = normalize(root)
    sch.validate(doc)
    out = []
    for e in sch.error_log:
        out.append(f"[{_owner(_node_of(doc, e))}] {e.message}")
    return out


def _node_of(doc: etree._Element, error) -> Optional[etree._Element]:
    """The element an error is about. Its line number alone is not enough: Tableau and other tools
    can put a whole workbook on one line."""
    try:
        found = doc.getroottree().xpath(error.path) if error.path else []
    except etree.XPathError:
        found = []
    if len(found) == 1 and isinstance(getattr(found[0], "tag", None), str):
        return found[0]
    return _node_at(doc, error.line)


def _node_at(doc: etree._Element, line: int) -> Optional[etree._Element]:
    best = None
    for el in doc.iter():
        if isinstance(el.tag, str) and el.sourceline and el.sourceline <= line:
            best = el
    return best

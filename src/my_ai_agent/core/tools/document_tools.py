"""Structured document readers for PDF, Word (.docx), and Excel (.xlsx) inside allowed folders."""
from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from my_ai_agent.core.security.permissions import ActionRisk
from my_ai_agent.core.security.workspace import Workspace, WorkspaceViolation
from my_ai_agent.core.tools.base import ToolResult, ToolSpec
from my_ai_agent.core.tools.desktop_tools import wrap_untrusted_data

MAX_DOCUMENT_BYTES = 25_000_000
MAX_DOC_CHARS = 30_000
MAX_XML_MEMBER_BYTES = 30_000_000


def _read_pdf(path: Path, start_page: int, end_page: int) -> tuple[str, dict[str, Any]]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    total = len(reader.pages)
    if total == 0:
        return "(empty PDF, 0 pages)", {"pages": 0}
    s = max(1, min(total, start_page))
    e = max(s, min(total, end_page))
    chunks: list[str] = []
    for pno in range(s, e + 1):
        txt = (reader.pages[pno - 1].extract_text() or "").strip()
        chunks.append(f"--- Page {pno}/{total} ---\n{txt or '(no extractable text)'}")
    out = "\n\n".join(chunks)
    if len(out) > MAX_DOC_CHARS:
        out = out[:MAX_DOC_CHARS] + f"\n\n… [truncated at {MAX_DOC_CHARS} chars]"
    return out, {"total_pages": total, "start_page": s, "end_page": e}


def _read_docx(path: Path) -> tuple[str, dict[str, Any]]:
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("Invalid DOCX: missing word/document.xml")
        if zf.getinfo("word/document.xml").file_size > MAX_XML_MEMBER_BYTES:
            raise ValueError("DOCX XML member exceeds safe size limit.")
        root = ET.fromstring(zf.read("word/document.xml"))
    paras: list[str] = []
    for p in root.iter(f"{ns}p"):
        texts = [t.text for t in p.iter(f"{ns}t") if t.text]
        line = "".join(texts).strip()
        if line:
            paras.append(line)
    out = "\n".join(paras) or "(empty DOCX)"
    if len(out) > MAX_DOC_CHARS:
        out = out[:MAX_DOC_CHARS] + f"\n\n… [truncated at {MAX_DOC_CHARS} chars]"
    return out, {"paragraphs": len(paras)}


def _read_xlsx(path: Path, max_rows: int = 200) -> tuple[str, dict[str, Any]]:
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(path, "r") as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            if zf.getinfo("xl/sharedStrings.xml").file_size > MAX_XML_MEMBER_BYTES:
                raise ValueError("XLSX sharedStrings XML exceeds safe size limit.")
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot.iter(f"{ns}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{ns}t")))
        sheet_names = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        if not sheet_names:
            raise ValueError("Invalid XLSX: no worksheets found")
        sections: list[str] = []
        for sname in sheet_names[:10]:
            if zf.getinfo(sname).file_size > MAX_XML_MEMBER_BYTES:
                raise ValueError(f"XLSX worksheet '{sname}' exceeds safe size limit.")
            sroot = ET.fromstring(zf.read(sname))
            rows_out: list[str] = []
            for r_idx, row in enumerate(sroot.iter(f"{ns}row"), 1):
                if r_idx > max_rows:
                    rows_out.append(f"… [more rows truncated after {max_rows}]")
                    break
                cells: list[str] = []
                for c in row.iter(f"{ns}c"):
                    ctype = c.attrib.get("t", "")
                    val_el = c.find(f"{ns}v")
                    if val_el is not None and val_el.text is not None:
                        val = val_el.text
                        if ctype == "s":
                            try:
                                val = shared[int(val)]
                            except (ValueError, IndexError):
                                pass
                        cells.append(val)
                    else:
                        is_el = c.find(f"{ns}is")
                        if is_el is not None:
                            cells.append("".join(t.text or "" for t in is_el.iter(f"{ns}t")))
                if cells:
                    rows_out.append(" | ".join(cells))
            sections.append(f"=== {Path(sname).stem} ===\n" + ("\n".join(rows_out) or "(empty sheet)"))
    out = "\n\n".join(sections)
    if len(out) > MAX_DOC_CHARS:
        out = out[:MAX_DOC_CHARS] + f"\n\n… [truncated at {MAX_DOC_CHARS} chars]"
    return out, {"sheets": len(sheet_names)}


class ReadDocumentTool:
    """Read text and tables from PDF, Word (.docx), and Excel (.xlsx) files inside allowed folders."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "read_document",
            "Extract readable text/tables from .pdf (with optional start_page/end_page), .docx, or .xlsx files inside allowed folders.",
            ActionRisk.READ,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        relative = str(arguments.get("path", "")).strip()
        if not relative:
            return ToolResult(False, "path is required.")
        try:
            path = self.workspace.ensure_existing_file(relative)
            if path.stat().st_size > MAX_DOCUMENT_BYTES:
                return ToolResult(False, f"Document exceeds the {MAX_DOCUMENT_BYTES}-byte limit.")
        except (WorkspaceViolation, FileNotFoundError, OSError) as exc:
            return ToolResult(False, str(exc))

        ext = path.suffix.casefold()
        try:
            if ext == ".pdf":
                start_page = int(arguments.get("start_page", 1) or 1)
                end_page = int(arguments.get("end_page", start_page + 9) or (start_page + 9))
                text, meta = _read_pdf(path, start_page, end_page)
            elif ext == ".docx":
                text, meta = _read_docx(path)
            elif ext == ".xlsx":
                max_rows = int(arguments.get("max_rows", 200) or 200)
                text, meta = _read_xlsx(path, max_rows=max(1, min(1000, max_rows)))
            else:
                return ToolResult(False, f"Unsupported document format: {ext or '(none)'} (supported: .pdf, .docx, .xlsx)")
        except Exception as exc:
            return ToolResult(False, f"Could not read document: {type(exc).__name__}: {exc}")

        return ToolResult(True, wrap_untrusted_data(f"document:{relative}", text), {"path": relative, "format": ext.lstrip("."), **meta})

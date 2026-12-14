"""
MCP facade: exposes the import core as tools an LLM agent can call directly.
Same ``core`` logic as the REST API — this is its agentic face.

Run (stdio, for Claude Desktop / MCP clients):  python mcp_server.py
Run (HTTP/SSE):                                  MCP_TRANSPORT=sse python mcp_server.py
"""

from __future__ import annotations

import os

from mcp.server.fastmcp import FastMCP

from core import (
    apply_mapping, build_correction_plan, build_plan, parse_upload,
    precheck, registry, sessions, summarise, validate,
)
from core.schemas import empty_template_table

mcp = FastMCP("cegid-import")


@mcp.tool()
def list_imports() -> dict:
    """List every import type the product supports (type, label, category)."""
    return {"imports": [i.summary() for i in registry.list()]}


@mcp.tool()
def search_imports(query: str, limit: int = 5) -> dict:
    """
    Fuzzy-search import types by the user's free-text wording.
    Use when the user names an import that is not an exact match, to offer the
    closest options for them to choose from.
    """
    return {"query": query, "results": [c.as_dict() for c in registry.search(query, limit)]}


@mcp.tool()
def resolve_import(query: str) -> dict:
    """
    Map the user's wording to a single import type and tell the caller how to
    proceed: status 'exact' (go ahead), 'ambiguous' (show candidates and ask),
    or 'none' (show the full list).
    """
    return registry.resolve(query).as_dict()


@mcp.tool()
def get_import_template(import_type: str) -> dict:
    """
    Return the empty template table for an import type: headers, per-column
    rules (type, required, max length, code table) and zero data rows — ready
    to display to the user before they upload their file.
    """
    imp = registry.get(import_type)
    if imp is None:
        return {"error": f"Unknown import type '{import_type}'.",
                "did_you_mean": [c.as_dict() for c in registry.search(import_type, 3)]}
    return empty_template_table(imp)


@mcp.tool()
def reconcile_columns(import_type: str, file_text: str, filename: str = "upload.csv") -> dict:
    """
    Plan how the uploaded file's columns map onto the template: exact matches,
    fuzzy renames to confirm with the user, wrong order (auto-fixable), missing
    and extra columns. Run at upload, before filling the template. Returns the
    mapping plan {template_order, mappings, choices, extra, order_ok, auto_ok}.
    """
    imp = registry.get(import_type)
    if imp is None:
        return {"error": f"Unknown import type '{import_type}'."}
    parsed = parse_upload(filename, file_text.encode("utf-8"))
    return build_plan(imp, parsed.headers)


@mcp.tool()
def check_file_structure(import_type: str, file_text: str, filename: str = "upload.csv") -> dict:
    """
    Condition 1 — run BEFORE filling the template. Verifies the uploaded file's
    column order and names match the template, and that required fields are
    present (including the conditional rule: if 'Intermédiaire - N°SIREN ou RNA'
    is filled, then Dénomination / Voie / Code postal / Commune are required).
    Returns {ok, columns, required_issues, messages}.
    """
    imp = registry.get(import_type)
    if imp is None:
        return {"error": f"Unknown import type '{import_type}'."}
    parsed = parse_upload(filename, file_text.encode("utf-8"))
    return precheck(imp, parsed.headers, parsed.rows)


@mcp.tool()
def plan_corrections(import_type: str, file_text: str, filename: str = "upload.csv") -> dict:
    """
    Validate a file and return a grouped correction plan: blocking errors grouped
    by (column + kind) then by identical value, each with a one-click group fix
    (clean / truncate / reformat) or per-value candidates (valid codes) so the
    user can fix many cells at once. Returns {groups, error_count, warning_count}.
    """
    imp = registry.get(import_type)
    if imp is None:
        return {"error": f"Unknown import type '{import_type}'."}
    parsed = parse_upload(filename, file_text.encode("utf-8"))
    errs = validate(imp, parsed.headers, parsed.rows)
    return build_correction_plan(imp, errs)


@mcp.tool()
def validate_file(import_type: str, file_text: str, filename: str = "upload.csv") -> dict:
    """Validate a file's contents against the import rules (later parts)."""
    imp = registry.get(import_type)
    if imp is None:
        return {"error": f"Unknown import type '{import_type}'."}
    parsed = parse_upload(filename, file_text.encode("utf-8"))
    sid = sessions.ensure(None)
    return summarise(validate(imp, parsed.headers, parsed.rows), sid)


@mcp.tool()
def import_file(import_type: str, file_text: str, filename: str = "upload.csv") -> dict:
    """Run the final import; refuses files that still contain errors (later parts)."""
    imp = registry.get(import_type)
    if imp is None:
        return {"error": f"Unknown import type '{import_type}'."}
    parsed = parse_upload(filename, file_text.encode("utf-8"))
    errs = validate(imp, parsed.headers, parsed.rows)
    blocking = [e for e in errs if e["Type"] == "Erreur"]
    if blocking:
        return {"status": "rejected", "error_count": len(blocking), "errors": blocking}
    sid = sessions.ensure(None)
    sessions.mark_imported(sid, parsed.row_count)
    return {"status": "success", "imported_rows": parsed.row_count, "session_id": sid}


if __name__ == "__main__":
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    mcp.run(transport=transport)

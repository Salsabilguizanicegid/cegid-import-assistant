"""Shared business logic for the Cegid import server (REST + MCP reuse this)."""
from .registry import registry, Registry, ImportType, MatchCandidate, ResolveResult
from .schemas import empty_template_table, full_schema, column_view
from .parsing import parse_upload, ParsedFile, ParserError
from .validation import validate, summarise
from .structure import precheck, check_columns, check_required
from .reconcile import build_plan, apply_mapping
from .corrections import (build_plan as build_correction_plan, apply_correction,
                          auto_correct, detect_junk_rows)
from .sessions import sessions, SessionStore

__all__ = [
    "registry", "Registry", "ImportType", "MatchCandidate", "ResolveResult",
    "empty_template_table", "full_schema", "column_view",
    "parse_upload", "ParsedFile", "ParserError",
    "validate", "summarise",
    "precheck", "check_columns", "check_required",
    "build_plan", "apply_mapping",
    "build_correction_plan", "apply_correction", "auto_correct", "detect_junk_rows",
    "sessions", "SessionStore",
]

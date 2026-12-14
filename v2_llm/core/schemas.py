"""Template helpers: turn an import definition into the empty grid + schema shown to the user."""

from __future__ import annotations

from .registry import ImportType


def column_view(col: dict) -> dict:
    """Normalise one column definition into a UI-friendly descriptor."""
    return {
        "index": col.get("col_index"),
        "name": col.get("name"),
        "type": col.get("type"),
        "required": bool(col.get("required", False)),
        "max_len": col.get("max_len"),
        "is_code": bool(col.get("is_code", False)),
        "ref_table": col.get("ref_table"),
        "remarques": col.get("remarques"),
    }


def empty_template_table(imp: ImportType) -> dict:
    """Empty table (headers + column metadata, no data rows) rendered beside the chat."""
    columns = [column_view(c) for c in imp.columns]
    headers = [c["name"] for c in columns]
    return {
        "type": imp.type,
        "form_id": imp.form_id,
        "label": imp.label,
        "col_count": imp.col_count,
        "headers": headers,
        "columns": columns,
        "rows": [],
        "blank_row": [""] * len(headers),
        "required_columns": [c["name"] for c in columns if c["required"]],
    }


def full_schema(imp: ImportType) -> dict:
    """Full schema: column rules (types, lengths, required, code tables) + the empty table."""
    return {
        "type": imp.type,
        "form_id": imp.form_id,
        "form_label": imp.label,
        "category": imp.category,
        "col_count": imp.col_count,
        "columns": imp.columns,
        "db_key": imp.db_key,
        "template_table": empty_template_table(imp),
    }

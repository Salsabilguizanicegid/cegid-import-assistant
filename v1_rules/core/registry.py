"""
Import-type registry: single source of truth for available imports.

Data-driven — one JSON per import type in ``schemas/`` (add an import = drop a
file). Also powers the fuzzy name matching (resolve/search) shared by the REST
API and the MCP server. Pure logic, no framework.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from rapidfuzz import fuzz, process

# Filler words users type in a chat ("je veux importer une ...") that would
# otherwise dilute the similarity score. Stripped before fuzzy matching only.
_STOPWORDS = {
    "je", "j", "veux", "voudrais", "souhaite", "aimerais", "importer", "import",
    "fichier", "une", "un", "le", "la", "les", "des", "du", "de", "d", "aux",
    "au", "a", "mon", "ma", "mes", "pour", "avec", "et", "ce", "cette", "ces",
    "qui", "que", "sur", "dans", "en", "the", "i", "want", "to", "my",
}

SCHEMAS_DIR = Path(__file__).resolve().parent.parent / "schemas"
_TABLES_FILE = SCHEMAS_DIR / "_reference_tables.json"


@dataclass
class ImportType:
    """One available import, loaded from a schema JSON file."""
    type: str
    form_id: str
    label: str
    category: str
    col_count: int
    columns: list[dict]
    aliases: list[str] = field(default_factory=list)
    schema_cached: bool = True
    db_key: str | None = None

    def summary(self) -> dict:
        """Lightweight view for list endpoints (no column detail)."""
        return {
            "type": self.type,
            "label": self.label,
            "category": self.category,
            "col_count": self.col_count,
            "schema_cached": self.schema_cached,
        }


@dataclass
class MatchCandidate:
    type: str
    label: str
    score: float  # 0..100, how close to what the user typed

    def as_dict(self) -> dict:
        return {"type": self.type, "label": self.label, "score": round(self.score, 1)}


@dataclass
class ResolveResult:
    """
    Outcome of trying to map free user text to one import type.

    status:
      * ``"exact"``     — confident single match; chatbot proceeds (step 3 → 4)
      * ``"ambiguous"`` — several plausible matches; chatbot shows the list
      * ``"none"``      — nothing close enough; chatbot shows the full list
    """
    status: str
    query: str
    match: Optional[MatchCandidate] = None
    candidates: list[MatchCandidate] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "query": self.query,
            "match": self.match.as_dict() if self.match else None,
            "candidates": [c.as_dict() for c in self.candidates],
        }


def _norm(s: str) -> str:
    """Lowercase, strip accents and surrounding noise — for robust matching."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.lower().strip()


def _norm_tokens(s: str) -> str:
    """
    Normalise to content tokens for fuzzy matching: accent-stripped, split on
    non-alphanumerics, stopwords removed. Keeps a chat sentence comparable to a
    short type label by stripping the filler.
    """
    base = _norm(s)
    toks = [t for t in re.split(r"[^a-z0-9]+", base) if t and t not in _STOPWORDS]
    return " ".join(toks)


def _combined_scorer(a: str, b: str, **kwargs) -> float:
    # Max of two scorers: token_set_ratio (order-independent, for chat
    # sentences) and WRatio (recovers intra-word typos, e.g. "mecena" → "mécénat").
    return max(fuzz.token_set_ratio(a, b), fuzz.WRatio(a, b))


class Registry:
    """Loads and serves import-type definitions from ``schemas/``."""

    EXACT_SCORE = 90.0      # ≥ → confident single match
    CANDIDATE_FLOOR = 50.0  # < → too weak to even suggest

    def __init__(self, schemas_dir: Path = SCHEMAS_DIR):
        self.schemas_dir = Path(schemas_dir)
        self._imports: dict[str, ImportType] = {}
        self._tables: dict[str, dict] = {}
        self.reload()

    def reload(self) -> None:
        """(Re)load every schema file. Files starting with ``_`` are reserved."""
        self._imports.clear()
        for path in sorted(self.schemas_dir.glob("*.json")):
            if path.name.startswith("_"):
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            imp = ImportType(
                type=data["type"],
                form_id=data.get("form_id", f"#{data['type']}"),
                label=data.get("label", data["type"]),
                category=data.get("category", "other"),
                col_count=data.get("col_count", len(data.get("columns", []))),
                columns=data.get("columns", []),
                aliases=data.get("aliases", []),
                schema_cached=data.get("schema_cached", True),
                db_key=data.get("db_key"),
            )
            self._imports[imp.type] = imp

        if _TABLES_FILE.exists():
            self._tables = json.loads(_TABLES_FILE.read_text(encoding="utf-8"))

        # NAF/APE nomenclature — kept in its own static file so the official
        # ~732-entry list can be updated without touching any validation logic.
        _naf_file = self.schemas_dir / "_naf_ape.json"
        if _naf_file.exists():
            self._tables["naf_ape"] = json.loads(_naf_file.read_text(encoding="utf-8"))

    def list(self) -> list[ImportType]:
        return list(self._imports.values())

    def get(self, import_type: str) -> Optional[ImportType]:
        """Exact lookup by type code (case-insensitive)."""
        if import_type in self._imports:
            return self._imports[import_type]
        for t, imp in self._imports.items():
            if t.lower() == (import_type or "").lower():
                return imp
        return None

    @property
    def tables(self) -> dict[str, dict]:
        return self._tables

    def _searchable(self, imp: ImportType) -> str:
        """The text bag we match a user's wording against, per import type."""
        return _norm_tokens(" ".join([imp.type, imp.label, *imp.aliases]))

    def search(self, query: str, limit: int = 5) -> list[MatchCandidate]:
        """Return import types ranked by similarity to ``query`` (best first)."""
        q = _norm_tokens(query)
        if not q:
            return []
        out: list[MatchCandidate] = []
        for imp in self._imports.values():
            hay = self._searchable(imp)
            toks = hay.split()
            base = _combined_scorer(q, hay)
            # Typing the start of a name should make it stand out clearly.
            if q in toks:
                score = 100.0                              # whole word typed
            elif any(t.startswith(q) for t in toks) and len(q) >= 3:
                score = max(base, 95.0)                     # prefix of a word (e.g. "soci")
            else:
                score = base
            out.append(MatchCandidate(type=imp.type, label=imp.label, score=float(score)))
        out.sort(key=lambda c: -c.score)
        return out[:limit] if limit else out

    def resolve(self, query: str, limit: int = 5) -> ResolveResult:
        """Map free user text to an import type → exact / ambiguous / none."""
        query = (query or "").strip()
        if not query:
            return ResolveResult(status="none", query=query, candidates=self.search("", 0))

        # direct hit on the type code or exact label → unambiguous
        exact = self.get(query)
        if exact is None:
            for imp in self._imports.values():
                if _norm(imp.label) == _norm(query):
                    exact = imp
                    break
        if exact is not None:
            return ResolveResult(
                status="exact",
                query=query,
                match=MatchCandidate(exact.type, exact.label, 100.0),
            )

        ranked = self.search(query, limit=limit)
        ranked = [c for c in ranked if c.score >= self.CANDIDATE_FLOOR]
        if ranked:
            lead = ranked[0].score
            ranked = [c for c in ranked if lead - c.score <= 15]   # keep only close rivals

        if not ranked:
            return ResolveResult(status="none", query=query, candidates=[])

        top = ranked[0]
        clear_lead = len(ranked) == 1 or (top.score - ranked[1].score) >= 15
        if top.score >= self.EXACT_SCORE and clear_lead:
            return ResolveResult(status="exact", query=query, match=top, candidates=ranked)

        return ResolveResult(status="ambiguous", query=query, candidates=ranked)


# Module-level singleton — import this everywhere.
registry = Registry()

"""
Data-driven validation: checks a parsed file against any registered import type
(types, dates, coded fields, lengths, conditional required rules).

Error shape matches the product's export:
    Type · Numéro de la ligne · Numéro de la colonne · Nom de la colonne · Description
"""

from __future__ import annotations

import re
from datetime import datetime

from .registry import ImportType, registry

# Conditional required-field rules for 2069RCI-IV, taken from the product's own
# error report ("… est obligatoire suite à la saisie de(s) champ(s) X"):
#   * a donation line exists as soon as "Montant des dons" is filled → Date (2),
#     Dénomination (5), Voie (9), Code postal (11) and Commune (12) are required;
#   * an intermediary exists as soon as its SIREN/RNA (14) is filled →
#     Dénomination (16), Voie (20), Code postal (22) and Commune (23) are required.
_CONDITIONAL_GROUPS = {
    "2069RCI-IV": {
        "Montant des dons": {2, 5, 9, 11, 12},
        "Intermédiaire - N°SIREN ou RNA": {16, 20, 22, 23},
    }
}

# Documented product anomalies tolerated (not blocking): 'C' in a Type de voie
# (btq) column is a known product bug per the spec.
_TOLERATED_CODES = {"btq": {"C"}}


def _is_blank(v: str) -> bool:
    return str(v).strip() in ("", "nan", "None")


_RANGE_RE = re.compile(r"^\s*\d+\s*[-/,;+]\s*\d+")


def _is_range_number(v: str) -> bool:
    """A street number written as a range: '8-10', '25-28', '5/7' …"""
    return bool(_RANGE_RE.match(str(v))) and len(re.findall(r"\d+", str(v))) > 1


def _luhn_ok(digits: str) -> bool:
    """Luhn checksum used by SIRET (and SIREN)."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def validate(imp: ImportType, headers: list[str], rows: list[list[str]]) -> list[dict]:
    tables = registry.tables
    cols_by_name = {c["name"].strip(): c for c in imp.columns}
    conditional = _CONDITIONAL_GROUPS.get(imp.type, {})

    # which column indices are gated by which "entity present" trigger column
    gated: dict[int, str] = {}
    for trigger, idxs in conditional.items():
        for i in idxs:
            gated[i] = trigger

    errors: list[dict] = []

    for r_i, row in enumerate(rows):
        line_num = r_i + 3  # +1 form marker, +1 header, +1 for 1-based
        record = dict(zip(headers, row))

        present = {
            trigger: not _is_blank(record.get(trigger, "")) for trigger in conditional
        }

        for name, value in record.items():
            col = cols_by_name.get(name.strip())
            if not col:
                continue
            idx = col["col_index"]
            value = "" if _is_blank(value) else str(value).strip()

            # 0. conditional coded field (e.g. APE): only checked when a trigger
            # code is present in another column on the same row. Reuses the
            # existing "required" / invalid-"code" classification — no new type.
            cc = col.get("conditional_code")
            if cc:
                trig_raw = record.get(cc["trigger_col"], "")
                trig_codes = {t.strip().upper() for t in re.split(r"[;,]", str(trig_raw)) if t.strip()}
                if cc["trigger_value"].upper() in trig_codes:
                    table = tables.get(cc["ref_table"], {})
                    norm = re.sub(r"[^0-9A-Za-z]", "", value).upper()
                    if not value:
                        errors.append(_err("Erreur", line_num, idx, name,
                            f"La zone {name} est obligatoire car « {cc['trigger_value']} » figure dans {cc['trigger_col']}.",
                            kind="required", value=""))
                    elif value in table:
                        pass                                    # already a valid code
                    elif norm in table:
                        errors.append(_err("Avertissement", line_num, idx, name,
                            f"La valeur  : '{value}' sera normalisée en '{norm}'.",
                            kind="format", value=value))        # e.g. "62.01Z"/"6201z" → "6201Z"
                    else:
                        errors.append(_err("Erreur", line_num, idx, name,
                            f"Le code {name} « {value} » n'existe pas dans la nomenclature NAF.",
                            kind="code", value=value))
                continue   # APE fully handled here (incl. the not-triggered case → skip)

            # 1. required-but-empty (respecting conditional rules)
            if col.get("required") and not value:
                trigger = gated.get(idx)
                if trigger is not None and not present.get(trigger, False):
                    continue  # entity absent → not required
                # SIRET : exigé UNIQUEMENT pour une société française. Une société
                # étrangère (Pays ≠ FR) peut légitimement ne pas avoir de SIRET.
                if col.get("type") == "SIRET":
                    pays = str(record.get("Pays*", "")).strip().upper()
                    if pays and pays not in ("FR", "FRANCE"):
                        continue
                why = (f" car « {trigger} » est renseigné." if trigger else ".")
                errors.append(_err("Erreur", line_num, idx, name,
                                    f"La zone {name} est obligatoire{why}",
                                    kind="required", value=""))
                continue

            if not value:
                continue

            # 2. coded field against a reference table
            if col.get("is_code") and col.get("ref_table"):
                valid = tables.get(col["ref_table"], {})
                if col.get("max_len") and len(value) > col["max_len"]:
                    # only short-code fields (none currently) would truncate here
                    trunc = value[: col["max_len"]]
                    errors.append(_err("Avertissement", line_num, idx, name,
                                       f"La valeur  : '{value}' est tronquée en '{trunc}'.",
                                       kind="length", value=value))
                    value = trunc
                if value and value not in valid:
                    # Any non-empty value that is not an exact reference code is an
                    # error (RUE / AVENUE / BOULEVARD / CARREFOUR alike). The user
                    # chooses a B/T/Q code or empties it.
                    e = _err("Erreur", line_num, idx, name,
                             f"Colonne {name} : La valeur {value} n'est pas autorisée",
                             kind="code", value=value)
                    errors.append(e)
                continue

            # 3. text length
            if col.get("type") == "Texte" and col.get("max_len") and len(value) > col["max_len"]:
                trunc = value[: col["max_len"]]
                errors.append(_err("Avertissement", line_num, idx, name,
                                   f"La valeur  : '{value}' est tronquée en '{trunc}'.",
                                   kind="length", value=value))
            # 3b. a street number given as a range ("8-10", "5-7") — regardless of
            # length — is not a single number; flag it so it is reduced to the first.
            elif "N° de voie" in name and _is_range_number(value):
                first = re.findall(r"\d+", value)[0]
                errors.append(_err("Avertissement", line_num, idx, name,
                                   f"La valeur  : '{value}' sera réduite au premier numéro '{first}'.",
                                   kind="length", value=value))

            # 3c. SIRET : 14 digits + Luhn. Spaces → warning (normalised);
            # any non-digit text (e.g. "N/A") → blocking error.
            if col.get("type") == "SIRET":
                stripped = re.sub(r"[\s\u00a0]", "", value)
                if not stripped.isdigit():
                    errors.append(_err("Erreur", line_num, idx, name,
                                       f"La valeur '{value}' n'est pas un SIRET valide (chiffres attendus).",
                                       kind="siret", value=value))
                elif len(stripped) != 14 or not _luhn_ok(stripped):
                    errors.append(_err("Erreur", line_num, idx, name,
                                       f"Le SIRET '{value}' est invalide (14 chiffres, contrôle de Luhn).",
                                       kind="siret", value=value))
                elif stripped != value:
                    errors.append(_err("Avertissement", line_num, idx, name,
                                       f"La valeur  : '{value}' sera normalisée en '{stripped}'.",
                                       kind="format", value=value))
                continue

            # 4. numeric
            if col.get("type") == "Numérique":
                cleaned = re.sub(r"[\s\u00a0]", "", value).replace(",", ".").replace("€", "")
                try:
                    float(cleaned)
                except ValueError:
                    errors.append(_err("Erreur", line_num, idx, name,
                                       f"La valeur '{value}' n'est pas un nombre valide pour la colonne {name}.",
                                       kind="number", value=value))
                else:
                    # Parseable but not clean ("1 000 €"): the reference corrected
                    # file stores the bare number, so surface the normalisation.
                    if cleaned != value:
                        errors.append(_err("Avertissement", line_num, idx, name,
                                           f"La valeur  : '{value}' sera normalisée en '{cleaned}'.",
                                           kind="format", value=value))

            # 5. date JJ/MM/AAAA
            if col.get("type") == "JJ/MM/AAAA":
                try:
                    datetime.strptime(value, "%d/%m/%Y")
                except ValueError:
                    errors.append(_err("Erreur", line_num, idx, name,
                                       f"La valeur '{value}' ne respecte pas le format JJ/MM/AAAA.",
                                       kind="date", value=value))

    return errors


def _err(type_: str, line: int, col: int, name: str, desc: str,
         kind: str = "other", value: str = "") -> dict:
    return {
        "Type": type_,
        "Numéro de la ligne": line,
        "Numéro de la colonne": col,
        "Nom de la colonne": name,
        "Description": desc,
        "kind": kind,      # machine category for grouping corrections
        "value": value,    # the offending cell value
    }


def summarise(errors: list[dict], session_id: str) -> dict:
    e = sum(1 for x in errors if x["Type"] == "Erreur")
    w = sum(1 for x in errors if x["Type"] == "Avertissement")
    return {
        "session_id": session_id,
        "valid": e == 0,
        "error_count": e,
        "warning_count": w,
        "errors": errors,
    }
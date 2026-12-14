"""
Terminal walkthrough of the chatbot flow, driven directly by the shared
``core`` (no running server needed): resolve import name → show empty template
→ parse an uploaded file.

Run:  python chatbot_part1.py --demo     (scripted)   |   python chatbot_part1.py  (interactive)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from core import parse_upload, registry
from core.schemas import empty_template_table

UPLOAD_DIR = Path(__file__).resolve().parent / "data"


def bot(msg: str):
    print(f"\n🤖  {msg}")


def user(msg: str):
    print(f"\n🧑  {msg}")


def show_table(table: dict, max_cols: int = 6):
    cols = table["columns"][:max_cols]
    more = table["col_count"] - len(cols)
    print(f"\n    ┌─ Template: {table['label']}  ({table['col_count']} colonnes) ─")
    for c in cols:
        req = "obligatoire" if c["required"] else "facultatif"
        extra = f", max {c['max_len']}" if c["max_len"] else ""
        code = f", code:{c['ref_table']}" if c["is_code"] else ""
        print(f"    │  {c['index']:>2}. {c['name']:<42} [{c['type']}, {req}{extra}{code}]")
    if more > 0:
        print(f"    │  … (+{more} colonnes)")
    print(f"    │  (table vide — 0 ligne) — l'upload est maintenant débloqué.")
    print("    └" + "─" * 60)


class Part1Chatbot:
    def __init__(self):
        self.chosen = None          # chosen ImportType
        self.template_shown = False  # the upload gate

    # step 2
    def offer_list(self):
        bot("Voici les imports disponibles :")
        for i in registry.list():
            print(f"      • {i.type:<14} — {i.label}")

    # step 3
    def resolve(self, answer: str) -> bool:
        res = registry.resolve(answer)
        if res.status == "exact":
            self.chosen = registry.get(res.match.type)
            bot(f"Parfait — « {self.chosen.label} » ({self.chosen.type}). On continue.")
            return True
        if res.status == "ambiguous":
            bot("Je n'ai pas trouvé ce nom exact. Vouliez-vous dire :")
            for n, c in enumerate(res.candidates, 1):
                print(f"      {n}. {c.type:<14} — {c.label}   ({c.score:.0f}%)")
            return False
        bot("Je n'ai pas reconnu ce nom. Voici la liste complète :")
        self.offer_list()
        return False

    # steps 4-5
    def show_template(self):
        table = empty_template_table(self.chosen)
        bot(f"Voici le template attendu pour « {self.chosen.label} » :")
        show_table(table)
        self.template_shown = True  # gate opens
        return table

    # step 6 (gated)
    def accept_upload(self, filename: str, content: bytes):
        if not self.template_shown:
            bot("⛔ Upload bloqué : le template doit d'abord être affiché.")
            return None
        parsed = parse_upload(filename, content)
        bot(f"Fichier reçu : {filename} — {parsed.row_count} ligne(s), "
            f"format {parsed.source_format}, encodage {parsed.encoding}.")
        if parsed.form_id:
            print(f"      Marqueur de formulaire détecté : {parsed.form_id}")
        prev = parsed.preview(3)
        print(f"      Aperçu ({len(prev['rows'])} prem. lignes) :")
        for row in prev["rows"]:
            print("       ", " | ".join(row[:5]), "…")
        bot("✅ Contexte prêt. (La suite — mapping/validation — viendra aux parties suivantes.)")
        return parsed


def run_demo():
    cb = Part1Chatbot()

    print("=" * 64)
    print("  CHATBOT D'IMPORT — PARTIE 1 (étapes 1-6)   ·   démo 2069RCI-IV")
    print("=" * 64)

    # step 1
    bot("Bonjour ! Quel fichier souhaitez-vous importer ?")

    # step 3 — first a TYPO'd / partial name to show the "similar names" branch
    user("je veux importer un fichier de mecena")  # typo for "mécénat"
    cb.resolve("je veux importer un fichier de mecena")

    # user then picks the exact one from the suggestions
    user("2069RCI-IV")
    assert cb.resolve("2069RCI-IV")

    # steps 4-5
    cb.show_template()

    # step 6 — gate demonstration then real upload
    test_file = UPLOAD_DIR / "2069RCI-IV.csv"
    content = test_file.read_bytes()
    cb.accept_upload(test_file.name, content)

    print("\n" + "=" * 64)
    print("  FIN PARTIE 1 — flux complet validé sur 2069RCI-IV ✅")
    print("=" * 64)


def run_interactive():
    cb = Part1Chatbot()
    bot("Bonjour ! Quel fichier souhaitez-vous importer ? (Ctrl-C pour quitter)")
    cb.offer_list()
    while cb.chosen is None:
        try:
            ans = input("\n🧑  > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nAu revoir.")
            return
        cb.resolve(ans)
    cb.show_template()
    print("\n(Étape 6 : déposez votre fichier — non géré dans ce mode console.)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true", help="run the scripted 2069RCI-IV demo")
    args = ap.parse_args()
    run_demo() if args.demo or not sys.stdin.isatty() else run_interactive()

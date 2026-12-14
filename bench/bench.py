"""
bench.py — banc de comparaison  v1 (règles)  vs  v2 (LLM)
=========================================================
Rejoue les MÊMES fichiers sur les deux versions et mesure :
  • TEMPS   : durée de la validation (le "cerveau") par fichier ;
  • COÛT    : tokens consommés par le LLM (v2) + estimation en € ; v1 = 0 ;
  • QUALITÉ : accord des anomalies détectées. La version RÈGLES (v1) sert de
              référence (déterministe), et on mesure la v2 (LLM) contre elle :
              - vrais positifs (TP) : anomalie trouvée par les DEUX,
              - faux négatifs (FN)  : trouvée par v1, MANQUÉE par le LLM,
              - faux positifs (FP)  : INVENTÉE par le LLM (pas dans v1),
              puis précision, rappel et F1.

Chaque version tourne dans son propre processus (cwd = racine du projet) pour
éviter le conflit de package `core`. La v2 appelle réellement Azure : lance donc
ce script sur ta machine (le LLM est injoignable depuis le bac à sable).

Usage :
    python bench.py                         # chemins par défaut (voir ci-dessous)
    python bench.py <dir_v1> <dir_v2>        # chemins explicites

Sortie : un tableau dans le terminal + un rapport `rapport_comparaison.html`.
"""
import collections
import datetime
import html
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))

# --- CONFIG -------------------------------------------------------------------
# Chemins des deux projets (modifiables en argument de ligne de commande).
DEFAULT_V1 = os.path.normpath(os.path.join(HERE, "..", "v1_rules"))
DEFAULT_V2 = os.path.normpath(os.path.join(HERE, "..", "v2_llm"))

# Fichiers rejoués (doivent exister dans data/ des deux projets).
FILES = [
    "SOCIETES_complexe.csv",
    "SOCIETES_correct.csv",
    "SOCIETES_Valid.csv",
    "2069RCI-IV_complexe.csv",
    "2069RCI-IV_correct.csv",
]

# ⚠️ TARIF Azure gpt-5-mini — AJUSTE selon ta facturation réelle (USD / 1M tokens).
PRICE_INPUT_PER_M = 0.25      # prix 1M tokens d'entrée (prompt)
PRICE_OUTPUT_PER_M = 2.00     # prix 1M tokens de sortie (completion)
CURRENCY = "$"


# --- exécution d'une version --------------------------------------------------
def run_version(proj_dir: str) -> dict:
    if not os.path.isdir(proj_dir):
        raise SystemExit(f"Dossier introuvable : {proj_dir}")
    out_fd, out_path = tempfile.mkstemp(suffix=".json")
    os.close(out_fd)
    worker = os.path.join(HERE, "worker.py")
    proc = subprocess.run([sys.executable, worker, out_path, *FILES],
                          cwd=proj_dir, capture_output=True, text=True)
    if proc.returncode != 0:
        raise SystemExit(f"Échec worker dans {proj_dir} :\n{proc.stderr[-1500:]}")
    with open(out_path, encoding="utf-8") as fh:
        data = json.load(fh)
    os.remove(out_path)
    return data


# --- comparaison des anomalies ------------------------------------------------
def _counter(findings):
    # clé d'accord : (colonne, type d'anomalie, valeur) — robuste au n° de ligne
    return collections.Counter((f[0], f[1], f[2]) for f in findings)


def compare_file(f1: dict, f2: dict) -> dict:
    c1, c2 = _counter(f1["findings"]), _counter(f2["findings"])
    keys = set(c1) | set(c2)
    tp = sum(min(c1[k], c2[k]) for k in keys)          # trouvées par les deux
    fn = sum(max(0, c1[k] - c2[k]) for k in keys)      # v1 a, v2 manque
    fp = sum(max(0, c2[k] - c1[k]) for k in keys)      # v2 invente
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    f1s = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0

    missed = [list(k) for k in keys for _ in range(max(0, c1[k] - c2[k]))]
    invented = [list(k) for k in keys for _ in range(max(0, c2[k] - c1[k]))]

    tok = f2.get("tokens") or {}
    total_tok = tok.get("total", 0)
    cost = (tok.get("prompt", 0) / 1e6 * PRICE_INPUT_PER_M
            + tok.get("completion", 0) / 1e6 * PRICE_OUTPUT_PER_M)
    return {
        "file": f1["file"], "rows": f1["rows"],
        "n_v1": len(f1["findings"]), "n_v2": len(f2["findings"]),
        "t_v1": f1["seconds"], "t_v2": f2["seconds"],
        "tp": tp, "fn": fn, "fp": fp,
        "precision": precision, "recall": recall, "f1": f1s,
        "tokens": total_tok, "cost": cost,
        "missed": missed, "invented": invented,
        "err_v2": f2.get("error"),
    }


# --- rendu --------------------------------------------------------------------
def print_console(rows, model):
    print("\n" + "=" * 92)
    print(f"  COMPARAISON  v1 (règles)  vs  v2 (LLM : {model})")
    print("=" * 92)
    head = f"{'Fichier':26} {'lignes':>6} {'t.v1':>7} {'t.v2':>8} {'tokens':>8} {'coût':>8} {'P':>5} {'R':>5} {'F1':>5}"
    print(head); print("-" * 92)
    for r in rows:
        print(f"{r['file']:26} {r['rows']:>6} {r['t_v1']:>6.3f}s {r['t_v2']:>7.3f}s "
              f"{r['tokens']:>8} {CURRENCY}{r['cost']:>6.4f} "
              f"{r['precision']*100:>4.0f}% {r['recall']*100:>4.0f}% {r['f1']*100:>4.0f}%")
    tv1 = sum(r["t_v1"] for r in rows); tv2 = sum(r["t_v2"] for r in rows)
    tok = sum(r["tokens"] for r in rows); cost = sum(r["cost"] for r in rows)
    tp = sum(r["tp"] for r in rows); fn = sum(r["fn"] for r in rows); fp = sum(r["fp"] for r in rows)
    P = tp / (tp + fp) if (tp + fp) else 1.0
    R = tp / (tp + fn) if (tp + fn) else 1.0
    F = 2 * P * R / (P + R) if (P + R) else 0.0
    print("-" * 92)
    print(f"{'TOTAL':26} {'':>6} {tv1:>6.3f}s {tv2:>7.3f}s {tok:>8} {CURRENCY}{cost:>6.4f} "
          f"{P*100:>4.0f}% {R*100:>4.0f}% {F*100:>4.0f}%")
    slow = (tv2 / tv1) if tv1 else float("inf")
    print("=" * 92)
    print(f"  Le LLM est ~{slow:.0f}× plus lent et coûte {CURRENCY}{cost:.4f} "
          f"(règles : 0 token, 0 €).")
    print(f"  Accord avec les règles : TP={tp}  manqués(FN)={fn}  inventés(FP)={fp}\n")
    return {"tv1": tv1, "tv2": tv2, "tok": tok, "cost": cost,
            "tp": tp, "fn": fn, "fp": fp, "P": P, "R": R, "F": F, "slow": slow}


def write_html(rows, tot, model, path):
    def pct(x): return f"{x*100:.0f}%"
    def badge(x):
        c = "#16a34a" if x >= 0.9 else ("#d97706" if x >= 0.7 else "#dc2626")
        return f'<span style="color:{c};font-weight:600">{pct(x)}</span>'

    trs = ""
    for r in rows:
        err = f' · <span style="color:#dc2626">⚠ {html.escape(str(r["err_v2"]))}</span>' if r["err_v2"] else ""
        trs += f"""<tr>
      <td class="f">{html.escape(r['file'])}{err}</td>
      <td class="n">{r['rows']}</td>
      <td class="n">{r['n_v1']}</td><td class="n">{r['n_v2']}</td>
      <td class="n">{r['t_v1']:.3f}s</td><td class="n hl">{r['t_v2']:.3f}s</td>
      <td class="n">{r['tokens']:,}</td><td class="n">{CURRENCY}{r['cost']:.4f}</td>
      <td class="n">{r['tp']}</td><td class="n" style="color:#d97706">{r['fn']}</td>
      <td class="n" style="color:#dc2626">{r['fp']}</td>
      <td class="n">{badge(r['precision'])}</td><td class="n">{badge(r['recall'])}</td>
      <td class="n">{badge(r['f1'])}</td>
    </tr>"""

    # détails des désaccords
    details = ""
    for r in rows:
        if not (r["missed"] or r["invented"]):
            continue
        items = ""
        for m in r["missed"]:
            items += f'<li><b style="color:#d97706">Manqué</b> — {html.escape(m[0])} · {html.escape(m[1])} · « {html.escape(m[2])} »</li>'
        for m in r["invented"]:
            items += f'<li><b style="color:#dc2626">Inventé</b> — {html.escape(m[0])} · {html.escape(m[1])} · « {html.escape(m[2])} »</li>'
        details += f'<h3>{html.escape(r["file"])}</h3><ul>{items}</ul>'
    if not details:
        details = '<p class="ok">✅ Aucun désaccord : le LLM a trouvé exactement les mêmes anomalies que les règles.</p>'

    slow = f"{tot['slow']:.0f}×" if tot["tv1"] else "∞"
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    doc = f"""<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Comparaison règles vs LLM</title>
<style>
  :root{{--bg:#f6f8fc;--card:#fff;--ink:#0f172a;--mut:#64748b;--line:#e2e8f0;--accent:#2563eb}}
  *{{box-sizing:border-box}} body{{margin:0;background:var(--bg);color:var(--ink);
    font:15px/1.5 -apple-system,Segoe UI,Roboto,sans-serif;padding:28px}}
  .wrap{{max-width:1100px;margin:0 auto}}
  h1{{font-size:24px;margin:0 0 4px}} .sub{{color:var(--mut);margin:0 0 22px}}
  .cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:14px;margin-bottom:24px}}
  .card{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px}}
  .card .k{{color:var(--mut);font-size:13px}} .card .v{{font-size:26px;font-weight:700;margin-top:4px}}
  table{{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);
    border-radius:14px;overflow:hidden;font-size:13.5px}}
  th,td{{padding:9px 10px;text-align:left;border-bottom:1px solid var(--line)}}
  th{{background:#f1f5f9;color:var(--mut);font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.03em}}
  td.n{{text-align:right;font-variant-numeric:tabular-nums}} td.f{{font-weight:600}}
  td.hl{{background:#eff6ff;font-weight:600}}
  tr.tot td{{background:#0f172a;color:#fff;font-weight:700;border:none}}
  tr.tot td .b{{color:#fff}}
  .note{{background:#fffbeb;border:1px solid #fde68a;border-radius:12px;padding:14px 16px;margin:22px 0;color:#92400e}}
  h2{{margin:28px 0 10px;font-size:18px}} h3{{margin:16px 0 6px;font-size:15px}}
  ul{{margin:4px 0 14px;padding-left:20px}} li{{margin:2px 0}}
  .ok{{color:#16a34a;font-weight:600}}
  .foot{{color:var(--mut);font-size:12px;margin-top:30px;border-top:1px solid var(--line);padding-top:12px}}
</style></head><body><div class="wrap">
  <h1>Comparaison — moteur de règles vs moteur LLM</h1>
  <p class="sub">Modèle : <b>{html.escape(str(model))}</b> · {len(rows)} fichiers rejoués · {now}
     · tarif {CURRENCY}{PRICE_INPUT_PER_M}/1M entrée, {CURRENCY}{PRICE_OUTPUT_PER_M}/1M sortie</p>

  <div class="cards">
    <div class="card"><div class="k">Temps total — règles</div><div class="v">{tot['tv1']:.2f}s</div></div>
    <div class="card"><div class="k">Temps total — LLM</div><div class="v" style="color:var(--accent)">{tot['tv2']:.1f}s</div></div>
    <div class="card"><div class="k">LLM plus lent</div><div class="v">{slow}</div></div>
    <div class="card"><div class="k">Coût LLM</div><div class="v">{CURRENCY}{tot['cost']:.4f}</div></div>
    <div class="card"><div class="k">Tokens</div><div class="v">{tot['tok']:,}</div></div>
    <div class="card"><div class="k">F1 vs règles</div><div class="v">{pct(tot['F'])}</div></div>
  </div>

  <table>
    <thead><tr>
      <th>Fichier</th><th>Lignes</th><th>Anom. v1</th><th>Anom. v2</th>
      <th>Temps v1</th><th>Temps v2</th><th>Tokens</th><th>Coût</th>
      <th>TP</th><th>FN</th><th>FP</th><th>Préc.</th><th>Rappel</th><th>F1</th>
    </tr></thead>
    <tbody>{trs}
      <tr class="tot">
        <td>TOTAL</td><td class="n">—</td><td class="n">—</td><td class="n">—</td>
        <td class="n">{tot['tv1']:.3f}s</td><td class="n">{tot['tv2']:.3f}s</td>
        <td class="n">{tot['tok']:,}</td><td class="n">{CURRENCY}{tot['cost']:.4f}</td>
        <td class="n">{tot['tp']}</td><td class="n">{tot['fn']}</td><td class="n">{tot['fp']}</td>
        <td class="n">{pct(tot['P'])}</td><td class="n">{pct(tot['R'])}</td><td class="n">{pct(tot['F'])}</td>
      </tr>
    </tbody>
  </table>

  <div class="note"><b>Lecture.</b> La version <b>règles</b> sert de référence (déterministe, 0 token).
    <b>TP</b> = anomalie trouvée par les deux · <b>FN</b> = trouvée par les règles mais <i>manquée</i> par le LLM
    · <b>FP</b> = <i>inventée</i> par le LLM. <b>Précision</b> = TP/(TP+FP), <b>Rappel</b> = TP/(TP+FN).</div>

  <h2>Désaccords détaillés</h2>
  {details}

  <p class="foot">Les prix sont une estimation à ajuster selon ton tarif Azure réel (constantes en haut de <code>bench.py</code>).
     Le temps des règles est quasi nul ; celui du LLM dépend de la latence réseau et du modèle.</p>
</div></body></html>"""
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(doc)


def main():
    v1_dir = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_V1
    v2_dir = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_V2
    print(f"v1 (règles) : {v1_dir}")
    print(f"v2 (LLM)    : {v2_dir}")

    print("\n▶ Exécution v1 (règles)…")
    d1 = run_version(v1_dir)
    print("▶ Exécution v2 (LLM — appels Azure réels, patiente…)")
    d2 = run_version(v2_dir)

    by1 = {f["file"]: f for f in d1["files"]}
    rows = []
    for f2 in d2["files"]:
        f1 = by1.get(f2["file"])
        if not f1:
            continue
        rows.append(compare_file(f1, f2))

    tot = print_console(rows, d2.get("model"))
    out_html = os.path.join(HERE, "rapport_comparaison.html")
    write_html(rows, tot, d2.get("model"), out_html)
    print(f"📄 Rapport HTML : {out_html}\n")


if __name__ == "__main__":
    main()

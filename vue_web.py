"""
vue_web.py — Vue Web Interactive & Banc de Test Navigateur (100 % Python stdlib).

Permet de tester et piloter l'ensemble du projet `jobs-insights` (Livrable 3 — Mamadou)
directement depuis un navigateur Web, sans aucune dépendance externe supplémentaire :
- Tableau de bord : `--verifier` (19 contrôles PASS/FAIL), tests unitaires hors ligne (`unittest`),
  statistiques des 5 sources et journal `data/historique-collectes.csv`.
- Explorateur d'offres TI : filtres multicritères (`--filtrer`), badge `NOUVELLE`, mention
  « Aussi publié sur : ... » (`doublons`), téléchargement CSV Excel et Format Commun `JobOffer` (18 champs).
- Nouveautés & Disparues : visualisation en direct de `--nouveautes`.
- Assistant JobTailor (`--cv` et `--lettre`) : matching ATS exact côté Python (avec support `.docx`
  ou exemples prêts à charger) et audit *Vous / Moi / Nous* sur n'importe quelle offre.
- Actions pipeline : consolidation hors ligne, nettoyage du cache (`--nettoyer-cache`),
  purge (`--purger` avec option `--garder-historique`) et collecte live (`--collecte-complete`).

Usage :
    python vue_web.py
    python poc_guichet_cnp_v2.py --web --port 8000
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import csv
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import threading
import unittest
from urllib.parse import parse_qs, urlparse
import webbrowser
import zipfile
import xml.etree.ElementTree as ET

from assistant_et_interface import (
    audit_cover_letter,
    export_common_format_json,
    filter_offers,
    generate_interactive_html_portal,
    load_offers_from_json,
    match_cv_against_offers,
    validate_common_format_records,
)
from cache_http import clean_cache
from enrichissement import CNP_2021_TI_DICT
from modele import CACHE_DIR, DATA_DIR, JobBankOffer
from pipeline import (
    consolidate_data_directory,
    purge_generated_outputs,
    run_autonomous_full_collection,
    verify_generated_dataset,
)

PROJECT_DIR = Path(__file__).resolve().parent


def _read_docx_bytes(raw_bytes: bytes) -> str:
    """Extrait le texte brut d'un fichier `.docx` envoyé depuis le navigateur."""
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    paragraphs: list[str] = []
    for p in root.iter():
        if p.tag.endswith("}p"):
            texts = [t.text for t in p.iter() if t.tag.endswith("}t") and t.text]
            if texts:
                paragraphs.append("".join(texts))
    return "\n".join(paragraphs).strip()


def _safe_load_offers(data_dir: Path) -> list[JobBankOffer]:
    unified_path = data_dir / "offres_unifiees.json"
    if not unified_path.is_file():
        return []
    try:
        return load_offers_from_json(unified_path)
    except (OSError, ValueError, json.JSONDecodeError):
        return []


def _read_history_rows(data_dir: Path) -> list[dict[str, str]]:
    hist_path = data_dir / "historique-collectes.csv"
    if not hist_path.is_file():
        return []
    try:
        with hist_path.open("r", encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f, delimiter=";"))
    except (OSError, UnicodeDecodeError):
        return []


def _cache_summary(cache_dir: Path) -> dict[str, object]:
    if not cache_dir.is_dir():
        return {"files": 0, "bytes": 0, "mo": 0.0}
    files = [p for p in cache_dir.glob("*.json") if p.is_file()]
    total_bytes = sum(p.stat().st_size for p in files)
    return {
        "files": len(files),
        "bytes": total_bytes,
        "mo": round(total_bytes / (1024 * 1024), 2),
    }


def build_web_dashboard_html() -> str:
    """Construit la page HTML/CSS/JS du banc de test Web local (rendu XSS-safe via textContent)."""
    cnp_json = json.dumps(CNP_2021_TI_DICT, ensure_ascii=False).replace("</", "<\\/")
    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Jobs-Insights — Vue Web &amp; Banc de Test (Mamadou)</title>
  <style>
    :root {{
      --bg: #0b1120;
      --panel: #111827;
      --card: #1e293b;
      --border: #334155;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-dark: #0284c7;
      --green: #22c55e;
      --red: #ef4444;
      --orange: #f59e0b;
      --purple: #a855f7;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }}
    header {{
      background: linear-gradient(135deg, #0f172a 0%, #1d4ed8 100%);
      border-bottom: 1px solid var(--border);
      padding: 1rem 1.5rem;
    }}
    .wrap {{ max-width: 1420px; margin: 0 auto; }}
    .header-top {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 1rem;
    }}
    h1 {{ margin: 0; font-size: 1.35rem; }}
    .sub {{ color: #cbd5e1; font-size: 0.88rem; margin-top: 0.2rem; }}
    .tabs {{
      display: flex;
      flex-wrap: wrap;
      gap: 0.5rem;
      margin-top: 1rem;
    }}
    .tab-btn {{
      background: rgba(15, 23, 42, 0.7);
      color: #e2e8f0;
      border: 1px solid rgba(255,255,255,0.2);
      border-radius: 8px;
      padding: 0.5rem 0.95rem;
      cursor: pointer;
      font-weight: 600;
      font-size: 0.88rem;
    }}
    .tab-btn.active {{
      background: var(--accent);
      color: #0f172a;
      border-color: var(--accent);
    }}
    main {{ padding: 1.25rem 1.5rem 2.5rem; }}
    .tab-panel {{ display: none; }}
    .tab-panel.active {{ display: block; }}
    .kpi-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(185px, 1fr));
      gap: 0.9rem;
      margin-bottom: 1.25rem;
    }}
    .kpi {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 0.9rem 1rem;
    }}
    .kpi-label {{ font-size: 0.78rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.03em; }}
    .kpi-val {{ font-size: 1.55rem; font-weight: 800; color: var(--accent); margin-top: 0.2rem; }}
    .grid-2 {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(380px, 1fr));
      gap: 1.1rem;
      margin-bottom: 1.25rem;
    }}
    .layout-sidebar {{
      display: grid;
      grid-template-columns: 330px 1fr;
      gap: 1.1rem;
    }}
    @media (max-width: 960px) {{
      .layout-sidebar {{ grid-template-columns: 1fr; }}
    }}
    .box {{
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 1rem 1.15rem;
      margin-bottom: 1rem;
    }}
    .box h2 {{
      margin: 0 0 0.8rem 0;
      font-size: 1.02rem;
      color: var(--accent);
      border-bottom: 1px solid var(--border);
      padding-bottom: 0.45rem;
    }}
    .btn {{
      background: var(--accent);
      color: #0f172a;
      border: none;
      border-radius: 8px;
      padding: 0.5rem 0.9rem;
      font-weight: 700;
      font-size: 0.85rem;
      cursor: pointer;
      text-decoration: none;
      display: inline-block;
    }}
    .btn:hover {{ background: var(--accent-dark); color: #fff; }}
    .btn:disabled {{ opacity: 0.5; cursor: not-allowed; }}
    .btn-sec {{ background: #334155; color: var(--text); }}
    .btn-danger {{ background: #b91c1c; color: #fff; }}
    .btn-green {{ background: #16a34a; color: #fff; }}
    .btn-row {{ display: flex; flex-wrap: wrap; gap: 0.5rem; margin: 0.5rem 0; }}
    .field {{ margin-bottom: 0.7rem; }}
    .field label {{ display: block; font-size: 0.8rem; color: var(--muted); margin-bottom: 0.25rem; font-weight: 600; }}
    input[type="text"], input[type="number"], select, textarea {{
      width: 100%;
      background: #0b1120;
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.48rem 0.65rem;
      font-size: 0.87rem;
    }}
    textarea {{ min-height: 110px; font-family: inherit; resize: vertical; }}
    .check-item {{
      display: flex;
      align-items: center;
      gap: 0.55rem;
      padding: 0.38rem 0.5rem;
      border-bottom: 1px solid rgba(51,65,85,0.5);
      font-size: 0.86rem;
    }}
    .pill-pass {{
      background: rgba(34,197,94,0.18);
      color: #4ade80;
      border: 1px solid var(--green);
      border-radius: 6px;
      padding: 0.1rem 0.45rem;
      font-weight: 700;
      font-size: 0.74rem;
      min-width: 48px;
      text-align: center;
    }}
    .pill-fail {{
      background: rgba(239,68,68,0.18);
      color: #f87171;
      border: 1px solid var(--red);
      border-radius: 6px;
      padding: 0.1rem 0.45rem;
      font-weight: 700;
      font-size: 0.74rem;
      min-width: 48px;
      text-align: center;
    }}
    pre.console {{
      background: #020617;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.75rem;
      font-size: 0.8rem;
      color: #cbd5e1;
      overflow-x: auto;
      max-height: 360px;
      white-space: pre-wrap;
    }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.84rem; }}
    th, td {{ text-align: left; padding: 0.45rem 0.55rem; border-bottom: 1px solid var(--border); }}
    th {{ color: var(--accent); font-size: 0.78rem; text-transform: uppercase; }}
    .offer-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 1rem 1.15rem;
      margin-bottom: 0.85rem;
    }}
    .offer-top {{ display: flex; justify-content: space-between; gap: 0.75rem; flex-wrap: wrap; align-items: flex-start; }}
    .offer-title {{ margin: 0; font-size: 1.05rem; color: #fff; }}
    .offer-meta {{ color: var(--accent); font-weight: 600; font-size: 0.88rem; margin-top: 0.15rem; }}
    .badges {{ display: flex; flex-wrap: wrap; gap: 0.35rem; margin: 0.5rem 0; }}
    .badge {{
      font-size: 0.74rem;
      padding: 0.16rem 0.5rem;
      border-radius: 6px;
      background: #0f172a;
      border: 1px solid var(--border);
      color: var(--muted);
    }}
    .badge-new {{ background: rgba(56,189,248,0.2); border-color: var(--accent); color: #7dd3fc; font-weight: 700; }}
    .badge-stage {{ background: rgba(34,197,94,0.18); border-color: var(--green); color: #4ade80; font-weight: 700; }}
    .badge-dup {{ background: rgba(245,158,11,0.15); border-color: var(--orange); color: #fcd34d; }}
    .badge-score {{ background: rgba(168,85,247,0.18); border-color: var(--purple); color: #d8b4fe; font-weight: 700; }}
    .skills {{ display: flex; flex-wrap: wrap; gap: 0.3rem; margin: 0.45rem 0; }}
    .sk {{ font-size: 0.73rem; padding: 0.14rem 0.48rem; border-radius: 999px; background: rgba(56,189,248,0.12); color: #7dd3fc; border: 1px solid rgba(56,189,248,0.3); }}
    .sk-ok {{ background: rgba(34,197,94,0.2); color: #86efac; border-color: var(--green); }}
    .sk-miss {{ background: rgba(245,158,11,0.15); color: #fcd34d; border-color: var(--orange); }}
    .bar-row {{ display: flex; align-items: center; gap: 0.5rem; margin: 0.3rem 0; font-size: 0.82rem; }}
    .bar-label {{ width: 170px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .bar-track {{ flex: 1; background: #0b1120; height: 10px; border-radius: 999px; overflow: hidden; }}
    .bar-fill {{ background: var(--accent); height: 100%; border-radius: 999px; }}
  </style>
</head>
<body>
  <header>
    <div class="wrap">
      <div class="header-top">
        <div>
          <h1>Jobs-Insights — Vue Web &amp; Banc de Test Interactif (Mamadou)</h1>
          <div class="sub">Pilote et teste tout le projet depuis le navigateur : collecte 5 sources, --verifier, tests unitaires, nouveautés, doublons, CV/ATS, lettre et cache.</div>
        </div>
        <div class="btn-row">
          <a class="btn btn-sec" href="/api/export-csv">Exporter CSV Excel</a>
          <button class="btn btn-sec" id="btn-refresh-all" type="button">Rafraîchir</button>
        </div>
      </div>
      <nav class="tabs">
        <button class="tab-btn active" data-tab="tab-dashboard">1. Tableau de bord &amp; Tests</button>
        <button class="tab-btn" data-tab="tab-offers">2. Offres &amp; Filtres</button>
        <button class="tab-btn" data-tab="tab-changes">3. Nouveautés &amp; Disparues</button>
        <button class="tab-btn" data-tab="tab-jobtailor">4. Assistant CV &amp; Lettre</button>
        <button class="tab-btn" data-tab="tab-actions">5. Pipeline &amp; Maintenance</button>
      </nav>
    </div>
  </header>

  <main class="wrap">
    <!-- TAB 1: DASHBOARD & VERIFICATION -->
    <section id="tab-dashboard" class="tab-panel active">
      <div class="kpi-grid">
        <div class="kpi"><div class="kpi-label">Offres TI unifiées</div><div class="kpi-val" id="kpi-total">0</div></div>
        <div class="kpi"><div class="kpi-label">Sources actives</div><div class="kpi-val" id="kpi-sources">0 / 5</div></div>
        <div class="kpi"><div class="kpi-label">Nouvelles / Disparues</div><div class="kpi-val" id="kpi-changes">0 / 0</div></div>
        <div class="kpi"><div class="kpi-label">Doublons fusionnés</div><div class="kpi-val" id="kpi-dups">0</div></div>
        <div class="kpi"><div class="kpi-label">Cache disque</div><div class="kpi-val" id="kpi-cache">0 Mo</div></div>
      </div>

      <div class="grid-2">
        <div class="box">
          <h2>Contrôle automatique (`--verifier` — 19 règles + JobOffer)</h2>
          <div class="btn-row">
            <button class="btn" id="btn-run-verifier" type="button">Lancer --verifier</button>
            <button class="btn btn-sec" id="btn-view-common" type="button">Valider Format Commun (18 champs)</button>
          </div>
          <div id="verifier-summary" style="font-size:0.86rem;font-weight:700;margin:0.4rem 0;"></div>
          <div id="verifier-list"></div>
        </div>

        <div class="box">
          <h2>Tests unitaires hors ligne (`unittest`)</h2>
          <div class="btn-row">
            <button class="btn btn-green" id="btn-run-tests" type="button">Exécuter les tests unitaires</button>
          </div>
          <div id="tests-summary" style="font-size:0.86rem;font-weight:700;margin:0.4rem 0;"></div>
          <pre class="console" id="tests-console">Cliquez sur « Exécuter les tests unitaires » pour lancer la suite hors ligne.</pre>
        </div>
      </div>

      <div class="grid-2">
        <div class="box">
          <h2>Répartition par source &amp; Top technologies</h2>
          <div id="chart-sources"></div>
          <h2 style="margin-top:1rem;">Top 10 technologies demandées</h2>
          <div id="chart-techs"></div>
        </div>

        <div class="box">
          <h2>Historique des collectes (`data/historique-collectes.csv`)</h2>
          <div style="overflow-x:auto;">
            <table>
              <thead>
                <tr>
                  <th>Date</th><th>Total</th><th>Nouv.</th><th>Disp.</th>
                  <th>GE</th><th>JB</th><th>TC</th><th>JI</th><th>REM</th>
                </tr>
              </thead>
              <tbody id="history-tbody"></tbody>
            </table>
          </div>
        </div>
      </div>
    </section>

    <!-- TAB 2: OFFERS & FILTERS -->
    <section id="tab-offers" class="tab-panel">
      <div class="layout-sidebar">
        <aside class="box" style="height:fit-content;">
          <h2>Filtres (`--filtrer`)</h2>
          <div class="field">
            <label for="f-q">Mot-clé</label>
            <input type="text" id="f-q" placeholder="Python, React, Québec, Desjardins...">
          </div>
          <div class="field">
            <label for="f-source">Source</label>
            <select id="f-source">
              <option value="">Toutes</option>
              <option value="guichet-emplois">Guichet-Emplois</option>
              <option value="jobboom">Jobboom</option>
              <option value="talent-canada">Talent.com</option>
              <option value="jobillico">Jobillico</option>
              <option value="remotive">Remotive</option>
            </select>
          </div>
          <div class="field">
            <label for="f-cnp">Code CNP 2021</label>
            <select id="f-cnp"><option value="">Tous les 14 codes CNP</option></select>
          </div>
          <div class="field">
            <label for="f-domaine">Sous-domaine TI</label>
            <select id="f-domaine">
              <option value="">Tous</option>
              <option value="tech_backend">tech_backend</option>
              <option value="tech_frontend">tech_frontend</option>
              <option value="tech_support">tech_support</option>
              <option value="devops_cloud">devops_cloud</option>
              <option value="data_ia">data_ia</option>
              <option value="cybersecurite">cybersecurite</option>
            </select>
          </div>
          <div class="field">
            <label for="f-region">Région administrative QC</label>
            <input type="text" id="f-region" placeholder="Ex. Capitale-Nationale, Montréal">
          </div>
          <div class="field">
            <label for="f-techno">Technologie</label>
            <input type="text" id="f-techno" placeholder="Ex. Python, Docker, SQL">
          </div>
          <div class="field">
            <label for="f-seniorite">Séniorité</label>
            <select id="f-seniorite">
              <option value="">Toutes</option>
              <option value="Étudiant / Stage">Étudiant / Stage</option>
              <option value="Junior / DEC">Junior / DEC</option>
              <option value="Intermédiaire">Intermédiaire</option>
              <option value="Senior">Senior</option>
            </select>
          </div>
          <div class="field">
            <label for="f-sort">Tri</label>
            <select id="f-sort">
              <option value="dec">Pertinence DEC</option>
              <option value="date">Date de publication</option>
              <option value="salary">Salaire chiffré</option>
            </select>
          </div>
          <label style="display:flex;gap:0.45rem;align-items:center;font-size:0.85rem;margin:0.4rem 0;">
            <input type="checkbox" id="f-stages"> Stages TI uniquement
          </label>
          <label style="display:flex;gap:0.45rem;align-items:center;font-size:0.85rem;margin:0.4rem 0;">
            <input type="checkbox" id="f-nouvelles"> Offres nouvelles uniquement
          </label>
          <label style="display:flex;gap:0.45rem;align-items:center;font-size:0.85rem;margin:0.4rem 0;">
            <input type="checkbox" id="f-doublons"> Offres fusionnées (`doublons`) uniquement
          </label>
          <div class="btn-row">
            <button class="btn" id="btn-apply-filters" type="button">Filtrer</button>
            <button class="btn btn-sec" id="btn-reset-filters" type="button">Réinitialiser</button>
          </div>
        </aside>

        <div>
          <div class="box" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:0.5rem;">
            <strong id="offers-count-label">Chargement...</strong>
            <span style="font-size:0.82rem;color:var(--muted);">Affichage des 80 premiers résultats correspondant aux filtres</span>
          </div>
          <div id="offers-list"></div>
        </div>
      </div>
    </section>

    <!-- TAB 3: CHANGES -->
    <section id="tab-changes" class="tab-panel">
      <div class="grid-2">
        <div class="box">
          <h2>Offres nouvelles depuis la collecte précédente</h2>
          <div id="changes-new-list"></div>
        </div>
        <div class="box">
          <h2>Offres disparues depuis la collecte précédente</h2>
          <div id="changes-gone-list"></div>
        </div>
      </div>
    </section>

    <!-- TAB 4: JOBTAILOR CV & LETTER -->
    <section id="tab-jobtailor" class="tab-panel">
      <div class="grid-2">
        <div class="box">
          <h2>1. Matching CV / ATS (`--cv` côté Python)</h2>
          <div class="btn-row">
            <button class="btn btn-sec" id="btn-load-sample-cv" type="button">Charger cv_etudiant_dec_exemple.txt</button>
          </div>
          <div class="field">
            <label for="jt-cv-file">Importer un CV (.txt, .md, .json, .docx)</label>
            <input type="file" id="jt-cv-file" accept=".txt,.md,.json,.docx">
          </div>
          <div class="field">
            <label for="jt-cv-text">Contenu du CV</label>
            <textarea id="jt-cv-text" placeholder="Collez votre CV ici ou chargez l'exemple..."></textarea>
          </div>
          <div class="field">
            <label for="jt-top-n">Nombre d'offres (Top N)</label>
            <input type="number" id="jt-top-n" value="5" min="1" max="25">
          </div>
          <button class="btn" id="btn-run-cv" type="button">Calculer le Score ATS</button>
          <div id="jt-cv-profile" style="margin-top:0.75rem;font-size:0.86rem;"></div>
        </div>

        <div class="box">
          <h2>2. Audit Lettre de Motivation (`--lettre` Vous/Moi/Nous)</h2>
          <div class="btn-row">
            <button class="btn btn-sec" id="btn-load-sample-letter" type="button">Charger lettre_motivation_exemple.txt</button>
          </div>
          <div class="field">
            <label for="jt-offer-id">ID de l'offre ciblée (ex. ge-50787405)</label>
            <input type="text" id="jt-offer-id" placeholder="Laisser vide = 1re offre du Top CV">
          </div>
          <div class="field">
            <label for="jt-letter-text">Texte de la lettre de motivation</label>
            <textarea id="jt-letter-text" placeholder="Collez votre lettre de motivation ici..."></textarea>
          </div>
          <button class="btn" id="btn-run-letter" type="button">Auditer la lettre</button>
          <div id="jt-letter-result" style="margin-top:0.75rem;font-size:0.86rem;"></div>
        </div>
      </div>
      <div id="jt-cv-matches"></div>
    </section>

    <!-- TAB 5: PIPELINE ACTIONS -->
    <section id="tab-actions" class="tab-panel">
      <div class="grid-2">
        <div class="box">
          <h2>Actions hors ligne &amp; Maintenance</h2>
          <div class="btn-row">
            <button class="btn" id="btn-act-consolidate" type="button">Consolider data/ + Format Commun + HTML</button>
            <button class="btn btn-sec" id="btn-act-clean-cache" type="button">Nettoyer le cache (`--nettoyer-cache`)</button>
          </div>
          <hr style="border:0;border-top:1px solid var(--border);margin:0.85rem 0;">
          <label style="display:flex;gap:0.5rem;align-items:center;font-size:0.86rem;margin-bottom:0.6rem;">
            <input type="checkbox" id="chk-keep-history" checked> Conserver `data/historique-collectes.csv` (`--garder-historique`)
          </label>
          <button class="btn btn-danger" id="btn-act-purge" type="button">Purger les données et le cache (`--purger`)</button>
        </div>

        <div class="box">
          <h2>Collecte live autonome (`--collecte-complete`)</h2>
          <p style="font-size:0.85rem;color:var(--muted);margin-top:0;">
            Lance la collecte complète sur les 5 sites (Guichet-Emplois, Jobboom, Talent.com, Jobillico, Remotive) avec mise à jour des nouveautés, historique, Format Commun et portail HTML.
          </p>
          <label style="display:flex;gap:0.5rem;align-items:center;font-size:0.86rem;margin-bottom:0.6rem;">
            <input type="checkbox" id="chk-no-cache"> Ignorer le cache 24 h (`--sans-cache`)
          </label>
          <button class="btn btn-green" id="btn-act-collect" type="button">Démarrer la collecte live</button>
          <span id="collect-status-badge" style="margin-left:0.6rem;font-size:0.84rem;color:var(--accent);"></span>
        </div>
      </div>
      <div class="box">
        <h2>Journal d'exécution</h2>
        <pre class="console" id="actions-console">Prêt.</pre>
      </div>
    </section>
  </main>

  <script id="cnp-json" type="application/json">{cnp_json}</script>
  <script>
    const CNP_DICT = JSON.parse(document.getElementById('cnp-json').textContent);
    const cnpSel = document.getElementById('f-cnp');
    Object.entries(CNP_DICT).forEach(([code, title]) => {{
      const opt = document.createElement('option');
      opt.value = code;
      opt.textContent = code + ' — ' + title;
      cnpSel.appendChild(opt);
    }});

    document.querySelectorAll('.tab-btn').forEach(btn => {{
      btn.onclick = () => {{
        document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
        document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
        btn.classList.add('active');
        document.getElementById(btn.dataset.tab).classList.add('active');
      }};
    }});

    async function apiJson(url, opts) {{
      const res = await fetch(url, opts);
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
      return data;
    }}

    function renderBarChart(containerId, obj) {{
      const el = document.getElementById(containerId);
      el.textContent = '';
      const entries = Object.entries(obj || {{}}).slice(0, 10);
      if (entries.length === 0) {{
        el.textContent = 'Aucune donnée disponible.';
        return;
      }}
      const maxVal = Math.max(...entries.map(e => Number(e[1]) || 0), 1);
      entries.forEach(([label, val]) => {{
        const row = document.createElement('div');
        row.className = 'bar-row';
        const l = document.createElement('div');
        l.className = 'bar-label';
        l.textContent = label;
        const track = document.createElement('div');
        track.className = 'bar-track';
        const fill = document.createElement('div');
        fill.className = 'bar-fill';
        fill.style.width = Math.round(((Number(val) || 0) / maxVal) * 100) + '%';
        track.appendChild(fill);
        const n = document.createElement('div');
        n.style.minWidth = '34px';
        n.style.textAlign = 'right';
        n.textContent = String(val);
        row.appendChild(l);
        row.appendChild(track);
        row.appendChild(n);
        el.appendChild(row);
      }});
    }}

    function renderOfferCard(o, extraMatch) {{
      const card = document.createElement('article');
      card.className = 'offer-card';
      const top = document.createElement('div');
      top.className = 'offer-top';
      const left = document.createElement('div');
      const h3 = document.createElement('h3');
      h3.className = 'offer-title';
      h3.textContent = '[' + o.id + '] ' + (o.titre_employeur || o.titre || 'Poste TI');
      const meta = document.createElement('div');
      meta.className = 'offer-meta';
      meta.textContent = (o.entreprise || 'Non spécifié') + ' — ' + (o.ville || o.lieu || 'Québec') + (o.region_administrative ? ' (' + o.region_administrative + ')' : '');
      left.appendChild(h3);
      left.appendChild(meta);

      const actionsDiv = document.createElement('div');
      actionsDiv.className = 'btn-row';
      const link = document.createElement('a');
      link.className = 'btn';
      link.href = o.url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.textContent = 'Ouvrir (' + o.source + ')';
      actionsDiv.appendChild(link);
      if (extraMatch) {{
        const pickBtn = document.createElement('button');
        pickBtn.className = 'btn btn-sec';
        pickBtn.type = 'button';
        pickBtn.textContent = 'Auditer lettre';
        pickBtn.onclick = () => {{
          document.getElementById('jt-offer-id').value = o.id;
          document.getElementById('btn-run-letter').click();
        }};
        actionsDiv.appendChild(pickBtn);
      }}
      top.appendChild(left);
      top.appendChild(actionsDiv);
      card.appendChild(top);

      const badges = document.createElement('div');
      badges.className = 'badges';
      const addB = (txt, cls) => {{
        if (!txt) return;
        const sp = document.createElement('span');
        sp.className = 'badge ' + (cls || '');
        sp.textContent = txt;
        badges.appendChild(sp);
      }};
      if (extraMatch) addB('Score ATS : ' + extraMatch.score_ats + '/100', 'badge-score');
      if (o.nouvelle) addB('NOUVELLE', 'badge-new');
      if (o.est_stage) addB('STAGE TI', 'badge-stage');
      if (o.code_cnp) addB('CNP ' + o.code_cnp, '');
      if (o.domaine_ti) addB(o.domaine_ti, '');
      if (o.niveau_seniorite) addB(o.niveau_seniorite, '');
      addB('DEC : ' + (o.score_pertinence_dec ?? 0) + '/100', 'badge-score');
      if (o.salaire) addB(o.salaire, '');
      if (o.modalite) addB(o.modalite, '');
      if (o.date_publication) addB(o.date_publication, '');
      const also = [];
      if (o.source_partenaire) also.push(o.source_partenaire);
      if (Array.isArray(o.doublons) && o.doublons.length) also.push(...o.doublons);
      if (also.length) addB('Aussi publié sur : ' + also.join(', '), 'badge-dup');
      card.appendChild(badges);

      const skRow = document.createElement('div');
      skRow.className = 'skills';
      const sharedSet = extraMatch ? new Set(extraMatch.competences_communes || []) : null;
      (o.competences_cles || []).forEach(sk => {{
        const sp = document.createElement('span');
        sp.className = 'sk' + (sharedSet ? (sharedSet.has(sk) ? ' sk-ok' : ' sk-miss') : '');
        sp.textContent = sk;
        skRow.appendChild(sp);
      }});
      card.appendChild(skRow);

      if (extraMatch && extraMatch.suggestions_adaptation_cv && extraMatch.suggestions_adaptation_cv.length) {{
        const sug = document.createElement('p');
        sug.style.fontSize = '0.84rem';
        sug.style.color = '#86efac';
        sug.textContent = 'Conseil CV : ' + extraMatch.suggestions_adaptation_cv[0];
        card.appendChild(sug);
      }}

      const det = document.createElement('details');
      const sum = document.createElement('summary');
      sum.textContent = 'Description complète et missions clés';
      det.appendChild(sum);
      const p = document.createElement('p');
      p.style.whiteSpace = 'pre-line';
      p.style.fontSize = '0.84rem';
      p.textContent = o.description || '(Aucune description)';
      det.appendChild(p);
      card.appendChild(det);
      return card;
    }}

    async function loadOverview() {{
      const data = await apiJson('/api/overview');
      const rep = data.report || {{}};
      document.getElementById('kpi-total').textContent = String(rep.total_offres_unifiees_ti ?? data.offers_count ?? 0);
      const srcMap = rep.repartition_sources_unifiees || {{}};
      document.getElementById('kpi-sources').textContent = Object.keys(srcMap).length + ' / 5';
      const ch = rep.changements_depuis_precedente || {{}};
      document.getElementById('kpi-changes').textContent = (ch.nb_nouvelles ?? 0) + ' / ' + (ch.nb_disparues ?? 0);
      const dd = rep.deduplication || {{}};
      document.getElementById('kpi-dups').textContent = String((dd.doublons_intra_fusionnes || 0) + (dd.doublons_inter_fusionnes || 0));
      document.getElementById('kpi-cache').textContent = (data.cache.mo ?? 0) + ' Mo (' + (data.cache.files ?? 0) + ')';

      renderBarChart('chart-sources', srcMap);
      renderBarChart('chart-techs', rep.top_technologies_ti || {{}});

      const tbody = document.getElementById('history-tbody');
      tbody.textContent = '';
      (data.history || []).slice().reverse().forEach(r => {{
        const tr = document.createElement('tr');
        ['date', 'total', 'nouvelles', 'disparues', 'guichet-emplois', 'jobboom', 'talent-canada', 'jobillico', 'remotive'].forEach(k => {{
          const td = document.createElement('td');
          td.textContent = r[k] ?? '';
          tr.appendChild(td);
        }});
        tbody.appendChild(tr);
      }});
    }}

    async function loadVerifier() {{
      const res = await apiJson('/api/verifier');
      const sum = document.getElementById('verifier-summary');
      const list = document.getElementById('verifier-list');
      list.textContent = '';
      if (res.empty) {{
        sum.textContent = "En attente d'une collecte (data/ vide)";
        sum.style.color = '#93c5fd';
        const row = document.createElement('div');
        row.className = 'check-item muted';
        row.textContent = "Lancez une collecte complète dans l'onglet « 5. Pipeline & Maintenance » pour activer les 19 contrôles.";
        list.appendChild(row);
        return;
      }}
      const okCount = res.checks.filter(c => c[0]).length;
      sum.textContent = (res.all_ok ? 'TOUT EST OK : ' : 'DES VÉRIFICATIONS ONT ÉCHOUÉ : ') + okCount + ' / ' + res.checks.length;
      sum.style.color = res.all_ok ? '#4ade80' : '#f87171';
      res.checks.forEach(([ok, label]) => {{
        const row = document.createElement('div');
        row.className = 'check-item';
        const pill = document.createElement('span');
        pill.className = ok ? 'pill-pass' : 'pill-fail';
        pill.textContent = ok ? 'PASS' : 'FAIL';
        const txt = document.createElement('span');
        txt.textContent = label;
        row.appendChild(pill);
        row.appendChild(txt);
        list.appendChild(row);
      }});
    }}

    async function loadOffers() {{
      const params = new URLSearchParams();
      const mapIds = [
        ['q', 'f-q'], ['source', 'f-source'], ['cnp', 'f-cnp'], ['domaine', 'f-domaine'],
        ['region', 'f-region'], ['techno', 'f-techno'], ['seniorite', 'f-seniorite'], ['sort', 'f-sort'],
      ];
      mapIds.forEach(([k, id]) => {{
        const v = document.getElementById(id).value.trim();
        if (v) params.set(k, v);
      }});
      if (document.getElementById('f-stages').checked) params.set('stages', '1');
      if (document.getElementById('f-nouvelles').checked) params.set('nouvelles', '1');
      if (document.getElementById('f-doublons').checked) params.set('doublons', '1');

      const res = await apiJson('/api/offers?' + params.toString());
      document.getElementById('offers-count-label').textContent = res.total_matching + ' offre(s) trouvée(s) sur ' + res.total_dataset;
      const el = document.getElementById('offers-list');
      el.textContent = '';
      res.offers.forEach(o => el.appendChild(renderOfferCard(o, null)));
    }}

    async function loadChanges() {{
      const res = await apiJson('/api/changes');
      const newEl = document.getElementById('changes-new-list');
      newEl.textContent = '';
      if (!res.nouvelles.length) {{
        newEl.textContent = 'Aucune nouvelle offre depuis la collecte précédente.';
      }} else {{
        res.nouvelles.forEach(o => newEl.appendChild(renderOfferCard(o, null)));
      }}
      const goneEl = document.getElementById('changes-gone-list');
      goneEl.textContent = '';
      if (!res.disparues.length) {{
        goneEl.textContent = 'Aucune offre disparue depuis la collecte précédente.';
      }} else {{
        res.disparues.forEach(d => {{
          const div = document.createElement('div');
          div.className = 'offer-card';
          const h = document.createElement('strong');
          h.textContent = d.titre || 'Sans titre';
          const m = document.createElement('div');
          m.style.color = '#94a3b8';
          m.style.fontSize = '0.84rem';
          m.textContent = (d.entreprise || 'Non spécifié') + ' (' + (d.source || '') + ')';
          const a = document.createElement('a');
          a.href = d.url || '#';
          a.target = '_blank';
          a.rel = 'noopener noreferrer';
          a.textContent = d.url || '';
          a.style.color = '#38bdf8';
          a.style.fontSize = '0.8rem';
          div.appendChild(h);
          div.appendChild(m);
          div.appendChild(a);
          goneEl.appendChild(div);
        }});
      }}
    }}

    document.getElementById('btn-run-verifier').onclick = loadVerifier;
    document.getElementById('btn-view-common').onclick = async () => {{
      const res = await apiJson('/api/format-commun');
      alert((res.ok ? 'PASS : ' : 'FAIL : ') + res.message);
    }};

    document.getElementById('btn-run-tests').onclick = async () => {{
      const btn = document.getElementById('btn-run-tests');
      btn.disabled = true;
      document.getElementById('tests-summary').textContent = 'Exécution des tests en cours...';
      try {{
        const res = await apiJson('/api/run-tests', {{ method: 'POST', body: '{{}}' }});
        const sum = document.getElementById('tests-summary');
        sum.textContent = (res.ok ? 'SUCCÈS : ' : 'ÉCHEC : ') + res.ran + ' tests exécutés (' + res.failures + ' échec, ' + res.errors + ' erreur)';
        sum.style.color = res.ok ? '#4ade80' : '#f87171';
        document.getElementById('tests-console').textContent = res.output;
      }} finally {{
        btn.disabled = false;
      }}
    }};

    document.getElementById('btn-apply-filters').onclick = loadOffers;
    document.getElementById('btn-reset-filters').onclick = () => {{
      ['f-q', 'f-source', 'f-cnp', 'f-domaine', 'f-region', 'f-techno', 'f-seniorite'].forEach(id => document.getElementById(id).value = '');
      document.getElementById('f-sort').value = 'dec';
      ['f-stages', 'f-nouvelles', 'f-doublons'].forEach(id => document.getElementById(id).checked = false);
      loadOffers();
    }};

    document.getElementById('btn-load-sample-cv').onclick = async () => {{
      const ex = await apiJson('/api/examples');
      document.getElementById('jt-cv-text').value = ex.cv || '';
    }};
    document.getElementById('btn-load-sample-letter').onclick = async () => {{
      const ex = await apiJson('/api/examples');
      document.getElementById('jt-letter-text').value = ex.letter || '';
    }};

    document.getElementById('jt-cv-file').addEventListener('change', async (ev) => {{
      const file = ev.target.files && ev.target.files[0];
      if (!file) return;
      if (file.name.toLowerCase().endsWith('.docx')) {{
        const buf = await file.arrayBuffer();
        const bytes = new Uint8Array(buf);
        let bin = '';
        for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
        const b64 = btoa(bin);
        const res = await apiJson('/api/cv-match', {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ docx_base64: b64, top_n: Number(document.getElementById('jt-top-n').value) || 5 }}),
        }});
        document.getElementById('jt-cv-text').value = res.extracted_cv_text || '';
        renderCvMatches(res);
      }} else {{
        document.getElementById('jt-cv-text').value = await file.text();
      }}
    }});

    function renderCvMatches(res) {{
      const profEl = document.getElementById('jt-cv-profile');
      profEl.textContent = '';
      const p = res.profile;
      const line = document.createElement('div');
      line.textContent = 'Profil : ' + p.domaine_principal + ' | ' + p.niveau_seniorite + ' | ' + p.niveau_etudes + ' | Compétences (' + p.competences.length + ') : ' + p.competences.join(', ');
      profEl.appendChild(line);

      const list = document.getElementById('jt-cv-matches');
      list.textContent = '';
      res.matches.forEach(m => list.appendChild(renderOfferCard(m.offer, m)));
    }}

    document.getElementById('btn-run-cv').onclick = async () => {{
      const cvText = document.getElementById('jt-cv-text').value;
      const topN = Number(document.getElementById('jt-top-n').value) || 5;
      const res = await apiJson('/api/cv-match', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ cv_text: cvText, top_n: topN }}),
      }});
      renderCvMatches(res);
    }};

    document.getElementById('btn-run-letter').onclick = async () => {{
      const letterText = document.getElementById('jt-letter-text').value;
      const offerId = document.getElementById('jt-offer-id').value.trim();
      const cvText = document.getElementById('jt-cv-text').value;
      const res = await apiJson('/api/letter-audit', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ letter_text: letterText, offer_id: offerId, cv_text: cvText }}),
      }});
      const box = document.getElementById('jt-letter-result');
      box.textContent = '';
      const pre = document.createElement('pre');
      pre.className = 'console';
      pre.textContent = res.formatted_report;
      box.appendChild(pre);
    }};

    function logAction(txt) {{
      document.getElementById('actions-console').textContent = txt;
    }}

    document.getElementById('btn-act-consolidate').onclick = async () => {{
      logAction('Consolidation hors ligne en cours...');
      const res = await apiJson('/api/consolidate', {{ method: 'POST', body: '{{}}' }});
      logAction(res.message);
      await refreshAll();
    }};

    document.getElementById('btn-act-clean-cache').onclick = async () => {{
      const res = await apiJson('/api/clean-cache', {{ method: 'POST', body: '{{}}' }});
      logAction(res.message);
      await refreshAll();
    }};

    document.getElementById('btn-act-purge').onclick = async () => {{
      if (!confirm('Confirmer la purge des fichiers générés et du cache ?')) return;
      const keep = document.getElementById('chk-keep-history').checked;
      const res = await apiJson('/api/purge', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ keep_history: keep }}),
      }});
      logAction(res.message);
      await refreshAll();
    }};

    let pollTimer = null;
    async function pollCollectStatus() {{
      const st = await apiJson('/api/collecte-status');
      document.getElementById('collect-status-badge').textContent = st.running ? 'Collecte en cours...' : (st.last_status || '');
      if (st.logs) logAction(st.logs);
      if (!st.running && pollTimer) {{
        clearInterval(pollTimer);
        pollTimer = null;
        document.getElementById('btn-act-collect').disabled = false;
        await refreshAll();
      }}
    }}

    document.getElementById('btn-act-collect').onclick = async () => {{
      const noCache = document.getElementById('chk-no-cache').checked;
      document.getElementById('btn-act-collect').disabled = true;
      const res = await apiJson('/api/collecte-start', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ sans_cache: noCache }}),
      }});
      logAction(res.message);
      if (!pollTimer) pollTimer = setInterval(pollCollectStatus, 2500);
    }};

    async function refreshAll() {{
      await Promise.all([loadOverview(), loadVerifier(), loadOffers(), loadChanges()]);
    }}

    document.getElementById('btn-refresh-all').onclick = refreshAll;
    refreshAll().catch(err => logAction('Erreur : ' + err.message));
  </script>
</body>
</html>
"""


def create_web_handler(
    data_dir: Path = DATA_DIR,
    cache_dir: Path = CACHE_DIR,
    project_dir: Path = PROJECT_DIR,
) -> type[BaseHTTPRequestHandler]:
    """Fabrique un gestionnaire HTTP lié aux dossiers `data_dir`, `cache_dir` et `project_dir`."""
    collect_lock = threading.Lock()
    collect_state: dict[str, object] = {"running": False, "last_status": "", "logs": ""}

    class WebHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_json(self, payload: object, status: int = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, html_text: str) -> None:
            body = html_text.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                return {}

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            route = parsed.path
            qs = parse_qs(parsed.query)

            if route in ("/", "/index.html"):
                self._send_html(build_web_dashboard_html())
                return

            if route == "/api/overview":
                rep_path = data_dir / "rapport_collecte.json"
                report = {}
                if rep_path.is_file():
                    try:
                        report = json.loads(rep_path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        report = {}
                offers = _safe_load_offers(data_dir)
                self._send_json(
                    {
                        "report": report,
                        "offers_count": len(offers),
                        "history": _read_history_rows(data_dir),
                        "cache": _cache_summary(cache_dir),
                    }
                )
                return

            if route == "/api/verifier":
                is_empty = not (data_dir / "offres_unifiees.json").is_file()
                checks, all_ok = verify_generated_dataset(data_dir)
                self._send_json({"checks": checks, "all_ok": all_ok, "empty": is_empty})
                return

            if route == "/api/format-commun":
                common_path = data_dir / "offres_format_commun.json"
                if not common_path.is_file():
                    self._send_json({"ok": False, "message": "data/offres_format_commun.json absent.", "count": 0})
                    return
                records = json.loads(common_path.read_text(encoding="utf-8"))
                ok, msg = validate_common_format_records(records)
                self._send_json({"ok": ok, "message": msg, "count": len(records)})
                return

            if route == "/api/offers":
                offers = _safe_load_offers(data_dir)
                q = (qs.get("q", [""])[0] or "").strip().lower()
                nouvelles_only = qs.get("nouvelles", [""])[0] == "1"
                doublons_only = qs.get("doublons", [""])[0] == "1"
                filtered = filter_offers(
                    offers,
                    region=qs.get("region", [None])[0],
                    domaine=qs.get("domaine", [None])[0],
                    code_cnp=qs.get("cnp", [None])[0],
                    techno=qs.get("techno", [None])[0],
                    seniorite=qs.get("seniorite", [None])[0],
                    source=qs.get("source", [None])[0],
                    stages_only=qs.get("stages", [""])[0] == "1",
                    recent_only=True,
                )
                if nouvelles_only:
                    filtered = [o for o in filtered if o.nouvelle]
                if doublons_only:
                    filtered = [o for o in filtered if o.doublons or o.source_partenaire]
                if q:
                    filtered = [
                        o
                        for o in filtered
                        if q
                        in " ".join(
                            [
                                o.id,
                                o.titre or "",
                                o.titre_employeur or "",
                                o.entreprise or "",
                                o.ville or "",
                                o.region_administrative or "",
                                " ".join(o.competences_cles or []),
                                o.description or "",
                            ]
                        ).lower()
                    ]
                sort_mode = qs.get("sort", ["dec"])[0]
                if sort_mode == "date":
                    filtered.sort(key=lambda o: o.date_publication or "", reverse=True)
                elif sort_mode == "salary":
                    filtered.sort(key=lambda o: o.salaire_min or 0.0, reverse=True)
                limit = max(1, min(200, int(qs.get("limit", ["80"])[0] or "80")))
                self._send_json(
                    {
                        "total_dataset": len(offers),
                        "total_matching": len(filtered),
                        "offers": [asdict(o) for o in filtered[:limit]],
                    }
                )
                return

            if route == "/api/changes":
                offers = _safe_load_offers(data_dir)
                nouvelles = [asdict(o) for o in offers if o.nouvelle]
                disparues: list[dict] = []
                rep_path = data_dir / "rapport_collecte.json"
                if rep_path.is_file():
                    try:
                        rep = json.loads(rep_path.read_text(encoding="utf-8"))
                        disparues = list((rep.get("changements_depuis_precedente") or {}).get("disparues") or [])
                    except (OSError, ValueError):
                        pass
                self._send_json({"nouvelles": nouvelles, "disparues": disparues})
                return

            if route == "/api/examples":
                cv_file = project_dir / "cv_etudiant_dec_exemple.txt"
                letter_file = project_dir / "lettre_motivation_exemple.txt"
                self._send_json(
                    {
                        "cv": cv_file.read_text(encoding="utf-8") if cv_file.is_file() else "",
                        "letter": letter_file.read_text(encoding="utf-8") if letter_file.is_file() else "",
                    }
                )
                return

            if route == "/api/export-csv":
                csv_path = data_dir / "offres_unifiees.csv"
                if not csv_path.is_file():
                    self._send_json({"error": "data/offres_unifiees.csv absent"}, HTTPStatus.NOT_FOUND)
                    return
                raw = csv_path.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="offres_unifiees.csv"')
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if route == "/api/collecte-status":
                with collect_lock:
                    snap = dict(collect_state)
                self._send_json(snap)
                return

            self._send_json({"error": "Route introuvable"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            route = urlparse(self.path).path
            body = self._read_json_body()

            if route == "/api/run-tests":
                buf = io.StringIO()
                loader = unittest.TestLoader()
                suite = loader.discover(start_dir=str(project_dir), pattern="test_*.py")
                runner = unittest.TextTestRunner(stream=buf, verbosity=2)
                with contextlib.redirect_stdout(io.StringIO()):
                    result = runner.run(suite)
                self._send_json(
                    {
                        "ok": result.wasSuccessful(),
                        "ran": result.testsRun,
                        "failures": len(result.failures),
                        "errors": len(result.errors),
                        "output": buf.getvalue(),
                    }
                )
                return

            if route == "/api/cv-match":
                offers = _safe_load_offers(data_dir)
                if not offers:
                    self._send_json({"error": "Aucune offre chargée dans data/offres_unifiees.json."}, HTTPStatus.BAD_REQUEST)
                    return
                cv_text = str(body.get("cv_text") or "")
                if not cv_text and body.get("docx_base64"):
                    try:
                        cv_text = _read_docx_bytes(base64.b64decode(str(body["docx_base64"])))
                    except Exception as exc:
                        self._send_json({"error": f"Lecture .docx impossible : {exc}"}, HTTPStatus.BAD_REQUEST)
                        return
                if not cv_text.strip():
                    self._send_json({"error": "Fournissez le texte du CV ou un fichier .docx."}, HTTPStatus.BAD_REQUEST)
                    return
                top_n = max(1, min(25, int(body.get("top_n") or 5)))
                profile, matches = match_cv_against_offers(cv_text, offers, top_n=top_n)
                self._send_json(
                    {
                        "extracted_cv_text": cv_text,
                        "profile": asdict(profile),
                        "matches": [
                            {
                                "offer": asdict(m.offer),
                                "score_ats": m.score_ats,
                                "competences_communes": m.competences_communes,
                                "competences_manquantes": m.competences_manquantes,
                                "raisons_score": m.raisons_score,
                                "suggestions_adaptation_cv": m.suggestions_adaptation_cv,
                            }
                            for m in matches
                        ],
                    }
                )
                return

            if route == "/api/letter-audit":
                from assistant_et_interface import format_cover_letter_audit_report

                offers = _safe_load_offers(data_dir)
                if not offers:
                    self._send_json({"error": "Aucune offre chargée dans data/offres_unifiees.json."}, HTTPStatus.BAD_REQUEST)
                    return
                letter_text = str(body.get("letter_text") or "")
                if not letter_text.strip():
                    self._send_json({"error": "Le texte de la lettre est vide."}, HTTPStatus.BAD_REQUEST)
                    return
                target_id = str(body.get("offer_id") or "").strip().lower()
                cv_text = str(body.get("cv_text") or "") or None
                target_offer = None
                if target_id:
                    target_offer = next((o for o in offers if o.id.lower() == target_id or o.source_id.lower() == target_id), None)
                if target_offer is None and cv_text:
                    _, top_matches = match_cv_against_offers(cv_text, offers, top_n=1)
                    if top_matches:
                        target_offer = top_matches[0].offer
                if target_offer is None:
                    target_offer = offers[0]
                audit = audit_cover_letter(letter_text, target_offer, cv_text=cv_text)
                self._send_json(
                    {
                        "audit": asdict(audit),
                        "formatted_report": format_cover_letter_audit_report(audit),
                    }
                )
                return

            if route == "/api/consolidate":
                rep = consolidate_data_directory(data_dir)
                offers = _safe_load_offers(data_dir)
                export_common_format_json(offers, data_dir / "offres_format_commun.json")
                generate_interactive_html_portal(offers, data_dir / "portail_ti_jobtailor.html")
                self._send_json(
                    {
                        "ok": True,
                        "message": (
                            f"Consolidation terminée : {rep['total_offres_unifiees_ti']} offres TI 2026 uniques "
                            f"(intra: {rep['deduplication']['doublons_intra_fusionnes']}, "
                            f"inter: {rep['deduplication']['doublons_inter_fusionnes']}). "
                            f"offres_format_commun.json et portail_ti_jobtailor.html régénérés."
                        ),
                    }
                )
                return

            if route == "/api/clean-cache":
                st = clean_cache(cache_dir=cache_dir, data_dir=data_dir)
                self._send_json(
                    {
                        "ok": True,
                        "stats": st,
                        "message": (
                            f"Nettoyage du cache terminé : {st['pages_supprimees']} page(s) supprimée(s) "
                            f"({st['disparues']} disparue(s), {st['expirees']} expirée(s)), "
                            f"{st['mo_liberes']:.2f} Mo libérés."
                        ),
                    }
                )
                return

            if route == "/api/purge":
                keep_history = bool(body.get("keep_history", False))
                removed = purge_generated_outputs(data_dir, cache_dir, purge_cache=True, keep_history=keep_history)
                self._send_json(
                    {
                        "ok": True,
                        "removed": removed,
                        "message": f"Purge effectuée ({len(removed)} élément(s) supprimé(s), historique {'conservé' if keep_history else 'supprimé'}).",
                    }
                )
                return

            if route == "/api/collecte-start":
                with collect_lock:
                    if collect_state["running"]:
                        self._send_json({"ok": True, "message": "Une collecte est déjà en cours..."})
                        return
                    collect_state["running"] = True
                    collect_state["last_status"] = "En cours"
                    collect_state["logs"] = "Démarrage de la collecte complète sur les 5 sources...\n"

                use_cache = not bool(body.get("sans_cache", False))

                def _worker() -> None:
                    log_buf = io.StringIO()
                    try:
                        with contextlib.redirect_stdout(log_buf):
                            rep = run_autonomous_full_collection(
                                data_dir=data_dir,
                                cache_dir=cache_dir,
                                delay=0.25,
                                use_cache=use_cache,
                            )
                            offers = _safe_load_offers(data_dir)
                            export_common_format_json(offers, data_dir / "offres_format_commun.json")
                            generate_interactive_html_portal(offers, data_dir / "portail_ti_jobtailor.html")
                        status_msg = f"Terminé : {rep['total_offres_unifiees_ti']} offres TI uniques."
                    except Exception as exc:
                        status_msg = f"Erreur : {exc}"
                    with collect_lock:
                        collect_state["running"] = False
                        collect_state["last_status"] = status_msg
                        collect_state["logs"] = log_buf.getvalue() + f"\n{status_msg}\n"

                threading.Thread(target=_worker, daemon=True).start()
                self._send_json({"ok": True, "message": "Collecte lancée en arrière-plan (suivi automatique en cours)..."})
                return

            self._send_json({"error": "Route POST introuvable"}, HTTPStatus.NOT_FOUND)

    return WebHandler


def run_web_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    open_browser: bool = True,
    data_dir: Path = DATA_DIR,
    cache_dir: Path = CACHE_DIR,
    project_dir: Path = PROJECT_DIR,
) -> None:
    """Démarre le serveur Web interactif local."""
    handler = create_web_handler(data_dir=data_dir, cache_dir=cache_dir, project_dir=project_dir)
    server = ThreadingHTTPServer((host, port), handler)
    url = f"http://{host}:{server.server_address[1]}"
    print(f"\n=== VUE WEB INTERACTIVE DÉMARRÉE : {url} ===")
    print("Appuyez sur Ctrl+C pour arrêter le serveur.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nArrêt du serveur Web.")
    finally:
        server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Vue Web interactive et banc de test navigateur (Jobs-Insights — Mamadou)")
    parser.add_argument("--host", default="127.0.0.1", help="Adresse d'écoute (défaut: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Port HTTP local (défaut: 8000)")
    parser.add_argument("--no-open", action="store_true", help="Ne pas ouvrir automatiquement le navigateur")
    args = parser.parse_args()
    run_web_server(host=args.host, port=args.port, open_browser=not args.no_open)


if __name__ == "__main__":
    main()

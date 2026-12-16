"""
vue_web.py — Application Web JobTailor (100 % Python stdlib).

Interface locale orientée candidat permettant de parcourir les offres TI (Québec / Canada),
gérer une sélection de favoris, analyser un CV (.pdf, .docx, .txt, .md, .json), obtenir un
plan concret d'adaptation du CV et une lettre personnalisée (Vous / Moi / Nous) sans rien
inventer, et accéder aux outils de diagnostic et collecte dans un onglet dédié.

Usage :
    python vue_web.py
    python poc_guichet_cnp_v2.py --web --port 8000
"""

from __future__ import annotations

import argparse
import base64
import csv
from dataclasses import asdict
import hmac
import html
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import secrets
import threading
import unittest
from urllib.parse import parse_qs, urlparse
import webbrowser

from assistant_et_interface import (
    audit_cover_letter,
    build_candidate_profile_from_text,
    build_tailored_cv_plan,
    export_common_format_json,
    extract_text_from_docx_bytes,
    extract_text_from_pdf_bytes,
    filter_offers,
    format_cover_letter_audit_report,
    generate_interactive_html_portal,
    generate_tailored_cover_letter,
    load_offers_from_json,
    match_cv_against_offers,
    match_cv_against_offers_detailed,
    match_cv_with_offer,
    validate_common_format_records,
)
from cache_http import clean_cache
from enrichissement import CNP_2021_TI_DICT, has_full_description
from modele import CACHE_DIR, DATA_DIR, JobBankOffer
from pipeline import (
    consolidate_data_directory,
    purge_generated_outputs,
    run_autonomous_full_collection,
    verify_generated_dataset,
)

PROJECT_DIR = Path(__file__).resolve().parent
MAX_REQUEST_BODY_BYTES = 12 * 1024 * 1024  # 12 Mo max par requête POST


class _PayloadTooLarge(ValueError):
    """Levée lorsque Content-Length dépasse `MAX_REQUEST_BODY_BYTES`."""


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


def _extract_cv_from_body(body: dict) -> str:
    """Extrait le texte d'un CV envoyé en texte brut, base64 `.docx` ou base64 `.pdf`."""
    cv_text = str(body.get("cv_text") or "")
    if body.get("pdf_base64"):
        raw = base64.b64decode(str(body["pdf_base64"]), validate=True)
        return extract_text_from_pdf_bytes(raw)
    if body.get("docx_base64"):
        raw = base64.b64decode(str(body["docx_base64"]), validate=True)
        return extract_text_from_docx_bytes(raw)
    return cv_text


def build_web_dashboard_html(csrf_token: str = "") -> str:
    """Construit l'interface Web JobTailor (100 % XSS-safe via textContent)."""
    cnp_json = json.dumps(CNP_2021_TI_DICT, ensure_ascii=False).replace("</", "<\\/")
    csrf_escaped = html.escape(csrf_token, quote=True)
    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="csrf-token" content="{csrf_escaped}">
  <title>JobTailor — Explorateur d'offres TI &amp; Assistant de candidature</title>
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
    .wrap {{ max-width: 1440px; margin: 0 auto; }}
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
      background: rgba(15, 23, 42, 0.72);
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
    .banner {{
      display: none;
      padding: 0.65rem 1rem;
      border-radius: 8px;
      margin-bottom: 1rem;
      font-size: 0.88rem;
      font-weight: 600;
    }}
    .banner.show {{ display: block; }}
    .banner.ok {{ background: rgba(34,197,94,0.16); border: 1px solid var(--green); color: #86efac; }}
    .banner.err {{ background: rgba(239,68,68,0.16); border: 1px solid var(--red); color: #fca5a5; }}
    .kpi-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
      gap: 0.9rem;
      margin-bottom: 1.25rem;
    }}
    .kpi {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 0.9rem 1rem;
    }}
    .kpi-label {{ font-size: 0.76rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.03em; }}
    .kpi-val {{ font-size: 1.45rem; font-weight: 800; color: var(--accent); margin-top: 0.2rem; }}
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
      padding: 0.48rem 0.85rem;
      font-weight: 700;
      font-size: 0.84rem;
      cursor: pointer;
      text-decoration: none;
      display: inline-block;
    }}
    .btn:hover {{ background: var(--accent-dark); color: #fff; }}
    .btn:disabled {{ opacity: 0.5; cursor: not-allowed; }}
    .btn-sec {{ background: #334155; color: var(--text); }}
    .btn-danger {{ background: #b91c1c; color: #fff; }}
    .btn-green {{ background: #16a34a; color: #fff; }}
    .btn-fav {{ background: #1e293b; color: #cbd5e1; border: 1px solid var(--border); }}
    .btn-fav.active {{ background: rgba(245,158,11,0.22); color: #fcd34d; border-color: var(--orange); }}
    .btn-row {{ display: flex; flex-wrap: wrap; gap: 0.5rem; margin: 0.45rem 0; align-items: center; }}
    .field {{ margin-bottom: 0.65rem; }}
    .field label {{ display: block; font-size: 0.8rem; color: var(--muted); margin-bottom: 0.2rem; font-weight: 600; }}
    input[type="text"], input[type="number"], select, textarea {{
      width: 100%;
      background: #0b1120;
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.46rem 0.65rem;
      font-size: 0.86rem;
    }}
    textarea {{ min-height: 120px; font-family: inherit; resize: vertical; }}
    .check-item {{
      display: flex;
      align-items: center;
      gap: 0.55rem;
      padding: 0.38rem 0.5rem;
      border-bottom: 1px solid rgba(51,65,85,0.5);
      font-size: 0.85rem;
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
      max-height: 380px;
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
    .offer-title {{ margin: 0; font-size: 1.04rem; color: #fff; }}
    .offer-meta {{ color: var(--accent); font-weight: 600; font-size: 0.87rem; margin-top: 0.15rem; }}
    .badges {{ display: flex; flex-wrap: wrap; gap: 0.35rem; margin: 0.5rem 0; }}
    .badge {{
      font-size: 0.73rem;
      padding: 0.15rem 0.48rem;
      border-radius: 6px;
      background: #0f172a;
      border: 1px solid var(--border);
      color: var(--muted);
    }}
    .badge-new {{ background: rgba(56,189,248,0.2); border-color: var(--accent); color: #7dd3fc; font-weight: 700; }}
    .badge-stage {{ background: rgba(34,197,94,0.18); border-color: var(--green); color: #4ade80; font-weight: 700; }}
    .badge-dup {{ background: rgba(245,158,11,0.15); border-color: var(--orange); color: #fcd34d; }}
    .badge-score {{ background: rgba(168,85,247,0.18); border-color: var(--purple); color: #d8b4fe; font-weight: 700; }}
    .badge-warn {{ background: rgba(100,116,139,0.2); border-color: #64748b; color: #cbd5e1; }}
    .skills {{ display: flex; flex-wrap: wrap; gap: 0.3rem; margin: 0.45rem 0; }}
    .sk {{ font-size: 0.73rem; padding: 0.14rem 0.48rem; border-radius: 999px; background: rgba(56,189,248,0.12); color: #7dd3fc; border: 1px solid rgba(56,189,248,0.3); }}
    .sk-ok {{ background: rgba(34,197,94,0.2); color: #86efac; border-color: var(--green); }}
    .sk-miss {{ background: rgba(245,158,11,0.15); color: #fcd34d; border-color: var(--orange); }}
    .reasons-list {{ margin: 0.35rem 0; padding-left: 1.1rem; font-size: 0.82rem; color: #cbd5e1; }}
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
          <h1>JobTailor — Assistant de recherche d'offres TI &amp; Candidature</h1>
          <div class="sub">Moteur Jobs-Insights (Québec / Canada) : exploration 5 sources, sélection de favoris, adaptation CV &amp; lettre personnalisée (0 invention).</div>
        </div>
        <div class="btn-row">
          <a class="btn btn-sec" href="/api/export-csv">Exporter CSV Excel</a>
          <button class="btn btn-sec" id="btn-refresh-all" type="button">Rafraîchir</button>
        </div>
      </div>
      <nav class="tabs">
        <button class="tab-btn active" data-tab="tab-offers">1. Explorer les offres</button>
        <button class="tab-btn" data-tab="tab-favorites">2. Ma sélection (<span id="fav-count-tab">0</span>)</button>
        <button class="tab-btn" data-tab="tab-jobtailor">3. Assistant CV &amp; Lettre</button>
        <button class="tab-btn" data-tab="tab-changes">4. Nouveautés &amp; Marché</button>
        <button class="tab-btn" data-tab="tab-diagnostic">5. Diagnostic &amp; Collecte</button>
      </nav>
    </div>
  </header>

  <main class="wrap">
    <div id="ui-banner" class="banner" role="alert"></div>

    <!-- TAB 1: OFFERS & FILTERS (Default Landing Page for Candidate) -->
    <section id="tab-offers" class="tab-panel active">
      <div class="layout-sidebar">
        <aside class="box" style="height:fit-content;">
          <h2>Filtres de recherche</h2>
          <div class="field">
            <label for="f-q">Mot-clé (insensible aux accents)</label>
            <input type="text" id="f-q" placeholder="Python, développeur, Québec, Desjardins...">
          </div>
          <div class="field">
            <label for="f-source">Plateforme source</label>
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
            <label for="f-cnp">Code CNP 2021 TI</label>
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
            <label for="f-techno">Technologie demandée</label>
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
            <label for="f-modalite">Modalité de travail</label>
            <select id="f-modalite">
              <option value="">Toutes</option>
              <option value="Télétravail">Télétravail</option>
              <option value="Hybride">Hybride</option>
              <option value="Sur place">Sur place</option>
            </select>
          </div>
          <div class="field">
            <label for="f-sal-min">Salaire minimum ($/h ou $/an)</label>
            <input type="number" id="f-sal-min" min="0" placeholder="Ex. 25 ou 60000">
          </div>
          <div class="field">
            <label for="f-sort">Tri</label>
            <select id="f-sort">
              <option value="dec">Pertinence DEC</option>
              <option value="date">Date de publication</option>
              <option value="salary">Salaire chiffré</option>
            </select>
          </div>
          <label style="display:flex;gap:0.45rem;align-items:center;font-size:0.84rem;margin:0.35rem 0;">
            <input type="checkbox" id="f-stages"> Stages TI uniquement
          </label>
          <label style="display:flex;gap:0.45rem;align-items:center;font-size:0.84rem;margin:0.35rem 0;">
            <input type="checkbox" id="f-full-desc"> Descriptions complètes uniquement
          </label>
          <label style="display:flex;gap:0.45rem;align-items:center;font-size:0.84rem;margin:0.35rem 0;">
            <input type="checkbox" id="f-nouvelles"> Offres nouvelles uniquement
          </label>
          <label style="display:flex;gap:0.45rem;align-items:center;font-size:0.84rem;margin:0.35rem 0;">
            <input type="checkbox" id="f-doublons"> Multi-sites fusionnées (`doublons`) uniquement
          </label>
          <div class="btn-row">
            <button class="btn" id="btn-apply-filters" type="button">Filtrer</button>
            <button class="btn btn-sec" id="btn-reset-filters" type="button">Réinitialiser</button>
          </div>
        </aside>

        <div>
          <div class="box" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:0.5rem;">
            <strong id="offers-count-label">Chargement...</strong>
            <div class="btn-row" style="margin:0;">
              <button class="btn btn-sec" id="btn-prev-page" type="button">&laquo; Précédent</button>
              <span id="page-label" style="font-size:0.84rem;color:var(--muted);">Page 1 / 1</span>
              <button class="btn btn-sec" id="btn-next-page" type="button">Suivant &raquo;</button>
            </div>
          </div>
          <div id="offers-list"></div>
        </div>
      </div>
    </section>

    <!-- TAB 2: FAVORITES -->
    <section id="tab-favorites" class="tab-panel">
      <div class="box" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:0.6rem;">
        <div>
          <h2 style="margin:0;border:0;padding:0;">Ma sélection d'offres favorites</h2>
          <div style="font-size:0.84rem;color:var(--muted);">Cliquez sur ★ dans l'explorateur pour sauvegarder les offres sur lesquelles postuler.</div>
        </div>
        <div class="btn-row">
          <a class="btn btn-sec" id="btn-export-fav-csv" href="#">Exporter la sélection (CSV)</a>
          <button class="btn btn-danger" id="btn-clear-favs" type="button">Vider la sélection</button>
        </div>
      </div>
      <div id="favorites-list"></div>
    </section>

    <!-- TAB 3: JOBTAILOR CV & COVER LETTER ASSISTANT (Critères 4 & 5) -->
    <section id="tab-jobtailor" class="tab-panel">
      <div class="grid-2">
        <div class="box">
          <h2>1. Votre CV (.pdf, .docx, .txt, .md, .json)</h2>
          <div class="btn-row">
            <button class="btn btn-sec" id="btn-load-sample-cv" type="button">Charger CV exemple</button>
          </div>
          <div class="field">
            <label for="jt-cv-file">Importer un fichier CV (.pdf, .docx, .txt, .md, .json)</label>
            <input type="file" id="jt-cv-file" accept=".pdf,.docx,.txt,.md,.json">
          </div>
          <div class="field">
            <label for="jt-cv-text">Contenu du CV</label>
            <textarea id="jt-cv-text" placeholder="Importez un fichier .pdf/.docx ou collez votre CV ici..."></textarea>
          </div>
          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:0.65rem;margin-top:0.5rem;">
            <div class="field" style="margin:0;">
              <label for="jt-zone-mode">Zone géographique</label>
              <select id="jt-zone-mode">
                <option value="auto">Ma zone détectée dans le CV (+ régions voisines &amp; Télétravail)</option>
                <option value="strict_region">Uniquement ma région exacte &amp; Télétravail</option>
                <option value="all">Tout le Québec / Canada (sans filtre de zone)</option>
              </select>
            </div>
            <div class="field" style="margin:0;">
              <label for="jt-region-override">Région forcée (optionnel)</label>
              <select id="jt-region-override">
                <option value="">Auto (ville détectée dans le CV)</option>
                <option value="Abitibi-Témiscamingue">Abitibi-Témiscamingue</option>
                <option value="Bas-Saint-Laurent">Bas-Saint-Laurent</option>
                <option value="Capitale-Nationale">Capitale-Nationale (Québec)</option>
                <option value="Centre-du-Québec">Centre-du-Québec</option>
                <option value="Chaudière-Appalaches">Chaudière-Appalaches (Lévis / Beauce)</option>
                <option value="Côte-Nord">Côte-Nord</option>
                <option value="Estrie">Estrie (Sherbrooke)</option>
                <option value="Gaspésie–Îles-de-la-Madeleine">Gaspésie–Îles-de-la-Madeleine</option>
                <option value="Lanaudière">Lanaudière</option>
                <option value="Laurentides">Laurentides</option>
                <option value="Laval">Laval</option>
                <option value="Mauricie">Mauricie (Trois-Rivières)</option>
                <option value="Montérégie">Montérégie (Longueuil / Brossard)</option>
                <option value="Montréal">Montréal</option>
                <option value="Nord-du-Québec">Nord-du-Québec</option>
                <option value="Outaouais">Outaouais (Gatineau)</option>
                <option value="Saguenay–Lac-Saint-Jean">Saguenay–Lac-Saint-Jean</option>
              </select>
            </div>
            <div class="field" style="margin:0;">
              <label for="jt-target-type">Type d'offres ciblées</label>
              <select id="jt-target-type">
                <option value="auto">Auto selon mon CV (stage si étudiant, emploi sinon)</option>
                <option value="stages">Stages TI uniquement</option>
                <option value="junior">Stages &amp; postes Junior / DEC uniquement</option>
              </select>
            </div>
            <div class="field" style="margin:0;">
              <label for="jt-top-n" title="Plafond du nombre d'offres compatibles affichées (ne complète jamais avec des offres incohérentes)">Nombre max d'offres affichées</label>
              <input type="number" id="jt-top-n" value="10" min="1" max="25">
            </div>
          </div>
          <label class="chk" style="margin-top:0.6rem;">
            <input type="checkbox" id="jt-strict-elig" checked>
            <span>Filtrage strict de cohérence (exclure les offres demandant plus d'années d'expérience, un diplôme supérieur ou hors de ma zone)</span>
          </label>
          <div class="btn-row" style="margin-top:0.65rem;">
            <button class="btn" id="btn-run-cv" type="button">Analyser CV &amp; Classer les offres</button>
          </div>
          <div id="jt-cv-profile" style="margin-top:0.65rem;font-size:0.85rem;color:#86efac;"></div>
          <div id="jt-cv-diagnostics" style="margin-top:0.5rem;font-size:0.82rem;color:#cbd5e1;"></div>
        </div>

        <div class="box">
          <h2>2. Offre ciblée &amp; Brouillon de lettre (optionnel)</h2>
          <div class="btn-row">
            <button class="btn btn-sec" id="btn-load-sample-letter" type="button">Charger lettre exemple</button>
          </div>
          <div class="field">
            <label for="jt-offer-id">ID de l'offre ciblée (prérempli via « Préparer ma candidature » ou 1re du classement)</label>
            <input type="text" id="jt-offer-id" placeholder="Ex. ge-50917786 (laisser vide = meilleur match)">
          </div>
          <div class="field">
            <label for="jt-letter-text">Votre brouillon de lettre (facultatif : pour audit + révision ciblée)</label>
            <textarea id="jt-letter-text" placeholder="Laissez vide pour générer une proposition Vous / Moi / Nous à partir de votre CV réel, ou collez votre brouillon..."></textarea>
          </div>
          <div class="btn-row">
            <button class="btn btn-green" id="btn-tailor-app" type="button">Générer CV adapté + Lettre personnalisée</button>
            <button class="btn btn-sec" id="btn-run-letter" type="button">Auditer seulement</button>
          </div>
        </div>
      </div>

      <div id="jt-deliverables" class="grid-2" style="display:none;">
        <div class="box">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:0.5rem;">
            <h2 style="margin:0;border:0;padding:0;">CV adapté (Plan &amp; Markdown — 0 invention)</h2>
            <div class="btn-row" style="margin:0;">
              <button class="btn btn-sec" id="btn-copy-cv-plan" type="button">Copier</button>
              <button class="btn" id="btn-dl-cv-plan" type="button">Télécharger .md</button>
            </div>
          </div>
          <pre class="console" id="jt-cv-plan-out" style="margin-top:0.65rem;max-height:460px;"></pre>
        </div>

        <div class="box">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:0.5rem;">
            <h2 style="margin:0;border:0;padding:0;">Lettre personnalisée (Vous / Moi / Nous)</h2>
            <div class="btn-row" style="margin:0;">
              <button class="btn btn-sec" id="btn-copy-letter" type="button">Copier</button>
              <button class="btn" id="btn-dl-letter" type="button">Télécharger .txt</button>
            </div>
          </div>
          <pre class="console" id="jt-letter-gen-out" style="margin-top:0.65rem;max-height:280px;"></pre>
          <div id="jt-letter-trace" style="font-size:0.82rem;color:#cbd5e1;margin-top:0.5rem;"></div>
        </div>
      </div>

      <div id="jt-letter-result"></div>
      <div id="jt-cv-matches"></div>
    </section>

    <!-- TAB 4: MARKET & CHANGES -->
    <section id="tab-changes" class="tab-panel">
      <div class="kpi-grid">
        <div class="kpi"><div class="kpi-label">Offres TI unifiées</div><div class="kpi-val" id="kpi-total">0</div></div>
        <div class="kpi"><div class="kpi-label">Vraies descriptions</div><div class="kpi-val" id="kpi-fulldesc">0</div></div>
        <div class="kpi"><div class="kpi-label">Sources actives</div><div class="kpi-val" id="kpi-sources">0 / 5</div></div>
        <div class="kpi"><div class="kpi-label">Nouvelles / Disparues</div><div class="kpi-val" id="kpi-changes">0 / 0</div></div>
        <div class="kpi"><div class="kpi-label">Doublons fusionnés</div><div class="kpi-val" id="kpi-dups">0</div></div>
        <div class="kpi"><div class="kpi-label">Cache disque</div><div class="kpi-val" id="kpi-cache">0 Mo</div></div>
      </div>

      <div class="grid-2">
        <div class="box">
          <h2>Répartition par source &amp; Top technologies</h2>
          <div id="chart-sources"></div>
          <h2 style="margin-top:1rem;">Top 10 technologies vérifiées</h2>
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

    <!-- TAB 5: DIAGNOSTIC & PIPELINE (Secondary technical tab) -->
    <section id="tab-diagnostic" class="tab-panel">
      <div class="grid-2">
        <div class="box">
          <h2>Contrôle qualité (`--verifier`)</h2>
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
          <h2>Maintenance hors ligne</h2>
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
          <h2>Collecte live respectueuse (`--collecte-complete`)</h2>
          <p style="font-size:0.84rem;color:var(--muted);margin-top:0;">
            Vérifie `robots.txt` sur les 5 sites, respecte le délai de 5 s sur Guichet-Emplois et le plafond Remotive, puis met à jour `data/`.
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

    const FAV_STORAGE_KEY = 'jobtailor_favorites_v1';
    let currentPage = 1;
    let currentTotalPages = 1;
    let lastCvPlanText = '';
    let lastLetterText = '';
    let lastTargetId = '';

    function getFavorites() {{
      try {{
        const arr = JSON.parse(localStorage.getItem(FAV_STORAGE_KEY) || '[]');
        return Array.isArray(arr) ? arr : [];
      }} catch (_e) {{
        return [];
      }}
    }}

    function saveFavorites(list) {{
      localStorage.setItem(FAV_STORAGE_KEY, JSON.stringify(list));
      document.getElementById('fav-count-tab').textContent = String(list.length);
    }}

    function toggleFavorite(id) {{
      const favs = getFavorites();
      const idx = favs.indexOf(id);
      if (idx >= 0) favs.splice(idx, 1);
      else favs.push(id);
      saveFavorites(favs);
      loadOffers().catch(e => showBanner(e.message, true));
      loadFavorites().catch(e => showBanner(e.message, true));
    }}

    function switchTab(tabId) {{
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === tabId));
      document.querySelectorAll('.tab-panel').forEach(p => p.classList.toggle('active', p.id === tabId));
    }}

    document.querySelectorAll('.tab-btn').forEach(btn => {{
      btn.onclick = () => switchTab(btn.dataset.tab);
    }});

    function showBanner(msg, isError) {{
      const b = document.getElementById('ui-banner');
      if (!msg) {{ b.className = 'banner'; b.textContent = ''; return; }}
      b.className = 'banner show ' + (isError ? 'err' : 'ok');
      b.textContent = msg;
      if (!isError) setTimeout(() => {{ b.className = 'banner'; }}, 4500);
    }}

    function isSafeHttpUrl(u) {{
      return typeof u === 'string' && /^https?:\\/\\//i.test(u.trim());
    }}

    const CSRF_TOKEN = (document.querySelector('meta[name="csrf-token"]') || {{}}).content || '';

    async function apiJson(url, opts) {{
      const reqOpts = Object.assign({{}}, opts || {{}});
      const method = String(reqOpts.method || 'GET').toUpperCase();
      if (method !== 'GET' && method !== 'HEAD') {{
        const hdrs = Object.assign({{}}, reqOpts.headers || {{}});
        if (!hdrs['Content-Type'] && !hdrs['content-type']) {{
          hdrs['Content-Type'] = 'application/json';
        }}
        if (CSRF_TOKEN && !hdrs['X-CSRF-Token'] && !hdrs['x-csrf-token']) {{
          hdrs['X-CSRF-Token'] = CSRF_TOKEN;
        }}
        reqOpts.headers = hdrs;
      }}
      const res = await fetch(url, reqOpts);
      let data = {{}};
      try {{
        data = await res.json();
      }} catch (_e) {{
        data = {{ error: 'Réponse invalide du serveur (HTTP ' + res.status + ')' }};
      }}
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

    function downloadTextFile(filename, content) {{
      const blob = new Blob([content], {{ type: 'text/plain;charset=utf-8;' }});
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = filename;
      a.click();
    }}

    async function prepareApplicationForOffer(offerId) {{
      document.getElementById('jt-offer-id').value = offerId;
      switchTab('tab-jobtailor');
      const cvText = document.getElementById('jt-cv-text').value.trim();
      if (!cvText) {{
        showBanner("Offre [" + offerId + "] sélectionnée : importez votre CV ou cliquez sur « Charger CV exemple » puis générez vos documents.", false);
        return;
      }}
      await runTailorApplication(offerId);
    }}

    function renderOfferCard(o, extraMatch) {{
      const favSet = new Set(getFavorites());
      const isFav = favSet.has(o.id);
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

      const favBtn = document.createElement('button');
      favBtn.type = 'button';
      favBtn.className = 'btn btn-fav' + (isFav ? ' active' : '');
      favBtn.textContent = isFav ? '★ Favori' : '☆ Favori';
      favBtn.onclick = () => toggleFavorite(o.id);
      actionsDiv.appendChild(favBtn);

      const prepBtn = document.createElement('button');
      prepBtn.type = 'button';
      prepBtn.className = 'btn btn-green';
      prepBtn.textContent = 'Préparer ma candidature';
      prepBtn.onclick = () => prepareApplicationForOffer(o.id).catch(e => showBanner(e.message, true));
      actionsDiv.appendChild(prepBtn);

      const link = document.createElement('a');
      link.className = 'btn btn-sec';
      link.href = isSafeHttpUrl(o.url) ? o.url : '#';
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.textContent = 'Ouvrir (' + o.source + ')';
      actionsDiv.appendChild(link);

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
      if (extraMatch) {{
        addB("Score d'adéquation : " + extraMatch.score_ats + '/100', 'badge-score');
        if (extraMatch.eligible === false && extraMatch.motif_exclusion) {{
          addB('⚠ Hors profil : ' + extraMatch.motif_exclusion, 'badge-warn');
        }}
      }}
      if (o.nouvelle) addB('NOUVELLE', 'badge-new');
      if (o.est_stage) addB('STAGE TI', 'badge-stage');
      if (o.code_cnp) addB('CNP ' + o.code_cnp + (o.origine_cnp ? ' (' + o.origine_cnp + ')' : ''), '');
      if (o.domaine_ti) addB(o.domaine_ti, '');
      if (o.niveau_seniorite) addB(o.niveau_seniorite, '');
      if (o.experience_requise) {{
        const expShort = o.experience_requise.length > 44 ? o.experience_requise.slice(0, 42) + '…' : o.experience_requise;
        addB('Exp. : ' + expShort, '');
      }}
      addB('DEC : ' + (o.score_pertinence_dec ?? 0) + '/100', 'badge-score');
      if (o.salaire) addB(o.salaire, '');
      if (o.modalite) addB(o.modalite, '');
      if (o.date_publication) addB(o.date_publication, '');
      if (!o.description_complete) addB('Résumé partenaire', 'badge-warn');
      if (Array.isArray(o.doublons) && o.doublons.length) addB('Aussi publié sur : ' + o.doublons.join(', '), 'badge-dup');
      card.appendChild(badges);

      const skRow = document.createElement('div');
      skRow.className = 'skills';
      const sharedSet = extraMatch ? new Set(extraMatch.competences_communes || []) : null;
      if ((o.competences_cles || []).length === 0) {{
        const sp = document.createElement('span');
        sp.className = 'badge';
        sp.textContent = o.est_stage ? 'Stage TI généraliste (sans outil imposé)' : 'Aucune technologie explicite détectée';
        skRow.appendChild(sp);
      }} else {{
        (o.competences_cles || []).forEach(sk => {{
          const sp = document.createElement('span');
          sp.className = 'sk' + (sharedSet ? (sharedSet.has(sk) ? ' sk-ok' : ' sk-miss') : '');
          sp.textContent = sk;
          skRow.appendChild(sp);
        }});
      }}
      card.appendChild(skRow);

      if (extraMatch) {{
        if (Array.isArray(extraMatch.raisons_score) && extraMatch.raisons_score.length) {{
          const ul = document.createElement('ul');
          ul.className = 'reasons-list';
          extraMatch.raisons_score.forEach(r => {{
            const li = document.createElement('li');
            li.textContent = r;
            ul.appendChild(li);
          }});
          card.appendChild(ul);
        }}
        if (Array.isArray(extraMatch.suggestions_adaptation_cv)) {{
          extraMatch.suggestions_adaptation_cv.forEach(sTxt => {{
            const sug = document.createElement('p');
            sug.style.fontSize = '0.83rem';
            sug.style.color = '#86efac';
            sug.style.margin = '0.25rem 0';
            sug.textContent = '• ' + sTxt;
            card.appendChild(sug);
          }});
        }}
      }}

      const det = document.createElement('details');
      const sum = document.createElement('summary');
      sum.textContent = o.description_complete ? 'Description complète et missions clés' : 'Résumé extrait de l\\'annonce partenaire';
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
      document.getElementById('kpi-fulldesc').textContent = String(rep.offres_avec_description_complete ?? 0);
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
        row.textContent = "Lancez une collecte complète ci-dessous pour activer les contrôles qualité.";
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
        ['region', 'f-region'], ['techno', 'f-techno'], ['seniorite', 'f-seniorite'],
        ['modalite', 'f-modalite'], ['salaire_min', 'f-sal-min'], ['sort', 'f-sort'],
      ];
      mapIds.forEach(([k, id]) => {{
        const v = document.getElementById(id).value.trim();
        if (v) params.set(k, v);
      }});
      if (document.getElementById('f-stages').checked) params.set('stages', '1');
      if (document.getElementById('f-full-desc').checked) params.set('full_desc', '1');
      if (document.getElementById('f-nouvelles').checked) params.set('nouvelles', '1');
      if (document.getElementById('f-doublons').checked) params.set('doublons', '1');
      params.set('page', String(currentPage));
      params.set('limit', '30');

      const res = await apiJson('/api/offers?' + params.toString());
      currentPage = res.page || 1;
      currentTotalPages = res.total_pages || 1;
      document.getElementById('offers-count-label').textContent = res.total_matching + ' offre(s) trouvée(s) sur ' + res.total_dataset;
      document.getElementById('page-label').textContent = 'Page ' + currentPage + ' / ' + currentTotalPages;
      document.getElementById('btn-prev-page').disabled = currentPage <= 1;
      document.getElementById('btn-next-page').disabled = currentPage >= currentTotalPages;

      const el = document.getElementById('offers-list');
      el.textContent = '';
      if (!res.offers.length) {{
        const empty = document.createElement('div');
        empty.className = 'box';
        empty.textContent = res.total_dataset === 0
          ? "Aucune offre en base. Lancez une collecte depuis l'onglet « 5. Diagnostic & Collecte »."
          : 'Aucune offre ne correspond aux filtres sélectionnés.';
        el.appendChild(empty);
        return;
      }}
      res.offers.forEach(o => el.appendChild(renderOfferCard(o, null)));
    }}

    async function loadFavorites() {{
      const favs = getFavorites();
      document.getElementById('fav-count-tab').textContent = String(favs.length);
      const listEl = document.getElementById('favorites-list');
      listEl.textContent = '';
      const exportLink = document.getElementById('btn-export-fav-csv');
      if (favs.length === 0) {{
        exportLink.href = '#';
        const box = document.createElement('div');
        box.className = 'box';
        box.textContent = 'Aucune offre en favori pour le moment.';
        listEl.appendChild(box);
        return;
      }}
      exportLink.href = '/api/export-csv?ids=' + encodeURIComponent(favs.join(','));
      const res = await apiJson('/api/offers?ids=' + encodeURIComponent(favs.join(',')) + '&limit=200');
      if (!res.offers.length) {{
        const box = document.createElement('div');
        box.className = 'box';
        box.textContent = 'Les offres sauvegardées ne figurent plus dans la collecte active.';
        listEl.appendChild(box);
        return;
      }}
      res.offers.forEach(o => listEl.appendChild(renderOfferCard(o, null)));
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
          a.href = isSafeHttpUrl(d.url) ? d.url : '#';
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

    function renderCvMatches(res) {{
      const profEl = document.getElementById('jt-cv-profile');
      const diagEl = document.getElementById('jt-cv-diagnostics');
      profEl.textContent = '';
      diagEl.textContent = '';
      const p = res.profile;
      const locStr = p.ville_detectee
        ? (p.ville_detectee + (p.region_detectee ? ' (' + p.region_detectee + ')' : ''))
        : (p.region_detectee || 'Non détecté dans le CV');
      const expStr = (p.annees_experience === 0 && p.est_etudiant_ou_finissant)
        ? '0 an (Étudiant / finissant)'
        : (p.annees_experience !== null && p.annees_experience !== undefined ? (p.annees_experience + ' an(s)') : 'Non précisée');

      const line1 = document.createElement('div');
      line1.textContent = 'Profil extrait du CV : ' + p.domaine_principal + ' | ' + p.niveau_seniorite + ' | Expérience TI : ' + expStr + ' | Études : ' + p.niveau_etudes + ' | Domicile : ' + locStr;
      profEl.appendChild(line1);

      const line2 = document.createElement('div');
      line2.style.color = '#a7f3d0';
      line2.style.marginTop = '0.2rem';
      line2.textContent = 'Compétences TI vérifiées (' + p.competences.length + ') : ' + (p.competences.join(', ') || 'Aucune');
      profEl.appendChild(line2);

      if (res.diagnostics) {{
        const d = res.diagnostics;
        const box = document.createElement('div');
        box.style.background = 'rgba(15, 23, 42, 0.75)';
        box.style.border = '1px solid var(--border)';
        box.style.borderRadius = '8px';
        box.style.padding = '0.55rem 0.75rem';

        const head = document.createElement('div');
        head.style.color = '#7dd3fc';
        head.style.fontWeight = '600';
        head.textContent = 'Diagnostic du moteur (en mémoire locale : ' + d.duree_analyse_ms + ' ms) : '
          + d.total_offres_analysees + ' offres TI analysées → '
          + d.offres_ecartees_total + ' écartées → '
          + d.offres_eligibles_total + ' compatible(s) avec votre profil ('
          + d.offres_affichees + ' affichée(s), plafond : ' + d.plafond_top_n + ').';
        box.appendChild(head);

        const zLine = document.createElement('div');
        zLine.style.marginTop = '0.2rem';
        zLine.textContent = 'Zone géographique appliquée : ' + (d.zone_appliquee || 'Toutes régions');
        box.appendChild(zLine);

        const cats = d.exclusions_par_categorie || {{}};
        const catEntries = Object.entries(cats);
        if (catEntries.length > 0) {{
          const cLine = document.createElement('div');
          cLine.style.marginTop = '0.2rem';
          cLine.style.color = '#94a3b8';
          cLine.textContent = 'Détail des offres incohérentes filtrées : ' + catEntries.map(([k, v]) => k + ' (' + v + ')').join(' • ');
          box.appendChild(cLine);
        }}
        diagEl.appendChild(box);
      }}

      const list = document.getElementById('jt-cv-matches');
      list.textContent = '';
      if (res.diagnostics && (!res.matches || res.matches.length === 0)) {{
        const empty = document.createElement('div');
        empty.className = 'box';
        empty.style.borderColor = 'var(--orange)';
        empty.textContent = "Aucune offre active ne respecte simultanément votre niveau d'expérience, votre diplôme, vos technologies et votre zone géographique. Vous pouvez élargir « Zone géographique » à Tout le Québec / Canada ou décocher « Filtrage strict de cohérence » pour explorer les écarts (Gap Analysis).";
        list.appendChild(empty);
        return;
      }}
      (res.matches || []).forEach(m => list.appendChild(renderOfferCard(m.offer, m)));
    }}

    async function runTailorApplication(overrideOfferId) {{
      const cvText = document.getElementById('jt-cv-text').value;
      const letterText = document.getElementById('jt-letter-text').value;
      const offerId = (overrideOfferId !== undefined ? overrideOfferId : document.getElementById('jt-offer-id').value).trim();
      const res = await apiJson('/api/tailor-application', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ cv_text: cvText, offer_id: offerId, letter_text: letterText }}),
      }});
      lastTargetId = res.offer.id;
      lastCvPlanText = res.cv_plan.cv_adapte_markdown || '';
      lastLetterText = res.tailored_letter.lettre_texte || '';
      document.getElementById('jt-offer-id').value = res.offer.id;
      document.getElementById('jt-cv-plan-out').textContent = lastCvPlanText;
      document.getElementById('jt-letter-gen-out').textContent = lastLetterText;

      const traceEl = document.getElementById('jt-letter-trace');
      traceEl.textContent = '';
      (res.tailored_letter.elements_cv_utilises || []).forEach(it => {{
        const d = document.createElement('div');
        d.style.color = '#86efac';
        d.textContent = '✓ ' + it;
        traceEl.appendChild(d);
      }});
      (res.tailored_letter.alertes_honnetete || []).forEach(al => {{
        const d = document.createElement('div');
        d.style.color = '#fcd34d';
        d.textContent = '⚠ ' + al;
        traceEl.appendChild(d);
      }});
      document.getElementById('jt-deliverables').style.display = 'grid';

      if (res.formatted_letter_audit) {{
        const box = document.getElementById('jt-letter-result');
        box.textContent = '';
        const pre = document.createElement('pre');
        pre.className = 'console';
        pre.textContent = res.formatted_letter_audit;
        box.appendChild(pre);
      }}
      showBanner("Dossier préparé pour [" + res.offer.id + "] (Score d'adéquation : " + res.match.score_ats + '/100).', false);
    }}

    document.getElementById('btn-apply-filters').onclick = () => {{
      currentPage = 1;
      loadOffers().catch(e => showBanner(e.message, true));
    }};
    document.getElementById('btn-reset-filters').onclick = () => {{
      ['f-q', 'f-source', 'f-cnp', 'f-domaine', 'f-region', 'f-techno', 'f-seniorite', 'f-modalite', 'f-sal-min'].forEach(id => document.getElementById(id).value = '');
      document.getElementById('f-sort').value = 'dec';
      ['f-stages', 'f-full-desc', 'f-nouvelles', 'f-doublons'].forEach(id => document.getElementById(id).checked = false);
      currentPage = 1;
      loadOffers().catch(e => showBanner(e.message, true));
    }};
    document.getElementById('btn-prev-page').onclick = () => {{
      if (currentPage > 1) {{ currentPage -= 1; loadOffers().catch(e => showBanner(e.message, true)); }}
    }};
    document.getElementById('btn-next-page').onclick = () => {{
      if (currentPage < currentTotalPages) {{ currentPage += 1; loadOffers().catch(e => showBanner(e.message, true)); }}
    }};
    document.getElementById('btn-clear-favs').onclick = () => {{
      saveFavorites([]);
      loadOffers().catch(e => showBanner(e.message, true));
      loadFavorites().catch(e => showBanner(e.message, true));
    }};

    document.getElementById('btn-load-sample-cv').onclick = async () => {{
      try {{
        const ex = await apiJson('/api/examples');
        const txt = ex.cv || '';
        document.getElementById('jt-cv-text').value = txt;
        if (txt.trim()) {{
          const res = await apiJson('/api/cv-match', {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify({{ cv_text: txt, extract_only: true }}),
          }});
          renderCvMatches(res);
          showBanner('CV exemple chargé — cliquez sur « Analyser CV & Classer les offres » pour lancer le matching.', false);
        }}
      }} catch (e) {{ showBanner(e.message, true); }}
    }};
    document.getElementById('btn-load-sample-letter').onclick = async () => {{
      try {{
        const ex = await apiJson('/api/examples');
        document.getElementById('jt-letter-text').value = ex.letter || '';
      }} catch (e) {{ showBanner(e.message, true); }}
    }};

    document.getElementById('jt-cv-file').addEventListener('change', async (ev) => {{
      const file = ev.target.files && ev.target.files[0];
      if (!file) return;
      try {{
        const lowName = file.name.toLowerCase();
        if (lowName.endsWith('.docx') || lowName.endsWith('.pdf')) {{
          const buf = await file.arrayBuffer();
          const bytes = new Uint8Array(buf);
          let bin = '';
          for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
          const b64 = btoa(bin);
          const payload = {{ extract_only: true }};
          if (lowName.endsWith('.pdf')) payload.pdf_base64 = b64;
          else payload.docx_base64 = b64;
          const res = await apiJson('/api/cv-match', {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify(payload),
          }});
          document.getElementById('jt-cv-text').value = res.extracted_cv_text || '';
          renderCvMatches(res);
          showBanner('CV importé : ' + file.name + ' — cliquez sur « Analyser CV & Classer les offres » pour lancer le matching.', false);
        }} else {{
          const txt = await file.text();
          document.getElementById('jt-cv-text').value = txt;
          const res = await apiJson('/api/cv-match', {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify({{ cv_text: txt, extract_only: true }}),
          }});
          renderCvMatches(res);
          showBanner('CV importé : ' + file.name + ' — cliquez sur « Analyser CV & Classer les offres » pour lancer le matching.', false);
        }}
      }} catch (e) {{
        showBanner('Erreur import fichier : ' + e.message, true);
      }}
    }});

    document.getElementById('btn-run-cv').onclick = async () => {{
      try {{
        const cvText = document.getElementById('jt-cv-text').value;
        const topN = Number(document.getElementById('jt-top-n').value) || 10;
        const zoneMode = document.getElementById('jt-zone-mode').value || 'auto';
        const regionFilter = document.getElementById('jt-region-override').value || '';
        const targetType = document.getElementById('jt-target-type').value || 'auto';
        const strictElig = document.getElementById('jt-strict-elig').checked;
        const res = await apiJson('/api/cv-match', {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{
            cv_text: cvText,
            top_n: topN,
            zone_mode: zoneMode,
            region_filter: regionFilter,
            target_type: targetType,
            strict_eligibility: strictElig,
          }}),
        }});
        renderCvMatches(res);
      }} catch (e) {{ showBanner(e.message, true); }}
    }};

    document.getElementById('btn-tailor-app').onclick = () => {{
      runTailorApplication().catch(e => showBanner(e.message, true));
    }};

    document.getElementById('btn-run-letter').onclick = async () => {{
      try {{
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
      }} catch (e) {{ showBanner(e.message, true); }}
    }};

    document.getElementById('btn-copy-cv-plan').onclick = async () => {{
      if (!lastCvPlanText) return;
      await navigator.clipboard.writeText(lastCvPlanText);
      showBanner('Plan CV adapté copié dans le presse-papiers.', false);
    }};
    document.getElementById('btn-dl-cv-plan').onclick = () => {{
      if (lastCvPlanText) downloadTextFile('cv_adapte_' + (lastTargetId || 'offre') + '.md', lastCvPlanText);
    }};
    document.getElementById('btn-copy-letter').onclick = async () => {{
      if (!lastLetterText) return;
      await navigator.clipboard.writeText(lastLetterText);
      showBanner('Lettre personnalisée copiée dans le presse-papiers.', false);
    }};
    document.getElementById('btn-dl-letter').onclick = () => {{
      if (lastLetterText) downloadTextFile('lettre_' + (lastTargetId || 'offre') + '.txt', lastLetterText);
    }};

    document.getElementById('btn-run-verifier').onclick = () => loadVerifier().catch(e => showBanner(e.message, true));
    document.getElementById('btn-view-common').onclick = async () => {{
      try {{
        const res = await apiJson('/api/format-commun');
        showBanner((res.ok ? 'PASS : ' : 'FAIL : ') + res.message, !res.ok);
      }} catch (e) {{ showBanner(e.message, true); }}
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
      }} catch (e) {{
        showBanner(e.message, true);
      }} finally {{
        btn.disabled = false;
      }}
    }};

    function logAction(txt) {{
      document.getElementById('actions-console').textContent = txt;
    }}

    document.getElementById('btn-act-consolidate').onclick = async () => {{
      try {{
        logAction('Consolidation hors ligne en cours...');
        const res = await apiJson('/api/consolidate', {{ method: 'POST', body: '{{}}' }});
        logAction(res.message);
        showBanner(res.message, false);
        await refreshAll();
      }} catch (e) {{ showBanner(e.message, true); }}
    }};

    document.getElementById('btn-act-clean-cache').onclick = async () => {{
      try {{
        const res = await apiJson('/api/clean-cache', {{ method: 'POST', body: '{{}}' }});
        logAction(res.message);
        showBanner(res.message, false);
        await refreshAll();
      }} catch (e) {{ showBanner(e.message, true); }}
    }};

    document.getElementById('btn-act-purge').onclick = async () => {{
      if (!confirm('Confirmer la purge des fichiers générés et du cache ?')) return;
      try {{
        const keep = document.getElementById('chk-keep-history').checked;
        const res = await apiJson('/api/purge', {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ keep_history: keep }}),
        }});
        logAction(res.message);
        showBanner(res.message, false);
        await refreshAll();
      }} catch (e) {{ showBanner(e.message, true); }}
    }};

    let pollTimer = null;
    async function pollCollectStatus() {{
      try {{
        const st = await apiJson('/api/collecte-status');
        document.getElementById('collect-status-badge').textContent = st.running ? 'Collecte en cours...' : (st.last_status || '');
        if (st.logs) logAction(st.logs);
        if (!st.running && pollTimer) {{
          clearInterval(pollTimer);
          pollTimer = null;
          document.getElementById('btn-act-collect').disabled = false;
          await refreshAll();
        }}
      }} catch (e) {{
        showBanner(e.message, true);
      }}
    }}

    document.getElementById('btn-act-collect').onclick = async () => {{
      try {{
        const noCache = document.getElementById('chk-no-cache').checked;
        document.getElementById('btn-act-collect').disabled = true;
        const res = await apiJson('/api/collecte-start', {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ sans_cache: noCache }}),
        }});
        logAction(res.message);
        if (!pollTimer) pollTimer = setInterval(pollCollectStatus, 2500);
      }} catch (e) {{
        document.getElementById('btn-act-collect').disabled = false;
        showBanner(e.message, true);
      }}
    }};

    async function refreshAll() {{
      await Promise.all([loadOffers(), loadFavorites(), loadOverview(), loadVerifier(), loadChanges()]);
    }}

    document.getElementById('btn-refresh-all').onclick = () => refreshAll().catch(e => showBanner(e.message, true));
    refreshAll().catch(err => showBanner('Erreur : ' + err.message, true));
  </script>
</body>
</html>
"""


def _extract_hostname_from_netloc(netloc: str) -> str:
    """Extrait le nom d'hôte normalisé (sans port) depuis un en-tête Host ou une URL."""
    val = (netloc or "").strip().lower()
    if not val:
        return ""
    if val.startswith("["):
        end = val.find("]")
        return val[1:end] if end > 0 else val
    return val.split(":", 1)[0]


def create_web_handler(
    data_dir: Path = DATA_DIR,
    cache_dir: Path = CACHE_DIR,
    project_dir: Path = PROJECT_DIR,
    allowed_hosts: set[str] | tuple[str, ...] | None = None,
) -> type[BaseHTTPRequestHandler]:
    """Fabrique un gestionnaire HTTP lié aux dossiers `data_dir`, `cache_dir` et `project_dir`."""
    collect_lock = threading.Lock()
    collect_state: dict[str, object] = {"running": False, "last_status": "", "logs": ""}
    csrf_token = secrets.token_urlsafe(32)
    normalized_hosts = {"127.0.0.1", "localhost", "::1"}
    if allowed_hosts:
        for h in allowed_hosts:
            norm = _extract_hostname_from_netloc(str(h))
            if norm and norm not in ("0.0.0.0", "::"):
                normalized_hosts.add(norm)

    def _resolve_target_offer(offers: list[JobBankOffer], offer_id: str, cv_text: str) -> JobBankOffer:
        tid = offer_id.strip().lower()
        if tid:
            found = next((o for o in offers if o.id.lower() == tid or o.source_id.lower() == tid), None)
            if found is not None:
                return found
        if cv_text.strip():
            _, strict_top, _ = match_cv_against_offers_detailed(
                cv_text, offers, top_n=1, strict_eligibility=True, zone_mode="auto"
            )
            if strict_top:
                return strict_top[0].offer
            _, top = match_cv_against_offers(cv_text, offers, top_n=1)
            if top:
                return top[0].offer
        return offers[0]

    class WebHandler(BaseHTTPRequestHandler):
        server_csrf_token = csrf_token

        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_json(self, payload: object, status: int = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, html_text: str) -> None:
            body = html_text.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _check_host_header(self) -> bool:
            host_hdr = self.headers.get("Host") or ""
            hostname = _extract_hostname_from_netloc(host_hdr)
            if not hostname or hostname not in normalized_hosts:
                self._send_json({"error": "En-tête Host non autorisé (accès local requis)."}, HTTPStatus.FORBIDDEN)
                return False
            return True

        def _check_post_security(self) -> bool:
            if not self._check_host_header():
                return False
            origin = (self.headers.get("Origin") or "").strip()
            if origin:
                parsed_origin = urlparse(origin)
                origin_host = (parsed_origin.hostname or "").lower()
                if parsed_origin.scheme not in ("http", "https") or origin_host not in normalized_hosts:
                    self._send_json({"error": "Origine (Origin) non autorisée."}, HTTPStatus.FORBIDDEN)
                    return False
            else:
                referer = (self.headers.get("Referer") or "").strip()
                if referer:
                    parsed_ref = urlparse(referer)
                    ref_host = (parsed_ref.hostname or "").lower()
                    if parsed_ref.scheme not in ("http", "https") or ref_host not in normalized_hosts:
                        self._send_json({"error": "Référent (Referer) non autorisé."}, HTTPStatus.FORBIDDEN)
                        return False
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                self._send_json({"error": "Content-Type application/json requis."}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                return False
            token = (self.headers.get("X-CSRF-Token") or "").strip()
            if not token or not hmac.compare_digest(token, csrf_token):
                self._send_json({"error": "Jeton CSRF manquant ou invalide."}, HTTPStatus.FORBIDDEN)
                return False
            return True

        def _ensure_no_active_collection(self) -> bool:
            with collect_lock:
                if collect_state["running"]:
                    self._send_json(
                        {"error": "Opération refusée : une collecte en arrière-plan est actuellement en cours."},
                        HTTPStatus.CONFLICT,
                    )
                    return False
            return True

        def _read_json_body(self) -> dict:
            raw_len = self.headers.get("Content-Length") or "0"
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise ValueError("En-tête Content-Length invalide") from exc
            if length < 0:
                raise ValueError("Content-Length négatif")
            if length > MAX_REQUEST_BODY_BYTES:
                raise _PayloadTooLarge(f"Charge utile trop volumineuse (> {MAX_REQUEST_BODY_BYTES // (1024 * 1024)} Mo)")
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {}
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("Corps JSON invalide") from exc

        def do_GET(self) -> None:
            if not self._check_host_header():
                return
            parsed = urlparse(self.path)
            route = parsed.path
            qs = parse_qs(parsed.query)

            if route in ("/", "/index.html"):
                self._send_html(build_web_dashboard_html(csrf_token=csrf_token))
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
                try:
                    page = max(1, int(qs.get("page", ["1"])[0] or "1"))
                    limit = max(1, min(200, int(qs.get("limit", ["40"])[0] or "40")))
                    sal_min_raw = (qs.get("salaire_min", [""])[0] or "").strip()
                    sal_min = float(sal_min_raw) if sal_min_raw else None
                except ValueError:
                    self._send_json({"error": "Paramètre numérique invalide (page, limit ou salaire_min)."}, HTTPStatus.BAD_REQUEST)
                    return

                offers = _safe_load_offers(data_dir)
                ids_param = (qs.get("ids", [""])[0] or "").strip()
                if ids_param:
                    wanted_ids = {i.strip().lower() for i in ids_param.split(",") if i.strip()}
                    filtered = [o for o in offers if o.id.lower() in wanted_ids]
                else:
                    filtered = filter_offers(
                        offers,
                        region=qs.get("region", [None])[0],
                        domaine=qs.get("domaine", [None])[0],
                        code_cnp=qs.get("cnp", [None])[0],
                        techno=qs.get("techno", [None])[0],
                        seniorite=qs.get("seniorite", [None])[0],
                        source=qs.get("source", [None])[0],
                        stages_only=qs.get("stages", [""])[0] == "1",
                        modalite=qs.get("modalite", [None])[0],
                        salaire_min=sal_min,
                        search_query=qs.get("q", [None])[0],
                        recent_only=True,
                    )

                if qs.get("nouvelles", [""])[0] == "1":
                    filtered = [o for o in filtered if o.nouvelle]
                if qs.get("doublons", [""])[0] == "1":
                    filtered = [o for o in filtered if bool(o.doublons)]
                if qs.get("full_desc", [""])[0] == "1":
                    filtered = [o for o in filtered if bool(o.description_complete and has_full_description(o.description))]

                sort_mode = qs.get("sort", ["dec"])[0]
                if sort_mode == "date":
                    filtered.sort(key=lambda o: o.date_publication or "", reverse=True)
                elif sort_mode == "salary":
                    filtered.sort(key=lambda o: o.salaire_max or o.salaire_min or 0.0, reverse=True)
                else:
                    filtered.sort(
                        key=lambda o: (o.score_pertinence_dec, 1 if o.description_complete else 0, len(o.competences_cles or [])),
                        reverse=True,
                    )

                total_matching = len(filtered)
                total_pages = max(1, (total_matching + limit - 1) // limit)
                if page > total_pages:
                    page = total_pages
                start = (page - 1) * limit
                self._send_json(
                    {
                        "total_dataset": len(offers),
                        "total_matching": total_matching,
                        "page": page,
                        "limit": limit,
                        "total_pages": total_pages,
                        "offers": [asdict(o) for o in filtered[start : start + limit]],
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
                ids_param = (qs.get("ids", [""])[0] or "").strip()
                if ids_param:
                    offers = _safe_load_offers(data_dir)
                    wanted_ids = {i.strip().lower() for i in ids_param.split(",") if i.strip()}
                    sel = [o for o in offers if o.id.lower() in wanted_ids]
                    from pipeline import export_offers_to_csv
                    import tempfile

                    with tempfile.TemporaryDirectory() as tmp:
                        tmp_csv = Path(tmp) / "selection.csv"
                        export_offers_to_csv(sel, tmp_csv)
                        raw = tmp_csv.read_bytes()
                    fname = "jobtailor_selection.csv"
                else:
                    csv_path = data_dir / "offres_unifiees.csv"
                    if not csv_path.is_file():
                        self._send_json({"error": "data/offres_unifiees.csv absent"}, HTTPStatus.NOT_FOUND)
                        return
                    raw = csv_path.read_bytes()
                    fname = "offres_unifiees.csv"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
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
            if not self._check_post_security():
                return
            route = urlparse(self.path).path
            try:
                body = self._read_json_body()
            except _PayloadTooLarge as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                return
            except ValueError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if route == "/api/run-tests":
                buf = io.StringIO()
                loader = unittest.TestLoader()
                suite = loader.discover(start_dir=str(project_dir), pattern="test_*.py")
                runner = unittest.TextTestRunner(stream=buf, verbosity=2)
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
                try:
                    cv_text = _extract_cv_from_body(body)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                if not cv_text.strip():
                    self._send_json({"error": "Fournissez le texte du CV ou un fichier .pdf/.docx."}, HTTPStatus.BAD_REQUEST)
                    return
                if bool(body.get("extract_only", False)):
                    profile = build_candidate_profile_from_text(cv_text)
                    self._send_json(
                        {
                            "extracted_cv_text": cv_text,
                            "profile": asdict(profile),
                            "matches": [],
                        }
                    )
                    return
                offers = _safe_load_offers(data_dir)
                if not offers:
                    self._send_json({"error": "Aucune offre chargée dans data/offres_unifiees.json."}, HTTPStatus.BAD_REQUEST)
                    return
                try:
                    top_n = max(1, min(25, int(body.get("top_n") or 10)))
                except (ValueError, TypeError):
                    self._send_json({"error": "Paramètre top_n invalide."}, HTTPStatus.BAD_REQUEST)
                    return
                strict_elig = bool(body.get("strict_eligibility", True))
                zone_mode = str(body.get("zone_mode") or "auto").strip()
                if zone_mode not in ("auto", "strict_region", "all"):
                    zone_mode = "auto"
                target_type = str(body.get("target_type") or "auto").strip()
                if target_type not in ("auto", "stages", "junior"):
                    target_type = "auto"
                region_filter = str(body.get("region_filter") or "").strip() or None
                profile, matches, diagnostics = match_cv_against_offers_detailed(
                    cv_text,
                    offers,
                    top_n=top_n,
                    strict_eligibility=strict_elig,
                    region_filter=region_filter,
                    zone_mode=zone_mode,
                    target_type=target_type,
                )
                self._send_json(
                    {
                        "extracted_cv_text": cv_text,
                        "profile": asdict(profile),
                        "diagnostics": diagnostics,
                        "matches": [
                            {
                                "offer": asdict(m.offer),
                                "score_ats": m.score_ats,
                                "eligible": m.eligible,
                                "motif_exclusion": m.motif_exclusion,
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

            if route == "/api/tailor-application":
                offers = _safe_load_offers(data_dir)
                if not offers:
                    self._send_json({"error": "Aucune offre chargée dans data/offres_unifiees.json."}, HTTPStatus.BAD_REQUEST)
                    return
                try:
                    cv_text = _extract_cv_from_body(body)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                if not cv_text.strip():
                    self._send_json({"error": "Fournissez d'abord votre CV (.pdf, .docx ou texte)."}, HTTPStatus.BAD_REQUEST)
                    return
                offer_id = str(body.get("offer_id") or "")
                letter_text = str(body.get("letter_text") or "")
                target_offer = _resolve_target_offer(offers, offer_id, cv_text)
                profile = build_candidate_profile_from_text(cv_text)
                m_res = match_cv_with_offer(profile, target_offer)
                cv_plan = build_tailored_cv_plan(profile, target_offer, m_res)
                tailored_letter = generate_tailored_cover_letter(cv_text, target_offer, existing_letter_text=letter_text or None)
                audit_report = (
                    format_cover_letter_audit_report(tailored_letter.audit_avant)
                    if tailored_letter.audit_avant is not None
                    else ""
                )
                self._send_json(
                    {
                        "extracted_cv_text": cv_text,
                        "offer": asdict(target_offer),
                        "match": {
                            "score_ats": m_res.score_ats,
                            "competences_communes": m_res.competences_communes,
                            "competences_manquantes": m_res.competences_manquantes,
                            "raisons_score": m_res.raisons_score,
                            "suggestions_adaptation_cv": m_res.suggestions_adaptation_cv,
                        },
                        "cv_plan": asdict(cv_plan),
                        "tailored_letter": asdict(tailored_letter),
                        "formatted_letter_audit": audit_report,
                    }
                )
                return

            if route == "/api/letter-audit":
                offers = _safe_load_offers(data_dir)
                if not offers:
                    self._send_json({"error": "Aucune offre chargée dans data/offres_unifiees.json."}, HTTPStatus.BAD_REQUEST)
                    return
                letter_text = str(body.get("letter_text") or "")
                if not letter_text.strip():
                    self._send_json({"error": "Le texte de la lettre est vide."}, HTTPStatus.BAD_REQUEST)
                    return
                target_id = str(body.get("offer_id") or "")
                cv_text = str(body.get("cv_text") or "")
                target_offer = _resolve_target_offer(offers, target_id, cv_text)
                audit = audit_cover_letter(letter_text, target_offer, cv_text=cv_text or None)
                self._send_json(
                    {
                        "audit": asdict(audit),
                        "formatted_report": format_cover_letter_audit_report(audit),
                    }
                )
                return

            if route == "/api/consolidate":
                if not self._ensure_no_active_collection():
                    return
                rep = consolidate_data_directory(data_dir, record_history=False)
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
                if not self._ensure_no_active_collection():
                    return
                st = clean_cache(cache_dir=cache_dir, data_dir=data_dir)
                corrupt_count = int(st.get("corrompues", 0) or 0)
                corrupt_note = f", {corrupt_count} corrompue(s)" if corrupt_count else ""
                self._send_json(
                    {
                        "ok": True,
                        "stats": st,
                        "message": (
                            f"Nettoyage du cache terminé : {st['pages_supprimees']} page(s) supprimée(s) "
                            f"({st['disparues']} disparue(s), {st['expirees']} expirée(s){corrupt_note}), "
                            f"{st['mo_liberes']:.2f} Mo libérés."
                        ),
                    }
                )
                return

            if route == "/api/purge":
                if not self._ensure_no_active_collection():
                    return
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

                def _append_log(msg: str) -> None:
                    with collect_lock:
                        collect_state["logs"] = str(collect_state["logs"]) + msg + "\n"

                def _worker() -> None:
                    try:
                        rep = run_autonomous_full_collection(
                            data_dir=data_dir,
                            cache_dir=cache_dir,
                            guichet_pages=5,
                            delay=1.5,
                            use_cache=use_cache,
                            log_callback=_append_log,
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
                        collect_state["logs"] = str(collect_state["logs"]) + f"\n{status_msg}\n"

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
    norm_host = _extract_hostname_from_netloc(host)
    if norm_host not in ("127.0.0.1", "localhost", "::1"):
        print(
            f"[AVERTISSEMENT SÉCURITÉ] Le serveur écoute sur '{host}' (hors loopback). "
            "N'exposez pas cette interface locale sur un réseau public non fiable."
        )
    handler = create_web_handler(
        data_dir=data_dir,
        cache_dir=cache_dir,
        project_dir=project_dir,
        allowed_hosts={norm_host} if norm_host else None,
    )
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
    parser = argparse.ArgumentParser(description="JobTailor — Explorateur d'offres TI & Assistant de candidature")
    parser.add_argument("--host", default="127.0.0.1", help="Adresse d'écoute (défaut: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Port HTTP local (défaut: 8000)")
    parser.add_argument("--no-open", action="store_true", help="Ne pas ouvrir automatiquement le navigateur")
    args = parser.parse_args()
    run_web_server(host=args.host, port=args.port, open_browser=not args.no_open)


if __name__ == "__main__":
    main()

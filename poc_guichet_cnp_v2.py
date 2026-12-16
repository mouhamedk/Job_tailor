"""
poc_guichet_cnp_v2.py — Point d'entrée CLI unifié et façade de compatibilité.

Ce script coordonne les modules spécialisés du projet :
- `modele.py` : schéma `JobBankOffer` et dossiers `data/` / `cache/`.
- `cache_http.py` : cache disque 24 h, retries réseau et `--nettoyer-cache`.
- `enrichissement.py` : 14 codes CNP TI, technos, stages, séniorité, salaires, 17 régions QC.
- `collecteurs/` : 5 sources (`guichet_emplois`, `talent`, `jobboom`, `jobillico`, `remotive`).
- `pipeline.py` : déduplication/fusion (`doublons`), nouveautés/disparues, CSV, `--purger`, `--verifier`.
- `assistant_et_interface.py` : filtres (`--filtrer`), CV/ATS (`--cv`), lettre (`--lettre`),
  format commun (`--format-commun`) et portail HTML statique (`--html`).
- `vue_web.py` : serveur HTTP local interactif (`--web`).

Tous les symboles publics restent réexportés ici pour préserver la compatibilité totale
avec les scripts existants et les tests unitaires hors ligne.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import time  # conservé pour compatibilité avec les tests patchant `poc_guichet_cnp_v2.time.sleep`
from typing import Optional

from cache_http import (
    AccessBlockedError,
    _cache_file_for_url,
    _is_offer_detail_url,
    check_robots_permission,
    clean_cache,
    from_cache_check,
    get_cached_or_fetch,
)
from collecteurs import (
    build_cnp_search_url,
    build_jobboom_listing_url,
    collect_guichet_paginated_offers,
    collect_jobboom_paginated_urls,
    fetch_remotive_canada_offers,
    is_recent_and_valid_offer,
    parse_job_detail_html,
    parse_jobboom_listing_html,
    parse_jobillico_listing_html,
    parse_json_ld_job_posting,
    parse_remotive_job_item,
    parse_search_results_html,
    parse_talent_job_detail_html,
    parse_talent_search_json_ld,
    split_recent_offers,
)
from enrichissement import (
    CNP_2021_TI_DICT,
    CNP_CODES_TI,
    MONTHS_FR_EN,
    NON_TI_TITLE_EXCLUSIONS,
    POSTAL_CODE_RE,
    QUEBEC_CITY_TO_REGION_FALLBACK,
    TECH_PATTERNS,
    TRACKING_PARAMS,
    UNICODE_ESCAPE_RE,
    _clean_text,
    _load_quebec_regions_index,
    _normalize_for_match,
    _parse_number_token,
    _strip_accents,
    clean_guichet_partner_boilerplate,
    classify_cnp_2021,
    compute_content_hash,
    compute_dec_relevance_score,
    detect_stage_status,
    detect_ti_domain,
    enrich_offer_metadata,
    extract_candidate_location,
    extract_education_level,
    extract_experience_and_seniority,
    extract_key_missions,
    extract_tech_skills,
    normalize_job_url,
    parse_iso_date,
    parse_min_experience_years,
    parse_salary_details,
    resolve_quebec_location,
)
from modele import (
    CACHE_DIR,
    DATA_DIR,
    DEFAULT_CACHE_TTL_SECONDS,
    DEFAULT_CRAWL_DELAY,
    GUICHET_BASE_URL,
    GUICHET_SEARCH_PATH,
    USER_AGENT,
    JobBankOffer,
)
from pipeline import (
    HISTORY_COLUMNS,
    LEGAL_SUFFIXES_RE,
    STAGE_PRIORITY,
    _count_filled_fields,
    _normalize_city_for_dedup,
    _normalize_company_for_dedup,
    _normalize_title_for_dedup,
    append_collection_history,
    build_collection_report,
    collect_all_sources,
    compare_with_previous_offers,
    consolidate_data_directory,
    export_offers_to_csv,
    format_changes_report,
    is_cross_source_duplicate,
    is_intra_source_duplicate,
    load_previous_unified_offers,
    merge_two_offers,
    purge_generated_outputs,
    run_autonomous_full_collection,
    save_unified_outputs,
    unify_and_deduplicate_offers,
    verify_generated_dataset,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Collecteur Multi-Sources Enrichi, Filtre Multicritère, Vue Web Interactive "
            "& Assistant de Candidature JobTailor (5 sites Québec/Canada - Livrable 3)"
        )
    )
    parser.add_argument("--limite-guichet", type=int, default=8, help="Offres Guichet-Emplois CNP à enrichir (défaut: 8)")
    parser.add_argument("--limite-autres", type=int, default=4, help="Offres par autre source à enrichir (défaut: 4)")
    parser.add_argument("--pages", type=int, default=1, help="Nombre de pages de résultats à parcourir sur Guichet-Emplois et Jobboom (défaut: 1)")
    parser.add_argument("--stages", action="store_true", help="Cibler uniquement ou en priorité les stages TI")
    parser.add_argument("--mot-cle", type=str, default=None, help="Mot-clé optionnel de collecte")
    parser.add_argument("--delai", type=float, default=2.0, help="Délai en secondes entre les nouvelles fiches HTTP (défaut: 2.0s)")
    parser.add_argument("--sans-cache", action="store_true", help="Désactiver le cache disque local 24 h")
    parser.add_argument("--collecte-complete", action="store_true", help="Lancer la collecte autonome complète sur les 5 sources vers data/*.json et .csv")
    parser.add_argument("--consolider-data", action="store_true", help="Unifier et dédupliquer hors ligne les 5 fichiers data/offres_*.json")

    parser.add_argument("--filtrer", action="store_true", help="Filtrer instantanément hors ligne le jeu d'offres (data/offres_unifiees.json)")
    parser.add_argument("--depuis", type=str, default=None, help="Fichier JSON d'offres à charger hors ligne (défaut: data/offres_unifiees.json)")
    parser.add_argument("--ville", type=str, default=None, help="Filtrer par ville (ex: Québec, Montréal, Lévis)")
    parser.add_argument("--region", type=str, default=None, help="Filtrer par région administrative du Québec (ex: Capitale-Nationale, Montréal)")
    parser.add_argument("--domaine", type=str, default=None, help="Filtrer par sous-domaine TI (tech_backend, tech_frontend, tech_support, devops_cloud, data_ia, cybersecurite)")
    parser.add_argument("--cnp", type=str, default=None, help="Filtrer par code CNP 2021 TI (ex: 21232, 22221, 21220)")
    parser.add_argument("--techno", type=str, default=None, help="Filtrer par technologie exigée (ex: Python, React, Docker, SQL)")
    parser.add_argument("--seniorite", type=str, default=None, help="Filtrer par séniorité (Étudiant / Stage, Junior / DEC, Intermédiaire, Senior)")
    parser.add_argument("--source", type=str, default=None, help="Filtrer par source (guichet-emplois, jobboom, talent-canada, jobillico, remotive)")
    parser.add_argument("--salaire-min", type=float, default=None, help="Filtrer par salaire minimum chiffré (ex: 25 pour 25$/h ou 65000 pour 65k$/an)")
    parser.add_argument("--unite-salaire", type=str, default=None, help="Unité salariale pour --salaire-min (heure ou annee)")
    parser.add_argument("--cv", type=str, default=None, help="Piste 4 (JobTailor) : Comparer un CV (.pdf, .txt, .md, .docx, .json) aux offres TI compatibles")
    parser.add_argument("--top", type=int, default=10, help="Nombre maximal d'offres compatibles à afficher pour --cv ou --filtrer (défaut: 10)")
    parser.add_argument("--sans-filtre-strict", action="store_true", help="Avec --cv, afficher aussi les offres incohérentes (expérience/diplôme/séniorité trop élevés) à titre exploratoire")
    parser.add_argument("--toutes-zones", action="store_true", help="Avec --cv, désactiver le filtrage géographique basé sur la ville détectée dans le CV")
    parser.add_argument("--lettre", type=str, default=None, help="Piste 4 (JobTailor) : Auditer/réviser une lettre de motivation (.pdf, .docx, .txt, .md) selon Vous/Moi/Nous")
    parser.add_argument("--id-offre", type=str, default=None, help="Identifiant de l'offre ciblée pour --cv / --lettre (ex: ge-50711091, tc-999)")
    parser.add_argument("--exporter-candidature", type=str, default=None, help="Dossier où enregistrer cv_adapte_<id>.md et lettre_<id>.txt")
    parser.add_argument("--html", action="store_true", help="Générer le portail Web interactif autonome data/portail_ti_jobtailor.html")
    parser.add_argument("--format-commun", action="store_true", help="Exporter data/offres_format_commun.json compatible avec le modèle JobOffer (18 champs)")
    parser.add_argument("--sortie", type=str, default="echantillon_v2.json", help="Fichier JSON de sortie")
    parser.add_argument("--purger", action="store_true", help="Supprimer d'abord TOUS les anciens résultats (data/*.json, .csv, .html) ET le cache HTTP cache/ avant de continuer")
    parser.add_argument("--garder-historique", action="store_true", help="Avec --purger, conserve data/historique-collectes.csv")
    parser.add_argument("--nouveautes", action="store_true", help="Afficher dans le terminal les offres nouvelles et disparues depuis la collecte précédente")
    parser.add_argument("--nettoyer-cache", action="store_true", help="Supprimer de cache/ les pages d'offres disparues et les pages expirées (> 24 h)")
    parser.add_argument("--verifier", action="store_true", help="Contrôler automatiquement les résultats générés (PASS/FAIL : 5 sources, 100 %% TI, 100 %% 2026, 0 doublon, format commun...)")
    parser.add_argument("--web", action="store_true", help="Démarrer le serveur Web local interactif pour tout tester dans le navigateur")
    parser.add_argument("--port", type=int, default=8000, help="Port du serveur Web local --web (défaut: 8000)")
    parser.add_argument("--no-open", action="store_true", help="Ne pas ouvrir automatiquement le navigateur avec --web")
    args = parser.parse_args()

    if args.web:
        from vue_web import run_web_server

        run_web_server(port=args.port, open_browser=not args.no_open)
        return

    if args.purger:
        removed = purge_generated_outputs(DATA_DIR, CACHE_DIR, purge_cache=True, keep_history=args.garder_historique)
        print("\n=== PURGE : anciens résultats supprimés ===")
        for r in removed:
            print(f"  - {r}")
        print(f"  => {len(removed)} élément(s) supprimé(s). Repart de zéro.")
        if not (args.collecte_complete or args.consolider_data):
            if args.verifier or args.html or args.format_commun or args.cv or args.lettre or args.filtrer or args.nouveautes:
                print("  ! Rien à analyser : ajoutez --collecte-complete pour refaire la collecte.")
            return

    if args.nettoyer_cache:
        stats_cache = clean_cache(CACHE_DIR, DATA_DIR)
        corrupt_cnt = int(stats_cache.get("corrompues", 0) or 0)
        corrupt_str = f", {corrupt_cnt} corrompue(s)" if corrupt_cnt else ""
        print(
            f"\n=== NETTOYAGE DU CACHE ===\n"
            f"  Pages supprimées : {stats_cache['pages_supprimees']} "
            f"({stats_cache['disparues']} disparue(s), {stats_cache['expirees']} expirée(s){corrupt_str})\n"
            f"  Espace libéré    : {stats_cache['mo_liberes']:.2f} Mo ({stats_cache['octets_liberes']} octets)"
        )
        if not (
            args.collecte_complete
            or args.consolider_data
            or args.nouveautes
            or args.verifier
            or args.html
            or args.format_commun
            or args.cv
            or args.lettre
            or args.filtrer
        ):
            return

    post_actions = bool(
        args.html or args.format_commun or args.cv or args.lettre or args.filtrer or args.verifier or args.nouveautes
    )

    if args.collecte_complete:
        report = run_autonomous_full_collection(
            data_dir=DATA_DIR,
            cache_dir=CACHE_DIR,
            guichet_pages=args.pages if args.pages != 1 else 5,
            delay=args.delai,
            use_cache=not args.sans_cache,
        )
        print(
            f"\nCollecte autonome complète terminée : {report['total_offres_unifiees_ti']} offres TI 2026 uniques "
            f"(descriptions complètes: {report['offres_avec_description_complete']}/{report['total_offres_unifiees_ti']}) "
            f"enregistrées sous data/"
        )
        if not post_actions:
            return

    if args.consolider_data:
        report = consolidate_data_directory(DATA_DIR, record_history=False)
        print(
            f"Consolidation hors ligne terminée : {report['total_offres_unifiees_ti']} offres TI 2026 uniques "
            f"(intra: {report['deduplication']['doublons_intra_fusionnes']}, "
            f"inter: {report['deduplication']['doublons_inter_fusionnes']}) dans data/offres_unifiees.json et .csv"
        )
        if not post_actions:
            return

    if args.nouveautes:
        print(format_changes_report(DATA_DIR))
        if not (args.html or args.format_commun or args.cv or args.lettre or args.filtrer or args.verifier):
            return

    has_filter_criteria = any(
        [
            args.filtrer,
            args.depuis is not None,
            args.ville is not None,
            args.region is not None,
            args.domaine is not None,
            args.cnp is not None,
            args.techno is not None,
            args.seniorite is not None,
            args.source is not None,
            args.salaire_min is not None,
        ]
    )
    offline_action = has_filter_criteria or bool(args.cv or args.lettre or args.html or args.format_commun)

    if offline_action:
        from assistant_et_interface import (
            audit_cover_letter,
            build_tailored_cv_plan,
            export_common_format_json,
            filter_offers,
            format_cover_letter_audit_report,
            format_cv_matching_report,
            format_filtered_offers_summary,
            format_tailored_cover_letter_report,
            format_tailored_cv_plan_report,
            generate_interactive_html_portal,
            generate_tailored_cover_letter,
            load_offers_from_json,
            match_cv_against_offers,
            match_cv_against_offers_detailed,
            read_cv_document,
        )

        source_json = Path(args.depuis) if args.depuis else (DATA_DIR / "offres_unifiees.json")
        if not source_json.is_absolute() and not source_json.exists():
            source_json = Path(__file__).parent / source_json
        offers = load_offers_from_json(source_json)

        filtered = filter_offers(
            offers,
            ville=args.ville,
            region=args.region,
            domaine=args.domaine,
            code_cnp=args.cnp,
            techno=args.techno,
            seniorite=args.seniorite,
            source=args.source,
            stages_only=args.stages,
            salaire_min=args.salaire_min,
            unite_salaire=args.unite_salaire,
            recent_only=True,
        )

        if has_filter_criteria and not args.cv:
            print(format_filtered_offers_summary(filtered, limit=max(10, args.top)))

        if args.format_commun:
            common_path = DATA_DIR / "offres_format_commun.json"
            export_common_format_json(filtered, common_path)
            print(f"\n✓ Export Format Commun (18 champs JobOffer) généré : {common_path} ({len(filtered)} offres)")

        if args.html:
            html_path = DATA_DIR / "portail_ti_jobtailor.html"
            generate_interactive_html_portal(filtered, html_path)
            print(f"\n✓ Portail Web interactif autonome généré : {html_path} ({len(filtered)} offres embarquées)")

        cv_text_loaded: Optional[str] = None
        cv_profile = None
        top_matched_offer: Optional[JobBankOffer] = None
        if args.cv:
            cv_path = Path(args.cv)
            if not cv_path.is_absolute() and not cv_path.exists():
                cv_path = Path(__file__).parent / cv_path
            cv_text_loaded = read_cv_document(cv_path)
            cv_profile, matches, cv_diag = match_cv_against_offers_detailed(
                cv_text_loaded,
                filtered,
                top_n=args.top,
                strict_eligibility=not args.sans_filtre_strict,
                region_filter=args.region,
                zone_mode="all" if args.toutes_zones else "auto",
                target_type="stages" if args.stages else "auto",
            )
            print(format_cv_matching_report(cv_profile, matches, diagnostics=cv_diag))
            if matches:
                top_matched_offer = matches[0].offer

        target_offer: Optional[JobBankOffer] = None
        if args.id_offre:
            target_id = args.id_offre.strip().lower()
            target_offer = next((o for o in filtered if o.id.lower() == target_id or o.source_id.lower() == target_id), None)
            if target_offer is None:
                target_offer = next((o for o in offers if o.id.lower() == target_id or o.source_id.lower() == target_id), None)
        if target_offer is None:
            target_offer = top_matched_offer or (filtered[0] if filtered else (offers[0] if offers else None))

        letter_text_loaded: Optional[str] = None
        if args.lettre:
            letter_path = Path(args.lettre)
            if not letter_path.is_absolute() and not letter_path.exists():
                letter_path = Path(__file__).parent / letter_path
            letter_text_loaded = read_cv_document(letter_path)
            if target_offer is not None:
                audit_res = audit_cover_letter(letter_text_loaded, target_offer, cv_text=cv_text_loaded)
                print(format_cover_letter_audit_report(audit_res))

        if cv_profile is not None and cv_text_loaded is not None and target_offer is not None:
            cv_plan = build_tailored_cv_plan(cv_profile, target_offer)
            print(format_tailored_cv_plan_report(cv_plan))
            tailored_letter = generate_tailored_cover_letter(cv_text_loaded, target_offer, existing_letter_text=letter_text_loaded)
            print(format_tailored_cover_letter_report(tailored_letter))
            if args.exporter_candidature:
                out_dir = Path(args.exporter_candidature)
                out_dir.mkdir(parents=True, exist_ok=True)
                safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", target_offer.id)
                (out_dir / f"cv_adapte_{safe_id}.md").write_text(cv_plan.cv_adapte_markdown + "\n", encoding="utf-8")
                (out_dir / f"lettre_{safe_id}.txt").write_text(tailored_letter.lettre_texte + "\n", encoding="utf-8")
                print(f"\n✓ Dossier candidature exporté dans : {out_dir} (cv_adapte_{safe_id}.md, lettre_{safe_id}.txt)")

    if args.verifier:
        checks, all_ok = verify_generated_dataset(DATA_DIR)
        print("\n=== VÉRIFICATION AUTOMATIQUE DES RÉSULTATS ===")
        for ok, label in checks:
            print(f"  [{'PASS' if ok else 'FAIL'}] {label}")
        print(f"  => {'TOUT EST OK' if all_ok else 'DES VÉRIFICATIONS ONT ÉCHOUÉ'} ({sum(1 for ok, _ in checks if ok)}/{len(checks)})")
        raise SystemExit(0 if all_ok else 1)

    if offline_action:
        return

    results = collect_all_sources(
        guichet_limit=args.limite_guichet,
        other_limit=args.limite_autres,
        student_only=args.stages,
        keyword=args.mot_cle,
        delay=args.delai,
        pages=args.pages,
        use_cache=not args.sans_cache,
    )

    out_path = Path(__file__).parent / args.sortie
    out_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nTerminé : {len(results)} offres multi-sources enrichies enregistrées dans {out_path.name}")


if __name__ == "__main__":
    main()

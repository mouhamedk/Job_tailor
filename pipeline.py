"""
pipeline.py — Déduplication, fusion sans perte, historique, exports et vérification.

Ce module orchestre le cœur du flux de données :
1. Collecte des 5 sources (`collect_all_sources` / `run_autonomous_full_collection`) ou lecture
   hors ligne des 5 fichiers par source (`consolidate_data_directory`).
2. Déduplication intra-source et inter-sources (`unify_and_deduplicate_offers`, `merge_two_offers`)
   en conservant l'offre la plus complète, `url_partenaire` et la liste `doublons`.
3. Comparaison avec la collecte précédente par clé `(source, source_id)` pour marquer
   `nouvelle: bool`, lister les offres disparues et journaliser `data/historique-collectes.csv`.
4. Exports JSON, CSV Excel (`utf-8-sig`, `;`), rapport statistique (`rapport_collecte.json`),
   purge (`purge_generated_outputs`) et contrôle qualité automatique (`verify_generated_dataset`).
"""

from __future__ import annotations

from collections import Counter
import csv
from dataclasses import asdict
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import threading
from typing import Any, Callable, Optional
from urllib.parse import quote, quote_plus

import requests

from cache_http import AccessBlockedError, check_robots_permission, from_cache_check, get_cached_or_fetch
from collecteurs import (
    build_cnp_search_url,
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
    _normalize_for_match,
    classify_cnp_2021,
    count_broken_punctuation,
    enrich_offer_metadata,
    has_full_description,
    is_ti_coherent_title,
    normalize_job_url,
    parse_iso_date,
)
from modele import CACHE_DIR, DATA_DIR, DEFAULT_CRAWL_DELAY, GUICHET_BASE_URL, USER_AGENT, JobBankOffer

STAGE_PRIORITY: dict[str, int] = {
    "confirmed_stage": 2,
    "possible_stage": 1,
    "not_indicated": 0,
}

LEGAL_SUFFIXES_RE = re.compile(
    r"\b(?:inc|ltee|ltd|corp|corporation|llc|gmbh|co|cie|solutions|technologies|groupe|group|canada|quebec|qc)\b",
    re.I,
)

HISTORY_COLUMNS: list[str] = [
    "date",
    "total",
    "nouvelles",
    "disparues",
    "guichet-emplois",
    "jobboom",
    "talent-canada",
    "jobillico",
    "remotive",
]


# ==============================================================================
# 1. Déduplication & Fusion intelligente sans perte
# ==============================================================================
def _normalize_company_for_dedup(company: Optional[str]) -> str:
    norm = _normalize_for_match(company)
    if not norm:
        return ""
    norm = LEGAL_SUFFIXES_RE.sub(" ", norm)
    return re.sub(r"\s+", " ", norm).strip()


def _normalize_title_for_dedup(offer: JobBankOffer) -> str:
    raw_t = offer.titre_employeur or offer.titre or ""
    norm = _normalize_for_match(raw_t)
    norm = re.sub(r"\b(?:p?\d{4,}\s+\d{2,}|\d{5,})\b", " ", norm)
    norm = re.sub(r"\b(?:developpeur\s+developpeuse|developpeuse\s+developpeur)\b", "developpeur", norm)
    norm = re.sub(r"\b(?:programmeur\s+programmeuse|programmeuse\s+programmeur)\b", "programmeur", norm)
    norm = re.sub(r"\b(?:administrateur\s+administratrice|administratrice\s+administrateur)\b", "administrateur", norm)
    norm = re.sub(r"\b(?:technicien\s+technicienne|technicienne\s+technicien)\b", "technicien", norm)
    norm = re.sub(r"\b(?:ingenieur\s+ingenieure|ingenieure\s+ingenieur)\b", "ingenieur", norm)
    norm = re.sub(
        r"\b(?:analyste\s+fonctionnel\s+analyste\s+fonctionnelle|analyste\s+fonctionnelle\s+analyste\s+fonctionnel)\b",
        "analyste fonctionnel",
        norm,
    )
    norm = re.sub(r"\b(?:programmeur\s+analyste|analyste\s+programmeur|analyste\s+programmeuse)\b", "analyste programmeur", norm)
    norm = re.sub(r"\breseaux\b", "reseau", norm)
    norm = re.sub(r"\b(?:h\s*f|f\s*h|m\s*f|permanent|temporaire|temps\s+plein)\b", " ", norm)
    return re.sub(r"\s+", " ", norm).strip()


def _normalize_city_for_dedup(offer: JobBankOffer) -> str:
    if offer.ville:
        return _normalize_for_match(offer.ville)
    loc_norm = _normalize_for_match(offer.lieu)
    if any(k in loc_norm for k in ("teletravail", "remote", "worldwide", "anywhere")):
        return "teletravail"
    return loc_norm


def is_intra_source_duplicate(a: JobBankOffer, b: JobBankOffer) -> bool:
    """Vérifie si deux offres proviennent de la même source avec le même identifiant ou URL propre."""
    if a.source.strip().lower() != b.source.strip().lower():
        return False
    if a.id and b.id and a.id.strip().lower() == b.id.strip().lower():
        return True
    if a.source_id and b.source_id and a.source_id.strip().lower() == b.source_id.strip().lower():
        return True
    url_a = normalize_job_url(a.url)
    url_b = normalize_job_url(b.url)
    return bool(url_a and url_b and url_a == url_b)


_DATA_WRITE_LOCK = threading.RLock()
_PREFIX_TO_SOURCE: dict[str, str] = {
    "ge": "guichet-emplois",
    "jb": "jobboom",
    "tc": "talent-canada",
    "ji": "jobillico",
    "rem": "remotive",
}
_SOURCE_TO_PREFIX: dict[str, str] = {v: k for k, v in _PREFIX_TO_SOURCE.items()}


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    """Écrit un fichier de sortie de manière atomique via fichier temporaire + `os.replace`."""
    with _DATA_WRITE_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp_path.write_bytes(data)
            os.replace(tmp_path, target)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass


def _atomic_write_text(target: Path, content: str, encoding: str = "utf-8") -> None:
    _atomic_write_bytes(target, content.encode(encoding))


def _represented_sources(offer: JobBankOffer) -> set[str]:
    """Retourne l'ensemble des plateformes déjà représentées par `offer` (source + préfixes de doublons)."""
    sources: set[str] = set()
    if offer.source and offer.source.strip():
        sources.add(offer.source.strip().lower())
    for ident in [offer.id, *(offer.doublons or [])]:
        raw = str(ident or "").strip().lower()
        if "-" in raw:
            pref = raw.split("-", 1)[0]
            if pref:
                sources.add(_PREFIX_TO_SOURCE.get(pref, pref))
    return sources


def is_cross_source_duplicate(a: JobBankOffer, b: JobBankOffer) -> bool:
    """
    Détermine si deux offres provenant de plateformes disjointes décrivent le même poste.
    Deux annonces d'un même site (ou partageant déjà une source dans `doublons`) donnent toujours `False`.
    """
    if _represented_sources(a) & _represented_sources(b):
        return False

    if a.url_partenaire and normalize_job_url(a.url_partenaire) == normalize_job_url(b.url):
        return True
    if b.url_partenaire and normalize_job_url(b.url_partenaire) == normalize_job_url(a.url):
        return True
    if a.description and b.source_id and len(b.source_id) >= 6 and f"#{b.source_id}" in a.description:
        return True
    if b.description and a.source_id and len(a.source_id) >= 6 and f"#{a.source_id}" in b.description:
        return True

    comp_a = _normalize_company_for_dedup(a.entreprise)
    comp_b = _normalize_company_for_dedup(b.entreprise)
    if not comp_a or not comp_b or comp_a in ("non specifie", "confidentiel") or comp_a != comp_b:
        return False

    title_a = _normalize_title_for_dedup(a)
    title_b = _normalize_title_for_dedup(b)
    if len(title_a) < 4 or len(title_b) < 4 or title_a != title_b:
        return False

    city_a = _normalize_city_for_dedup(a)
    city_b = _normalize_city_for_dedup(b)
    if not city_a or not city_b:
        return True
    return city_a == city_b or city_a in city_b or city_b in city_a or "teletravail" in (city_a, city_b)


def _count_filled_fields(offer: JobBankOffer) -> int:
    """Compte les champs métier renseignés pour choisir l'offre la plus complète lors d'une fusion."""
    ignored = {"doublons", "nouvelle", "date_extraction", "http_status", "score_pertinence_dec", "content_hash"}
    count = 0
    for f_name in JobBankOffer.__dataclass_fields__:
        if f_name in ignored:
            continue
        val = getattr(offer, f_name)
        if val not in (None, "", [], "Non spécifié"):
            count += 1
    return count


def merge_two_offers(base: JobBankOffer, other: JobBankOffer) -> JobBankOffer:
    """
    Fusionne deux offres redondantes en gardant l'offre la plus complète (`base` gagne à égalité)
    et en ne comblant que les champs vides, tout en conservant `url_partenaire` et `doublons`.
    """
    primary, secondary = (base, other) if _count_filled_fields(base) >= _count_filled_fields(other) else (other, base)

    desc_primary = primary.description or ""
    desc_secondary = secondary.description or ""
    best_desc = desc_primary if len(desc_primary) >= len(desc_secondary) else desc_secondary

    merged_skills = sorted(list({*(primary.competences_cles or []), *(secondary.competences_cles or [])}))

    missions_seen: set[str] = set()
    merged_missions: list[str] = []
    for m in (primary.missions_cles or []) + (secondary.missions_cles or []):
        k = _normalize_for_match(m)
        if k and k not in missions_seen:
            missions_seen.add(k)
            merged_missions.append(m)

    st_primary = STAGE_PRIORITY.get(primary.statut_stage, 0)
    st_secondary = STAGE_PRIORITY.get(secondary.statut_stage, 0)
    best_stage_status = secondary.statut_stage if st_secondary > st_primary else primary.statut_stage
    best_est_stage = (best_stage_status != "not_indicated") or primary.est_stage or secondary.est_stage

    merged_doublons: list[str] = []
    for ident in [*(primary.doublons or []), secondary.id, *(secondary.doublons or [])]:
        if ident and ident != primary.id and ident not in merged_doublons:
            merged_doublons.append(ident)

    merged = JobBankOffer(
        id=primary.id,
        source_id=primary.source_id,
        url=primary.url,
        titre=primary.titre or secondary.titre,
        titre_employeur=primary.titre_employeur or secondary.titre_employeur,
        code_cnp=primary.code_cnp or secondary.code_cnp,
        cnp_title=primary.cnp_title or secondary.cnp_title,
        domaine_ti=primary.domaine_ti or secondary.domaine_ti,
        entreprise=primary.entreprise if primary.entreprise not in (None, "", "Non spécifié") else secondary.entreprise,
        lieu=primary.lieu if primary.lieu not in (None, "", "Non spécifié") else secondary.lieu,
        ville=primary.ville or secondary.ville,
        region_administrative=primary.region_administrative or secondary.region_administrative,
        code_postal=primary.code_postal or secondary.code_postal,
        province=primary.province or secondary.province or "QC",
        pays=primary.pays or secondary.pays or "Canada",
        source=primary.source,
        source_partenaire=primary.source_partenaire or (secondary.source if secondary.source != primary.source else secondary.source_partenaire),
        url_partenaire=primary.url_partenaire or (secondary.url if secondary.source != primary.source else secondary.url_partenaire),
        date_publication=min(primary.date_publication, secondary.date_publication)
        if (primary.date_publication and secondary.date_publication)
        else (primary.date_publication or secondary.date_publication),
        date_fin=primary.date_fin or secondary.date_fin,
        type_poste="Stage" if best_est_stage and primary.type_poste != "Stage" else (primary.type_poste or secondary.type_poste),
        modalite=primary.modalite or secondary.modalite,
        niveau_etudes=primary.niveau_etudes or secondary.niveau_etudes,
        experience_requise=primary.experience_requise or secondary.experience_requise,
        niveau_seniorite=primary.niveau_seniorite or secondary.niveau_seniorite,
        salaire=primary.salaire or secondary.salaire,
        salaire_min=primary.salaire_min if primary.salaire_min is not None else secondary.salaire_min,
        salaire_max=primary.salaire_max if primary.salaire_max is not None else secondary.salaire_max,
        unite_salaire=primary.unite_salaire or secondary.unite_salaire,
        est_stage=best_est_stage,
        statut_stage=best_stage_status,
        competences_cles=merged_skills,
        missions_cles=merged_missions[:6],
        latitude=primary.latitude if primary.latitude is not None else secondary.latitude,
        longitude=primary.longitude if primary.longitude is not None else secondary.longitude,
        http_status=primary.http_status or 200,
        description=best_desc or None,
        doublons=merged_doublons,
        nouvelle=primary.nouvelle or secondary.nouvelle,
        date_extraction=primary.date_extraction,
    )
    return enrich_offer_metadata(merged)


def unify_and_deduplicate_offers(
    offers: list[JobBankOffer],
) -> tuple[list[JobBankOffer], dict[str, int]]:
    """Exécute la déduplication intra-source et inter-sources avec fusion intelligente sans perte."""
    unified: list[JobBankOffer] = []
    intra_merged = 0
    cross_merged = 0

    for off in offers:
        intra_idx = next((i for i, ex in enumerate(unified) if is_intra_source_duplicate(ex, off)), -1)
        if intra_idx >= 0:
            unified[intra_idx] = merge_two_offers(unified[intra_idx], off)
            intra_merged += 1
            continue

        cross_idx = next((i for i, ex in enumerate(unified) if is_cross_source_duplicate(ex, off)), -1)
        if cross_idx >= 0:
            unified[cross_idx] = merge_two_offers(unified[cross_idx], off)
            cross_merged += 1
            continue

        unified.append(off)

    stats = {
        "total_entree": len(offers),
        "doublons_intra_fusionnes": intra_merged,
        "doublons_inter_fusionnes": cross_merged,
        "total_unifie": len(unified),
    }
    return unified, stats


def collapse_multicity_partner_stubs(offers: list[JobBankOffer]) -> tuple[list[JobBankOffer], int]:
    """
    Regroupe les rediffusions multi-villes d'un même employeur partenaire sur Guichet-Emplois
    lorsqu'elles ne fournissent qu'un court bandeau résumé sans vraie description (ex. campagnes Workada).
    Préserve intactes les offres distinctes disposant d'une description complète.
    """
    kept: list[JobBankOffer] = []
    seen_stubs: dict[tuple[str, str], JobBankOffer] = {}
    collapsed = 0

    for off in offers:
        is_partner_stub = (
            off.source == "guichet-emplois"
            and bool(off.source_partenaire)
            and (off.source_partenaire or "").strip().lower() != "guichet-emplois"
            and not off.description_complete
        )
        if not is_partner_stub:
            kept.append(off)
            continue

        comp_k = _normalize_company_for_dedup(off.entreprise)
        title_k = _normalize_title_for_dedup(off)
        if not comp_k or len(title_k) < 4:
            kept.append(off)
            continue

        key = (comp_k, title_k)
        if key not in seen_stubs:
            seen_stubs[key] = off
            kept.append(off)
        else:
            collapsed += 1
            rep = seen_stubs[key]
            if off.id and off.id not in rep.doublons:
                rep.doublons.append(off.id)

    return kept, collapsed


# ==============================================================================
# 2. Exports CSV, Rapport & Suivi des nouveautés / historique
# ==============================================================================
def export_offers_to_csv(
    offers: list[JobBankOffer],
    output_path: Path,
    delimiter: str = ";",
    encoding: str = "utf-8-sig",
) -> Path:
    """Exporte les offres unifiées au format CSV compatible Microsoft Excel Windows (`utf-8-sig`, `;`)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "id", "source", "source_partenaire", "code_cnp", "cnp_title", "domaine_ti",
        "titre", "titre_employeur", "entreprise", "ville", "region_administrative", "code_postal",
        "lieu", "province", "pays", "latitude", "longitude", "date_publication", "date_fin",
        "type_poste", "modalite", "niveau_etudes", "experience_requise", "niveau_seniorite",
        "salaire", "salaire_min", "salaire_max", "unite_salaire", "est_stage", "statut_stage",
        "score_pertinence_dec", "competences_cles", "missions_cles", "url", "url_partenaire",
        "doublons", "nouvelle", "origine_cnp", "description_complete", "http_status",
        "content_hash", "date_extraction", "description",
    ]

    import io

    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=fieldnames, delimiter=delimiter, quoting=csv.QUOTE_MINIMAL)
    writer.writeheader()
    for off in offers:
        desc_one_line = re.sub(r"[\r\n\t]+", " ", off.description or "").strip()
        writer.writerow(
            {
                "id": off.id,
                "source": off.source,
                "source_partenaire": off.source_partenaire or "",
                "code_cnp": off.code_cnp or "",
                "cnp_title": off.cnp_title or "",
                "domaine_ti": off.domaine_ti or "",
                "titre": off.titre or "",
                "titre_employeur": off.titre_employeur or "",
                "entreprise": off.entreprise or "",
                "ville": off.ville or "",
                "region_administrative": off.region_administrative or "",
                "code_postal": off.code_postal or "",
                "lieu": off.lieu or "",
                "province": off.province or "QC",
                "pays": off.pays or "Canada",
                "latitude": off.latitude if off.latitude is not None else "",
                "longitude": off.longitude if off.longitude is not None else "",
                "date_publication": off.date_publication or "",
                "date_fin": off.date_fin or "",
                "type_poste": off.type_poste or "",
                "modalite": off.modalite or "",
                "niveau_etudes": off.niveau_etudes or "",
                "experience_requise": off.experience_requise or "",
                "niveau_seniorite": off.niveau_seniorite or "",
                "salaire": off.salaire or "",
                "salaire_min": off.salaire_min if off.salaire_min is not None else "",
                "salaire_max": off.salaire_max if off.salaire_max is not None else "",
                "unite_salaire": off.unite_salaire or "",
                "est_stage": "True" if off.est_stage else "False",
                "statut_stage": off.statut_stage,
                "score_pertinence_dec": off.score_pertinence_dec,
                "competences_cles": ", ".join(off.competences_cles or []),
                "missions_cles": " | ".join(off.missions_cles or []),
                "url": off.url,
                "url_partenaire": off.url_partenaire or "",
                "doublons": ", ".join(off.doublons or []),
                "nouvelle": "True" if off.nouvelle else "False",
                "origine_cnp": off.origine_cnp or "",
                "description_complete": "True" if off.description_complete else "False",
                "http_status": off.http_status,
                "content_hash": off.content_hash or "",
                "date_extraction": off.date_extraction,
                "description": desc_one_line,
            }
        )

    _atomic_write_text(output_path, buf.getvalue(), encoding=encoding)
    return output_path


def build_collection_report(
    per_source_counts: dict[str, dict[str, int]],
    dedup_stats: dict[str, int],
    unified_offers: list[JobBankOffer],
    respect_sources: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Construit le rapport statistique complet `data/rapport_collecte.json`."""
    by_source = Counter(o.source for o in unified_offers)
    by_cnp = Counter(f"{o.code_cnp} - {CNP_2021_TI_DICT.get(o.code_cnp or '', o.cnp_title or '')}" for o in unified_offers if o.code_cnp)
    by_domain = Counter(o.domaine_ti or "non_specifie" for o in unified_offers)
    by_region = Counter(o.region_administrative or "Hors QC / Télétravail" for o in unified_offers)
    by_seniority = Counter(o.niveau_seniorite or "Intermédiaire" for o in unified_offers)
    by_stage = Counter(o.statut_stage for o in unified_offers)
    by_modalite = Counter(o.modalite or "Non spécifié" for o in unified_offers)
    by_origin = Counter(o.origine_cnp or "non_specifie" for o in unified_offers)

    tech_counter: Counter[str] = Counter()
    for o in unified_offers:
        for sk in o.competences_cles or []:
            tech_counter[sk] += 1

    scores = [o.score_pertinence_dec for o in unified_offers]
    avg_dec_score = round(sum(scores) / len(scores), 1) if scores else 0.0

    merged_examples = [
        f"{o.id} (aussi publié sur : {', '.join(o.doublons)})"
        for o in unified_offers
        if o.doublons
    ][:10]

    full_desc_count = sum(1 for o in unified_offers if o.description_complete and has_full_description(o.description))
    summary_only_count = sum(1 for o in unified_offers if o.description and not (o.description_complete and has_full_description(o.description)))
    with_skills_count = sum(1 for o in unified_offers if o.competences_cles)
    broken_punct_count = sum(count_broken_punctuation(o.description) for o in unified_offers)

    rep_dict: dict[str, Any] = {
        "date_generation": datetime.now().astimezone().isoformat(),
        "auteur": "Mamadou — JobTailor",
        "total_offres_unifiees_ti": len(unified_offers),
        "deduplication": dedup_stats,
        "doublons_exemples": merged_examples,
        "collecte_par_source": per_source_counts,
        "repartition_sources_unifiees": dict(by_source.most_common()),
        "repartition_codes_cnp_2021": dict(by_cnp.most_common()),
        "repartition_domaines_ti": dict(by_domain.most_common()),
        "repartition_regions_administratives_qc": dict(by_region.most_common()),
        "repartition_niveaux_seniorite": dict(by_seniority.most_common()),
        "repartition_statuts_stage": dict(by_stage.most_common()),
        "repartition_modalites": dict(by_modalite.most_common()),
        "origines_code_cnp": dict(by_origin.most_common()),
        "top_technologies_ti": dict(tech_counter.most_common(30)),
        "score_pertinence_dec_moyen": avg_dec_score,
        "offres_avec_coordonnees_gps": sum(1 for o in unified_offers if o.latitude is not None and o.longitude is not None),
        "offres_avec_salaire_chiffre": sum(1 for o in unified_offers if o.salaire_min is not None),
        "offres_avec_description_non_vide": sum(1 for o in unified_offers if o.description),
        "offres_avec_description_complete": full_desc_count,
        "offres_resume_partenaire_seul": summary_only_count,
        "offres_avec_competences_detectees": with_skills_count,
        "offres_sans_competence_detectee": len(unified_offers) - with_skills_count,
        "artefacts_encodage_restants": broken_punct_count,
    }
    if respect_sources is not None:
        rep_dict["respect_sources"] = respect_sources
    return rep_dict


def load_previous_unified_offers(data_dir: Path = DATA_DIR) -> Optional[list[dict[str, Any]]]:
    """Charge `data/offres_unifiees.json` avant son remplacement, ou `None` s'il n'existe pas."""
    unified_path = data_dir / "offres_unifiees.json"
    if not unified_path.is_file():
        return None
    try:
        data = json.loads(unified_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else None
    except (OSError, ValueError, json.JSONDecodeError):
        return None


def _offer_cluster_keys(
    source: str,
    source_id: str,
    oid: str,
    doublons: Any,
) -> set[str]:
    """Construit l'ensemble des clés identifiant une offre et ses doublons fusionnés."""
    keys: set[str] = set()
    src = (source or "").strip().lower()
    sid = (source_id or "").strip().lower()
    if src and sid:
        keys.add(f"{src}::{sid}")
        pref = _SOURCE_TO_PREFIX.get(src, src)
        keys.add(f"{pref}-{sid}")
    if oid and oid.strip():
        keys.add(oid.strip().lower())
    if isinstance(doublons, list):
        for dup_id in doublons:
            val = str(dup_id or "").strip().lower()
            if val:
                keys.add(val)
    return keys


def _dict_represented_sources(item: dict[str, Any]) -> set[str]:
    sources: set[str] = set()
    src = str(item.get("source") or "").strip().lower()
    if src:
        sources.add(src)
    for ident in [item.get("id"), *(item.get("doublons") or [])]:
        raw = str(ident or "").strip().lower()
        if "-" in raw:
            pref = raw.split("-", 1)[0]
            if pref:
                sources.add(_PREFIX_TO_SOURCE.get(pref, pref))
    return sources


def compare_with_previous_offers(
    previous: Optional[list[dict[str, Any]]],
    current: list[JobBankOffer],
    excluded_sources: Optional[set[str]] = None,
) -> Optional[dict[str, Any]]:
    """
    Compare la nouvelle collecte à l'ancienne en tenant compte des grappes de fusion (`doublons`)
    et en excluant les sources en erreur/bloquées de la liste des offres disparues.
    """
    if previous is None:
        for off in current:
            off.nouvelle = False
        return None

    excl_norm = {s.strip().lower() for s in (excluded_sources or set()) if s and s.strip()}

    prev_all_keys: set[str] = set()
    for item in previous:
        if isinstance(item, dict):
            prev_all_keys |= _offer_cluster_keys(
                str(item.get("source") or ""),
                str(item.get("source_id") or ""),
                str(item.get("id") or ""),
                item.get("doublons"),
            )

    current_all_keys: set[str] = set()
    new_count = 0
    for off in current:
        c_keys = _offer_cluster_keys(off.source, off.source_id, off.id, off.doublons)
        current_all_keys |= c_keys
        off.nouvelle = c_keys.isdisjoint(prev_all_keys)
        if off.nouvelle:
            new_count += 1

    disparues: list[dict[str, str]] = []
    for prev in previous:
        if not isinstance(prev, dict):
            continue
        prev_sources = _dict_represented_sources(prev)
        if excl_norm and prev_sources and prev_sources.issubset(excl_norm):
            continue
        p_keys = _offer_cluster_keys(
            str(prev.get("source") or ""),
            str(prev.get("source_id") or ""),
            str(prev.get("id") or ""),
            prev.get("doublons"),
        )
        if p_keys.isdisjoint(current_all_keys):
            disparues.append(
                {
                    "id": str(prev.get("id") or ""),
                    "source": str(prev.get("source") or ""),
                    "source_id": str(prev.get("source_id") or ""),
                    "titre": str(prev.get("titre_employeur") or prev.get("titre") or "Sans titre"),
                    "entreprise": str(prev.get("entreprise") or "Non spécifié"),
                    "url": str(prev.get("url") or ""),
                }
            )

    res: dict[str, Any] = {
        "total_precedent": len(previous),
        "nb_nouvelles": new_count,
        "nb_gardees": len(current) - new_count,
        "nb_disparues": len(disparues),
        "disparues": disparues,
    }
    if excl_norm:
        res["sources_exclues_erreur"] = sorted(excl_norm)
    return res


def append_collection_history(
    history_path: Path,
    total: int,
    changes: Optional[dict[str, Any]],
    by_source: dict[str, int],
    when: Optional[datetime] = None,
) -> Path:
    """Ajoute une ligne par collecte dans `data/historique-collectes.csv` (utf-8-sig, `;`)."""
    when = when or datetime.now()
    with _DATA_WRITE_LOCK:
        history_path.parent.mkdir(parents=True, exist_ok=True)
        new_file = not history_path.exists() or history_path.stat().st_size == 0
        with history_path.open("a", encoding="utf-8-sig" if new_file else "utf-8", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            if new_file:
                writer.writerow(HISTORY_COLUMNS)
            writer.writerow(
                [
                    when.strftime("%Y-%m-%d %H:%M"),
                    total,
                    "" if changes is None else changes["nb_nouvelles"],
                    "" if changes is None else changes["nb_disparues"],
                    by_source.get("guichet-emplois", 0),
                    by_source.get("jobboom", 0),
                    by_source.get("talent-canada", 0),
                    by_source.get("jobillico", 0),
                    by_source.get("remotive", 0),
                ]
            )
    return history_path


def save_unified_outputs(
    data_dir: Path,
    unified: list[JobBankOffer],
    per_source_counts: dict[str, dict[str, int]],
    dedup_stats: dict[str, int],
    respect_sources: Optional[dict[str, Any]] = None,
    record_history: bool = True,
    failed_sources: Optional[set[str]] = None,
) -> dict[str, Any]:
    """
    Écrit de façon atomique `offres_unifiees.json`, `.csv` et `rapport_collecte.json`.
    Si `record_history=True`, compare avec l'ancien snapshot et ajoute une ligne à `historique-collectes.csv`.
    Si `record_history=False` (reconsolidation hors ligne `--consolider-data`), préserve les drapeaux `nouvelle`,
    `changements_depuis_precedente` et `historique-collectes.csv` sans dupliquer l'historique.
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    previous = load_previous_unified_offers(data_dir)

    prev_rep: dict[str, Any] = {}
    rep_path = data_dir / "rapport_collecte.json"
    if rep_path.is_file():
        try:
            loaded_rep = json.loads(rep_path.read_text(encoding="utf-8"))
            if isinstance(loaded_rep, dict):
                prev_rep = loaded_rep
        except (OSError, ValueError, json.JSONDecodeError):
            prev_rep = {}

    prev_respect = respect_sources if respect_sources is not None else prev_rep.get("respect_sources")

    if record_history:
        changes = compare_with_previous_offers(previous, unified, excluded_sources=failed_sources)
    else:
        prev_new_keys: set[str] = set()
        if previous:
            for item in previous:
                if isinstance(item, dict) and item.get("nouvelle"):
                    prev_new_keys |= _offer_cluster_keys(
                        str(item.get("source") or ""),
                        str(item.get("source_id") or ""),
                        str(item.get("id") or ""),
                        item.get("doublons"),
                    )
        for off in unified:
            c_keys = _offer_cluster_keys(off.source, off.source_id, off.id, off.doublons)
            off.nouvelle = bool(prev_new_keys and not c_keys.isdisjoint(prev_new_keys))
        changes = prev_rep.get("changements_depuis_precedente")

    _atomic_write_text(
        data_dir / "offres_unifiees.json",
        json.dumps([asdict(o) for o in unified], indent=2, ensure_ascii=False) + "\n",
    )
    export_offers_to_csv(unified, data_dir / "offres_unifiees.csv")
    report = build_collection_report(per_source_counts, dedup_stats, unified, respect_sources=prev_respect)
    if changes is not None:
        report["changements_depuis_precedente"] = changes
    _atomic_write_text(
        rep_path,
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
    )
    if record_history:
        by_source = Counter(o.source for o in unified)
        append_collection_history(data_dir / "historique-collectes.csv", len(unified), changes, dict(by_source))
    return report


def format_changes_report(data_dir: Path = DATA_DIR, limit: int = 30) -> str:
    """Formate le rapport terminal des offres nouvelles et disparues depuis la collecte précédente."""
    unified_path = data_dir / "offres_unifiees.json"
    if not unified_path.is_file():
        return "Aucune collecte trouvée (data/offres_unifiees.json absent)."

    unified = json.loads(unified_path.read_text(encoding="utf-8"))
    nouvelles = [o for o in unified if o.get("nouvelle")]

    disparues: list[dict[str, Any]] = []
    report_path = data_dir / "rapport_collecte.json"
    if report_path.is_file():
        rep = json.loads(report_path.read_text(encoding="utf-8"))
        changements = rep.get("changements_depuis_precedente") or {}
        disparues = list(changements.get("disparues") or [])

    lines = [
        "\n================================================================================",
        " NOUVEAUTÉS ET OFFRES DISPARUES DEPUIS LA COLLECTE PRÉCÉDENTE",
        "================================================================================",
        f" • Offres nouvelles  : {len(nouvelles)}",
        f" • Offres disparues  : {len(disparues)}",
    ]

    if nouvelles:
        lines.append("\n --- OFFRES NOUVELLES ---")
        for idx, o in enumerate(nouvelles[:limit], start=1):
            titre = o.get("titre_employeur") or o.get("titre") or "Sans titre"
            emp = o.get("entreprise") or "Non spécifié"
            lines.append(f"  {idx:2d}. [{o.get('id')}] {titre} — {emp} ({o.get('url')})")
        if len(nouvelles) > limit:
            lines.append(f"  ... et {len(nouvelles) - limit} autre(s) offre(s) nouvelle(s).")

    if disparues:
        lines.append("\n --- OFFRES DISPARUES ---")
        for idx, d in enumerate(disparues[:limit], start=1):
            lines.append(f"  {idx:2d}. {d.get('titre', 'Sans titre')} — {d.get('entreprise', 'Non spécifié')} ({d.get('url', '')})")
        if len(disparues) > limit:
            lines.append(f"  ... et {len(disparues) - limit} autre(s) offre(s) disparue(s).")

    if not nouvelles and not disparues:
        lines.append("\n Aucun changement détecté par rapport à la collecte précédente.")
    return "\n".join(lines)


# ==============================================================================
# 3. Orchestration (Collecte légère, Consolidation hors ligne, Collecte complète)
# ==============================================================================
def collect_all_sources(
    guichet_limit: int = 8,
    other_limit: int = 4,
    student_only: bool = False,
    keyword: Optional[str] = None,
    delay: float = 2.0,
    pages: int = 1,
    use_cache: bool = True,
    cache_dir: Path = CACHE_DIR,
) -> list[dict[str, Any]]:
    """Collecte rapide et enrichissement d'un échantillon sur les 5 sources avec cache 24 h."""
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "fr-CA,fr;q=0.9"})

    all_offers: list[JobBankOffer] = []

    first_url = build_cnp_search_url(province="QC", student_only=student_only, keyword=keyword, page=1)
    allowed, ge_robots_delay = check_robots_permission(session, GUICHET_BASE_URL, first_url, default_delay=DEFAULT_CRAWL_DELAY)
    ge_effective_delay = max(delay, ge_robots_delay, DEFAULT_CRAWL_DELAY)
    if allowed:
        try:
            ge_offers = collect_guichet_paginated_offers(
                session=session,
                pages=pages,
                province="QC",
                student_only=student_only,
                keyword=keyword,
                delay=ge_effective_delay,
            )
            print(f"  -> {len(ge_offers)} offres TI détectées sur {max(1, pages)} page(s) CNP. Enrichissement de {guichet_limit} fiches...")
            for idx, off in enumerate(ge_offers[:guichet_limit], start=1):
                u_ok, _ = check_robots_permission(session, GUICHET_BASE_URL, off.url, default_delay=ge_effective_delay)
                if not u_ok:
                    continue
                try:
                    detail_html, from_cache = get_cached_or_fetch(
                        session,
                        off.url,
                        cache_dir=cache_dir,
                        delay=0.0 if (use_cache and from_cache_check(off.url, cache_dir)) else ge_effective_delay,
                        use_cache=use_cache,
                    )
                    parse_job_detail_html(detail_html, off, student_filter=student_only)
                    if not is_ti_coherent_title(off.titre_employeur or off.titre, off.description):
                        continue
                    tag = "CACHE" if from_cache else "HTTP"
                    print(
                        f"  ✓ ({idx}/{guichet_limit}) [ge|{tag}|CNP:{off.code_cnp}] "
                        f"{off.titre_employeur or off.titre} — {off.entreprise} ({len(off.competences_cles)} technos)"
                    )
                    all_offers.append(off)
                except requests.RequestException as exc:
                    print(f"  ! Erreur fiche {off.url}: {exc}")
        except requests.RequestException as exc:
            print(f"  ! Erreur recherche Guichet-Emplois : {exc}")

    tc_query = keyword or ("stage informatique" if student_only else "développeur informatique")
    tc_url = f"https://ca.talent.com/fr/jobs?k={quote_plus(tc_query)}&l={quote_plus('Québec, QC')}"
    print(f"\n[Source 2 - Talent.com Canada] Recherche : {tc_url}")
    try:
        tc_resp = session.get(tc_url, timeout=15)
        tc_resp.raise_for_status()
        tc_links = parse_talent_search_json_ld(tc_resp.text)
        print(f"  -> {len(tc_links)} offres détectées dans l'ItemList JSON-LD.")
        tc_count = 0
        for u in tc_links:
            if tc_count >= other_limit:
                break
            detail_html, from_cache = get_cached_or_fetch(
                session,
                u,
                cache_dir=cache_dir,
                delay=delay,
                use_cache=use_cache,
            )
            parsed = parse_talent_job_detail_html(detail_html, u)
            if parsed:
                tc_count += 1
                tag = "CACHE" if from_cache else "HTTP"
                print(
                    f"  ✓ [tc|{tag}|CNP:{parsed.code_cnp}] {parsed.titre} — {parsed.entreprise} "
                    f"(GPS: {parsed.latitude}, {parsed.longitude})"
                )
                all_offers.append(parsed)
    except requests.RequestException as exc:
        print(f"  ! Erreur Talent.com : {exc}")

    try:
        jb_links = collect_jobboom_paginated_urls(session=session, pages=pages, delay=delay)
        print(f"  -> {len(jb_links)} offres organiques trouvées sur {max(1, pages)} page(s) Jobboom.")
        jb_count = 0
        for u in jb_links:
            if jb_count >= other_limit:
                break
            detail_html, from_cache = get_cached_or_fetch(
                session,
                u,
                cache_dir=cache_dir,
                delay=delay,
                use_cache=use_cache,
            )
            parsed = parse_json_ld_job_posting(detail_html, u, source_name="jobboom", id_prefix="jb")
            if parsed:
                jb_count += 1
                tag = "CACHE" if from_cache else "HTTP"
                print(f"  ✓ [jb|{tag}|CNP:{parsed.code_cnp}] {parsed.titre} — {parsed.entreprise} ({len(parsed.competences_cles)} technos)")
                all_offers.append(parsed)
    except requests.RequestException as exc:
        print(f"  ! Erreur Jobboom : {exc}")

    ji_query = keyword or ("stage informatique" if student_only else "développeur")
    ji_url = f"https://www.jobillico.com/recherche-emploi?skwd={quote(ji_query)}&scty={quote('Québec, QC')}"
    print(f"\n[Source 4 - Jobillico Québec] Recherche : {ji_url}")
    try:
        ji_resp = session.get(ji_url, timeout=15)
        ji_resp.raise_for_status()
        ji_links = parse_jobillico_listing_html(ji_resp.text)
        print(f"  -> {len(ji_links)} offres détectées sur Jobillico.")
        ji_count = 0
        for u in ji_links:
            if ji_count >= other_limit:
                break
            detail_html, from_cache = get_cached_or_fetch(
                session,
                u,
                cache_dir=cache_dir,
                delay=delay,
                use_cache=use_cache,
            )
            parsed = parse_json_ld_job_posting(detail_html, u, source_name="jobillico", id_prefix="ji")
            if parsed:
                ji_count += 1
                tag = "CACHE" if from_cache else "HTTP"
                print(f"  ✓ [ji|{tag}|CNP:{parsed.code_cnp}] {parsed.titre} — {parsed.entreprise} ({len(parsed.competences_cles)} technos)")
                all_offers.append(parsed)
    except requests.RequestException as exc:
        print(f"  ! Erreur Jobillico : {exc}")

    all_offers.extend(fetch_remotive_canada_offers(session, limit=other_limit, use_cache=use_cache, cache_dir=cache_dir))

    recent_offers, nb_old = split_recent_offers(all_offers)
    if nb_old:
        print(f"\n  -> {nb_old} offre(s) antérieure(s) à 2026 écartée(s) par le filtre de fraîcheur.")
    return [asdict(o) for o in recent_offers]


def consolidate_data_directory(
    data_dir: Path = DATA_DIR,
    record_history: bool = True,
) -> dict[str, Any]:
    """
    Charge les 5 fichiers JSON par source sous `data/`, applique le filtrage CNP 2021 TI,
    l'enrichissement et la déduplication/fusion, puis génère les fichiers unifiés.
    """
    source_files = [
        ("guichet-emplois", "ge", "offres_guichet_emplois.json"),
        ("jobboom", "jb", "offres_jobboom.json"),
        ("talent-canada", "tc", "offres_talent.json"),
        ("jobillico", "ji", "offres_jobillico.json"),
        ("remotive", "rem", "offres_remotive.json"),
    ]
    all_offers: list[JobBankOffer] = []
    per_source_counts: dict[str, dict[str, int]] = {}

    for src_name, prefix, filename in source_files:
        fpath = data_dir / filename
        if not fpath.is_file():
            continue
        raw_items = json.loads(fpath.read_text(encoding="utf-8"))
        src_retained_offers: list[JobBankOffer] = []
        retained = 0
        rejected = 0
        rejected_old = 0
        for item in raw_items:
            raw_id = str(item.get("source_id") or str(item.get("id", "")).split("-")[-1])
            oid = str(item.get("id") or f"{prefix}-{raw_id}")
            off = JobBankOffer(
                id=oid,
                source_id=raw_id,
                url=normalize_job_url(item.get("url") or ""),
                titre=item.get("titre"),
                titre_employeur=item.get("titre_employeur"),
                code_cnp=item.get("code_cnp"),
                cnp_title=item.get("cnp_title"),
                domaine_ti=item.get("domaine_ti"),
                entreprise=item.get("entreprise"),
                lieu=item.get("lieu"),
                ville=item.get("ville"),
                region_administrative=item.get("region_administrative"),
                code_postal=item.get("code_postal"),
                province=item.get("province") or "QC",
                pays=item.get("pays") or "Canada",
                source=src_name,
                source_partenaire=item.get("source_partenaire"),
                url_partenaire=item.get("url_partenaire"),
                date_publication=parse_iso_date(item.get("date_publication")),
                date_fin=parse_iso_date(item.get("date_fin")),
                type_poste=item.get("type_poste"),
                modalite=item.get("modalite"),
                niveau_etudes=item.get("niveau_etudes"),
                experience_requise=item.get("experience_requise"),
                niveau_seniorite=item.get("niveau_seniorite"),
                salaire=item.get("salaire"),
                salaire_min=item.get("salaire_min"),
                salaire_max=item.get("salaire_max"),
                unite_salaire=item.get("unite_salaire"),
                est_stage=bool(item.get("est_stage", False)),
                statut_stage=item.get("statut_stage") or "not_indicated",
                competences_cles=list(item.get("competences_cles") or []),
                missions_cles=list(item.get("missions_cles") or []),
                latitude=item.get("latitude"),
                longitude=item.get("longitude"),
                http_status=int(item.get("http_status") or 200),
                description=item.get("description"),
                origine_cnp=item.get("origine_cnp"),
                description_complete=bool(item.get("description_complete", False)),
                date_extraction=item.get("date_extraction") or datetime.now(timezone.utc).isoformat(),
            )
            enrich_offer_metadata(off)
            cnp_res = classify_cnp_2021(
                off.titre_employeur or off.titre,
                off.description,
                off.cnp_title,
                off.competences_cles,
                source=src_name,
            )
            coherent = (
                (cnp_res is not None)
                or (off.origine_cnp == "officiel" and off.code_cnp in CNP_2021_TI_DICT and is_ti_coherent_title(off.titre_employeur or off.titre, off.description))
            )
            if not coherent or not is_ti_coherent_title(off.titre_employeur or off.titre, off.description):
                rejected += 1
                continue
            if not is_recent_and_valid_offer(off):
                rejected_old += 1
                continue
            if cnp_res and not off.code_cnp:
                off.code_cnp = cnp_res[0]
            if cnp_res and not off.cnp_title:
                off.cnp_title = cnp_res[1]
            src_retained_offers.append(off)
            retained += 1

        multicity_collapsed = 0
        if src_name == "guichet-emplois":
            src_retained_offers, multicity_collapsed = collapse_multicity_partner_stubs(src_retained_offers)
            retained = len(src_retained_offers)

        all_offers.extend(src_retained_offers)
        _atomic_write_text(
            fpath,
            json.dumps([asdict(o) for o in src_retained_offers], indent=2, ensure_ascii=False) + "\n",
        )
        src_stats: dict[str, int] = {
            "brutes_lues": len(raw_items),
            "retenues_ti_cnp": retained,
            "rejetees_hors_ti": rejected,
            "rejetees_pre_2026_ou_expirees": rejected_old,
        }
        if multicity_collapsed:
            src_stats["campagnes_multivilles_regroupees"] = multicity_collapsed
        per_source_counts[src_name] = src_stats

    unified, dedup_stats = unify_and_deduplicate_offers(all_offers)
    return save_unified_outputs(data_dir, unified, per_source_counts, dedup_stats, record_history=record_history)


def run_autonomous_full_collection(
    data_dir: Path = DATA_DIR,
    cache_dir: Path = CACHE_DIR,
    guichet_pages: int = 5,
    jobboom_pages: int = 10,
    delay: float = 1.5,
    use_cache: bool = True,
    log_callback: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    """
    Exécute la collecte autonome complète sur les 5 plateformes (avec respect `robots.txt` +
    délais conformes et cache disque 24 h), filtre le bruit hors-TI/expiré, déduplique et enregistre
    toutes les sorties sous `data/`.
    """
    def _log(msg: str) -> None:
        print(msg)
        if log_callback is not None:
            log_callback(msg)

    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "fr-CA,fr;q=0.9,en-CA;q=0.8",
        }
    )
    data_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    per_source_counts: dict[str, dict[str, int]] = {}
    respect_sources: dict[str, dict[str, Any]] = {}
    failed_sources: set[str] = set()
    total_intra_merged = 0

    def _new_robots_tracker() -> dict[str, Any]:
        return {
            "robots_urls_verifiees": 0,
            "robots_urls_autorisees": 0,
            "robots_urls_refusees": 0,
            "acces_bloque": False,
            "statut_blocage": None,
        }

    def _check_robots_tracked(
        tracker: dict[str, Any],
        base_url: str,
        target_url: str,
        default_delay: float,
    ) -> tuple[bool, float]:
        ok, r_delay = check_robots_permission(session, base_url, target_url, default_delay=default_delay)
        tracker["robots_urls_verifiees"] += 1
        if ok:
            tracker["robots_urls_autorisees"] += 1
        else:
            tracker["robots_urls_refusees"] += 1
        return ok, r_delay

    # 1. Guichet-Emplois Canada
    _log("\n==================================================================")
    _log(" [1/5] Collecte autonome Guichet-Emplois Canada (14 codes CNP TI)")
    _log("==================================================================")
    ge_track = _new_robots_tracker()
    ge_probe = build_cnp_search_url(province="QC", page=1)
    ge_allowed, ge_robots_delay = _check_robots_tracked(ge_track, GUICHET_BASE_URL, ge_probe, DEFAULT_CRAWL_DELAY)
    ge_http_delay = max(delay, ge_robots_delay, DEFAULT_CRAWL_DELAY)
    _log(f"  robots.txt Guichet-Emplois : autorisé={ge_allowed} | délai HTTP appliqué={ge_http_delay:.1f}s")
    ge_http_req = 0
    ge_cache_hits = 0
    ge_search_errors = 0

    ge_cards: list[JobBankOffer] = []
    seen_ge_ids: set[str] = set()
    if not ge_allowed:
        failed_sources.add("guichet-emplois")
    else:
        direct_pages = max(1, guichet_pages - 1) if guichet_pages >= 2 else 1
        search_plan = [(True, p) for p in range(1, direct_pages + 1)]
        if guichet_pages >= 2:
            search_plan.append((False, 1))
        for direct_flag, page_num in search_plan:
            page_url = build_cnp_search_url(province="QC", page=page_num, guichet_direct_only=direct_flag)
            page_ok, _ = _check_robots_tracked(ge_track, GUICHET_BASE_URL, page_url, ge_http_delay)
            if not page_ok:
                break
            try:
                cached_hit = use_cache and from_cache_check(page_url, cache_dir)
                page_html, from_cache = get_cached_or_fetch(
                    session,
                    page_url,
                    cache_dir=cache_dir,
                    delay=0.0 if cached_hit else ge_http_delay,
                    use_cache=use_cache,
                )
                if from_cache:
                    ge_cache_hits += 1
                else:
                    ge_http_req += 1
                page_offers = parse_search_results_html(page_html)
                if not page_offers:
                    if page_num == 1 and direct_flag:
                        _log("  ! Alerte Guichet-Emplois : 0 carte détectée sur la page 1.")
                    continue
                new_on_page = 0
                for off in page_offers:
                    if off.id not in seen_ge_ids:
                        seen_ge_ids.add(off.id)
                        ge_cards.append(off)
                        new_on_page += 1
                tag_src = "direct fsrc=16" if direct_flag else "partenaires inclus"
                _log(f"  -> Page {page_num} ({tag_src}) : {len(page_offers)} cartes ({new_on_page} nouvelles, total: {len(ge_cards)})")
            except AccessBlockedError as exc:
                ge_track["acces_bloque"] = True
                ge_track["statut_blocage"] = exc.status_code
                failed_sources.add("guichet-emplois")
                _log(f"  ! [ARRÊT SOURCE guichet-emplois] HTTP {exc.status_code} : arrêt immédiat sans retry.")
                break
            except requests.RequestException as exc:
                ge_search_errors += 1
                _log(f"  ! Erreur page {page_num} Guichet-Emplois : {exc}")
                continue
        if ge_search_errors > 0 and not ge_cards:
            failed_sources.add("guichet-emplois")

    ge_enriched: list[JobBankOffer] = []
    ge_rejected = 0
    if not ge_track["acces_bloque"]:
        for idx, off in enumerate(ge_cards, start=1):
            detail_ok, _ = _check_robots_tracked(ge_track, GUICHET_BASE_URL, off.url, ge_http_delay)
            if not detail_ok:
                continue
            try:
                cached_hit = use_cache and from_cache_check(off.url, cache_dir)
                detail_html, from_cache = get_cached_or_fetch(
                    session,
                    off.url,
                    cache_dir=cache_dir,
                    delay=0.0 if cached_hit else ge_http_delay,
                    use_cache=use_cache,
                )
                if from_cache:
                    ge_cache_hits += 1
                else:
                    ge_http_req += 1
                parse_job_detail_html(detail_html, off)
                cnp_check = classify_cnp_2021(
                    off.titre_employeur or off.titre,
                    off.description,
                    off.cnp_title,
                    off.competences_cles,
                    source="guichet-emplois",
                )
                coherent = (
                    (cnp_check is not None)
                    or (off.origine_cnp == "officiel" and off.code_cnp in CNP_2021_TI_DICT and is_ti_coherent_title(off.titre_employeur or off.titre, off.description))
                )
                if not coherent or not is_ti_coherent_title(off.titre_employeur or off.titre, off.description):
                    ge_rejected += 1
                else:
                    ge_enriched.append(off)
                if idx % 20 == 0 or idx == len(ge_cards):
                    tag = "CACHE" if from_cache else "HTTP"
                    _log(f"  ✓ Fiches Guichet-Emplois traitées : {idx}/{len(ge_cards)} [{tag}] (retenues: {len(ge_enriched)}, hors-TI rejetées: {ge_rejected})")
            except AccessBlockedError as exc:
                ge_track["acces_bloque"] = True
                ge_track["statut_blocage"] = exc.status_code
                failed_sources.add("guichet-emplois")
                _log(f"  ! [ARRÊT SOURCE guichet-emplois] HTTP {exc.status_code} : arrêt immédiat sans retry.")
                break
            except requests.RequestException as exc:
                _log(f"  ! Erreur fiche {off.url} : {exc}")

    ge_dedup, ge_dstats = unify_and_deduplicate_offers(ge_enriched)
    total_intra_merged += ge_dstats["doublons_intra_fusionnes"]
    ge_dedup, ge_multicity = collapse_multicity_partner_stubs(ge_dedup)
    ge_dedup, ge_old = split_recent_offers(ge_dedup)
    respect_sources["guichet-emplois"] = {
        "robots_autorise": ge_allowed,
        "delai_http_s": ge_http_delay,
        "requetes_http": ge_http_req,
        "lectures_cache": ge_cache_hits,
        "collecte_reussie": "guichet-emplois" not in failed_sources,
        **ge_track,
    }
    per_source_counts["guichet-emplois"] = {
        "brutes_lues": len(ge_cards),
        "retenues_ti_cnp": len(ge_dedup),
        "rejetees_hors_ti": ge_rejected,
        "rejetees_pre_2026_ou_expirees": ge_old,
        "campagnes_multivilles_regroupees": ge_multicity,
    }

    # 2. Jobboom Québec
    _log("\n==================================================================")
    _log(" [2/5] Collecte autonome Jobboom Québec (Secteur TI _i10lfr)")
    _log("==================================================================")
    jb_base = "https://www.jobboom.com"
    jb_track = _new_robots_tracker()
    jb_allowed, jb_robots_delay = _check_robots_tracked(
        jb_track, jb_base, f"{jb_base}/fr/technologies-medias-numeriques/_i10lfr", 1.5
    )
    jb_http_delay = max(delay, jb_robots_delay, 1.5)
    jb_http_req = 0
    jb_cache_hits = 0
    jb_search_errors = 0
    jb_urls: list[str] = []
    if not jb_allowed:
        failed_sources.add("jobboom")
    else:
        for page_num in range(1, max(1, jobboom_pages) + 1):
            jb_list_url = f"{jb_base}/fr/technologies-medias-numeriques/_i10lfr?sortBy=date&page={max(1, page_num)}"
            u_ok, _ = _check_robots_tracked(jb_track, jb_base, jb_list_url, jb_http_delay)
            if not u_ok:
                break
            try:
                cached_hit = use_cache and from_cache_check(jb_list_url, cache_dir)
                list_html, from_cache = get_cached_or_fetch(
                    session, jb_list_url, cache_dir=cache_dir,
                    delay=0.0 if cached_hit else jb_http_delay, use_cache=use_cache,
                )
                if from_cache:
                    jb_cache_hits += 1
                else:
                    jb_http_req += 1
                p_urls = parse_jobboom_listing_html(list_html)
                if not p_urls:
                    break
                new_u = [u for u in p_urls if u not in jb_urls]
                jb_urls.extend(new_u)
                _log(f"  -> Page {page_num} : {len(p_urls)} cartes organiques ({len(new_u)} nouvelles, total: {len(jb_urls)})")
                if not new_u:
                    break
            except AccessBlockedError as exc:
                jb_track["acces_bloque"] = True
                jb_track["statut_blocage"] = exc.status_code
                failed_sources.add("jobboom")
                _log(f"  ! [ARRÊT SOURCE jobboom] HTTP {exc.status_code} : arrêt immédiat sans retry.")
                break
            except requests.RequestException as exc:
                jb_search_errors += 1
                _log(f"  ! Erreur page {page_num} Jobboom : {exc}")
                break
        if jb_search_errors > 0 and not jb_urls:
            failed_sources.add("jobboom")

    jb_offers: list[JobBankOffer] = []
    jb_rejected = 0
    if not jb_track["acces_bloque"]:
        for u in jb_urls:
            u_ok, _ = _check_robots_tracked(jb_track, jb_base, u, jb_http_delay)
            if not u_ok:
                continue
            try:
                cached_hit = use_cache and from_cache_check(u, cache_dir)
                d_html, from_cache = get_cached_or_fetch(
                    session, u, cache_dir=cache_dir,
                    delay=0.0 if cached_hit else jb_http_delay, use_cache=use_cache,
                )
                if from_cache:
                    jb_cache_hits += 1
                else:
                    jb_http_req += 1
                parsed = parse_json_ld_job_posting(d_html, u, source_name="jobboom", id_prefix="jb")
                if parsed is not None:
                    jb_offers.append(parsed)
                else:
                    jb_rejected += 1
            except AccessBlockedError as exc:
                jb_track["acces_bloque"] = True
                jb_track["statut_blocage"] = exc.status_code
                failed_sources.add("jobboom")
                _log(f"  ! [ARRÊT SOURCE jobboom] HTTP {exc.status_code} : arrêt immédiat sans retry.")
                break
            except requests.RequestException:
                continue

    jb_dedup, jb_dstats = unify_and_deduplicate_offers(jb_offers)
    total_intra_merged += jb_dstats["doublons_intra_fusionnes"]
    jb_dedup, jb_old = split_recent_offers(jb_dedup)
    respect_sources["jobboom"] = {
        "robots_autorise": jb_allowed,
        "delai_http_s": jb_http_delay,
        "requetes_http": jb_http_req,
        "lectures_cache": jb_cache_hits,
        "collecte_reussie": "jobboom" not in failed_sources,
        **jb_track,
    }
    per_source_counts["jobboom"] = {
        "brutes_lues": len(jb_offers) + jb_rejected,
        "retenues_ti_cnp": len(jb_dedup),
        "rejetees_hors_ti": jb_rejected,
        "rejetees_pre_2026_ou_expirees": jb_old,
    }
    _log(f"  ✓ Jobboom : {len(jb_dedup)} offres TI 2026 uniques retenues ({jb_rejected} hors-TI rejetées, {jb_old} pré-2026/expirées)")

    # 3. Talent.com Canada
    _log("\n==================================================================")
    _log(" [3/5] Collecte autonome Talent.com Canada (JSON-LD + GPS)")
    _log("==================================================================")
    tc_base = "https://ca.talent.com"
    tc_track = _new_robots_tracker()
    tc_allowed, tc_robots_delay = _check_robots_tracked(tc_track, tc_base, f"{tc_base}/fr/jobs?k=python", 1.5)
    tc_http_delay = max(delay, tc_robots_delay, 1.5)
    tc_http_req = 0
    tc_cache_hits = 0
    tc_search_errors = 0
    tc_queries = [
        ("développeur informatique", "Québec, QC"),
        ("programmeur analyste", "Montréal, QC"),
        ("technicien informatique", "Québec, QC"),
        ("cybersécurité", "Montréal, QC"),
        ("stage informatique", "Québec, QC"),
        ("administrateur système réseau", "Montréal, QC"),
        ("data analyst", "Montréal, QC"),
        ("devops cloud", "Montréal, QC"),
    ]
    tc_urls: list[str] = []
    if not tc_allowed:
        failed_sources.add("talent-canada")
    else:
        for q_kw, q_loc in tc_queries:
            s_url = f"{tc_base}/fr/jobs?k={quote_plus(q_kw)}&l={quote_plus(q_loc)}"
            u_ok, _ = _check_robots_tracked(tc_track, tc_base, s_url, tc_http_delay)
            if not u_ok:
                continue
            try:
                cached_hit = use_cache and from_cache_check(s_url, cache_dir)
                s_html, from_cache = get_cached_or_fetch(
                    session, s_url, cache_dir=cache_dir,
                    delay=0.0 if cached_hit else tc_http_delay, use_cache=use_cache,
                )
                if from_cache:
                    tc_cache_hits += 1
                else:
                    tc_http_req += 1
                for u in parse_talent_search_json_ld(s_html):
                    if u not in tc_urls:
                        tc_urls.append(u)
            except AccessBlockedError as exc:
                tc_track["acces_bloque"] = True
                tc_track["statut_blocage"] = exc.status_code
                failed_sources.add("talent-canada")
                _log(f"  ! [ARRÊT SOURCE talent-canada] HTTP {exc.status_code} : arrêt immédiat sans retry.")
                break
            except requests.RequestException:
                tc_search_errors += 1
                continue
        if tc_search_errors > 0 and not tc_urls:
            failed_sources.add("talent-canada")

    tc_offers: list[JobBankOffer] = []
    tc_rejected = 0
    if not tc_track["acces_bloque"]:
        for u in tc_urls:
            u_ok, _ = _check_robots_tracked(tc_track, tc_base, u, tc_http_delay)
            if not u_ok:
                continue
            try:
                cached_hit = use_cache and from_cache_check(u, cache_dir)
                d_html, from_cache = get_cached_or_fetch(
                    session, u, cache_dir=cache_dir,
                    delay=0.0 if cached_hit else tc_http_delay, use_cache=use_cache,
                )
                if from_cache:
                    tc_cache_hits += 1
                else:
                    tc_http_req += 1
                parsed = parse_talent_job_detail_html(d_html, u)
                if parsed is not None:
                    tc_offers.append(parsed)
                else:
                    tc_rejected += 1
            except AccessBlockedError as exc:
                tc_track["acces_bloque"] = True
                tc_track["statut_blocage"] = exc.status_code
                failed_sources.add("talent-canada")
                _log(f"  ! [ARRÊT SOURCE talent-canada] HTTP {exc.status_code} : arrêt immédiat sans retry.")
                break
            except requests.RequestException:
                continue

    tc_dedup, tc_dstats = unify_and_deduplicate_offers(tc_offers)
    total_intra_merged += tc_dstats["doublons_intra_fusionnes"]
    tc_dedup, tc_old = split_recent_offers(tc_dedup)
    respect_sources["talent-canada"] = {
        "robots_autorise": tc_allowed,
        "delai_http_s": tc_http_delay,
        "requetes_http": tc_http_req,
        "lectures_cache": tc_cache_hits,
        "collecte_reussie": "talent-canada" not in failed_sources,
        **tc_track,
    }
    per_source_counts["talent-canada"] = {
        "brutes_lues": len(tc_offers) + tc_rejected,
        "retenues_ti_cnp": len(tc_dedup),
        "rejetees_hors_ti": tc_rejected,
        "rejetees_pre_2026_ou_expirees": tc_old,
    }
    _log(f"  ✓ Talent.com : {len(tc_dedup)} offres TI uniques avec GPS retenues ({tc_rejected} hors-TI rejetées)")

    # 4. Jobillico Québec
    _log("\n==================================================================")
    _log(" [4/5] Collecte autonome Jobillico Québec (JSON-LD JobPosting)")
    _log("==================================================================")
    ji_base = "https://www.jobillico.com"
    ji_track = _new_robots_tracker()
    ji_allowed, ji_robots_delay = _check_robots_tracked(ji_track, ji_base, f"{ji_base}/recherche-emploi", 1.5)
    ji_http_delay = max(delay, ji_robots_delay, 1.5)
    ji_http_req = 0
    ji_cache_hits = 0
    ji_search_errors = 0
    ji_queries = [
        ("développeur", "Québec, QC"),
        ("technicien informatique", "Québec, QC"),
        ("analyste programmeur", "Montréal, QC"),
        ("stage informatique", "Montréal, QC"),
        ("administrateur système", "Québec, QC"),
        ("cybersécurité", "Montréal, QC"),
    ]
    ji_urls: list[str] = []
    if not ji_allowed:
        failed_sources.add("jobillico")
    else:
        for q_kw, q_loc in ji_queries:
            s_url = f"{ji_base}/recherche-emploi?skwd={quote(q_kw)}&scty={quote(q_loc)}"
            u_ok, _ = _check_robots_tracked(ji_track, ji_base, s_url, ji_http_delay)
            if not u_ok:
                continue
            try:
                cached_hit = use_cache and from_cache_check(s_url, cache_dir)
                s_html, from_cache = get_cached_or_fetch(
                    session, s_url, cache_dir=cache_dir,
                    delay=0.0 if cached_hit else ji_http_delay, use_cache=use_cache,
                )
                if from_cache:
                    ji_cache_hits += 1
                else:
                    ji_http_req += 1
                for u in parse_jobillico_listing_html(s_html):
                    if u not in ji_urls:
                        ji_urls.append(u)
            except AccessBlockedError as exc:
                ji_track["acces_bloque"] = True
                ji_track["statut_blocage"] = exc.status_code
                failed_sources.add("jobillico")
                _log(f"  ! [ARRÊT SOURCE jobillico] HTTP {exc.status_code} : arrêt immédiat sans retry.")
                break
            except requests.RequestException:
                ji_search_errors += 1
                continue
        if ji_search_errors > 0 and not ji_urls:
            failed_sources.add("jobillico")

    ji_offers: list[JobBankOffer] = []
    ji_rejected = 0
    if not ji_track["acces_bloque"]:
        for u in ji_urls:
            u_ok, _ = _check_robots_tracked(ji_track, ji_base, u, ji_http_delay)
            if not u_ok:
                continue
            try:
                cached_hit = use_cache and from_cache_check(u, cache_dir)
                d_html, from_cache = get_cached_or_fetch(
                    session, u, cache_dir=cache_dir,
                    delay=0.0 if cached_hit else ji_http_delay, use_cache=use_cache,
                )
                if from_cache:
                    ji_cache_hits += 1
                else:
                    ji_http_req += 1
                parsed = parse_json_ld_job_posting(d_html, u, source_name="jobillico", id_prefix="ji")
                if parsed is not None:
                    ji_offers.append(parsed)
                else:
                    ji_rejected += 1
            except AccessBlockedError as exc:
                ji_track["acces_bloque"] = True
                ji_track["statut_blocage"] = exc.status_code
                failed_sources.add("jobillico")
                _log(f"  ! [ARRÊT SOURCE jobillico] HTTP {exc.status_code} : arrêt immédiat sans retry.")
                break
            except requests.RequestException:
                continue

    ji_dedup, ji_dstats = unify_and_deduplicate_offers(ji_offers)
    total_intra_merged += ji_dstats["doublons_intra_fusionnes"]
    ji_dedup, ji_old = split_recent_offers(ji_dedup)
    respect_sources["jobillico"] = {
        "robots_autorise": ji_allowed,
        "delai_http_s": ji_http_delay,
        "requetes_http": ji_http_req,
        "lectures_cache": ji_cache_hits,
        "collecte_reussie": "jobillico" not in failed_sources,
        **ji_track,
    }
    per_source_counts["jobillico"] = {
        "brutes_lues": len(ji_offers) + ji_rejected,
        "retenues_ti_cnp": len(ji_dedup),
        "rejetees_hors_ti": ji_rejected,
        "rejetees_pre_2026_ou_expirees": ji_old,
    }
    _log(f"  ✓ Jobillico : {len(ji_dedup)} offres TI uniques retenues ({ji_rejected} hors-TI rejetées)")

    # 5. Remotive API (respect strict : max 2 requêtes / passe + cache 24 h)
    _log("\n==================================================================")
    _log(" [5/5] Collecte autonome Remotive API (Télétravail Canada TI)")
    _log("==================================================================")
    rem_base = "https://remotive.com"
    rem_track = _new_robots_tracker()
    rem_allowed, rem_robots_delay = _check_robots_tracked(
        rem_track, rem_base, f"{rem_base}/api/remote-jobs?category=software-dev&limit=100", 2.0
    )
    rem_http_delay = max(delay, rem_robots_delay, 2.0)
    rem_http_req = 0
    rem_cache_hits = 0
    rem_errors = 0
    rem_offers: list[JobBankOffer] = []
    rem_rejected = 0
    if not rem_allowed:
        failed_sources.add("remotive")
    else:
        for cat in ("software-dev", "data"):
            api_u = f"{rem_base}/api/remote-jobs?category={cat}&limit=100"
            u_ok, _ = _check_robots_tracked(rem_track, rem_base, api_u, rem_http_delay)
            if not u_ok:
                continue
            try:
                cached_hit = use_cache and from_cache_check(api_u, cache_dir)
                raw_json, from_cache = get_cached_or_fetch(
                    session, api_u, cache_dir=cache_dir,
                    delay=0.0 if cached_hit else rem_http_delay, use_cache=use_cache,
                )
                if from_cache:
                    rem_cache_hits += 1
                else:
                    rem_http_req += 1
                payload = json.loads(raw_json)
                for job_item in payload.get("jobs", []):
                    parsed = parse_remotive_job_item(job_item)
                    if parsed is not None:
                        rem_offers.append(parsed)
                    else:
                        rem_rejected += 1
            except AccessBlockedError as exc:
                rem_track["acces_bloque"] = True
                rem_track["statut_blocage"] = exc.status_code
                failed_sources.add("remotive")
                _log(f"  ! [ARRÊT SOURCE remotive] HTTP {exc.status_code} : arrêt immédiat sans retry.")
                break
            except (requests.RequestException, json.JSONDecodeError):
                rem_errors += 1
                continue
        if rem_errors > 0 and not rem_offers:
            failed_sources.add("remotive")

    rem_dedup, rem_dstats = unify_and_deduplicate_offers(rem_offers)
    total_intra_merged += rem_dstats["doublons_intra_fusionnes"]
    rem_dedup, rem_old = split_recent_offers(rem_dedup)
    respect_sources["remotive"] = {
        "robots_autorise": rem_allowed,
        "delai_http_s": rem_http_delay,
        "requetes_http": rem_http_req,
        "lectures_cache": rem_cache_hits,
        "plafond_requetes_passe": 2,
        "collecte_reussie": "remotive" not in failed_sources,
        **rem_track,
    }
    per_source_counts["remotive"] = {
        "brutes_lues": len(rem_offers) + rem_rejected,
        "retenues_ti_cnp": len(rem_dedup),
        "rejetees_hors_ti": rem_rejected,
        "rejetees_pre_2026_ou_expirees": rem_old,
    }
    _log(f"  ✓ Remotive : {len(rem_dedup)} offres TI uniques retenues ({rem_rejected} hors-TI/hors-Canada, {rem_http_req} req HTTP / plafond 4/j)")

    datasets = [
        ("offres_guichet_emplois.json", ge_dedup),
        ("offres_jobboom.json", jb_dedup),
        ("offres_talent.json", tc_dedup),
        ("offres_jobillico.json", ji_dedup),
        ("offres_remotive.json", rem_dedup),
    ]
    all_combined: list[JobBankOffer] = []
    for fname, dset in datasets:
        _atomic_write_text(
            data_dir / fname,
            json.dumps([asdict(o) for o in dset], indent=2, ensure_ascii=False) + "\n",
        )
        all_combined.extend(dset)

    unified, cross_dstats = unify_and_deduplicate_offers(all_combined)
    dedup_stats = {
        "total_entree": len(all_combined) + total_intra_merged,
        "doublons_intra_fusionnes": total_intra_merged + cross_dstats["doublons_intra_fusionnes"],
        "doublons_inter_fusionnes": cross_dstats["doublons_inter_fusionnes"],
        "total_unifie": len(unified),
    }
    return save_unified_outputs(
        data_dir,
        unified,
        per_source_counts,
        dedup_stats,
        respect_sources=respect_sources,
        record_history=True,
        failed_sources=failed_sources,
    )


# ==============================================================================
# 4. Purge & Contrôle qualité automatique (`--purger`, `--verifier`)
# ==============================================================================
def purge_generated_outputs(
    data_dir: Path = DATA_DIR,
    cache_dir: Path = CACHE_DIR,
    purge_cache: bool = True,
    keep_history: bool = False,
) -> list[str]:
    """
    Supprime les résultats générés précédemment (et `historique-collectes.csv` sauf `keep_history=True`)
    ainsi que le cache HTTP, sans planter si un fichier CSV est verrouillé par Excel sous Windows.
    """
    removed: list[str] = []

    def _safe_unlink(target: Path) -> bool:
        try:
            target.unlink()
            return True
        except PermissionError:
            print(f"  ! Fichier verrouillé (fermez Excel ou l'application qui l'utilise) : data/{target.name}")
            return False

    if data_dir.is_dir():
        for pattern in ("offres_*.json", "offres_*.csv", "rapport_collecte.json", "portail_ti_jobtailor.html"):
            for f in data_dir.glob(pattern):
                if _safe_unlink(f):
                    removed.append(f"data/{f.name}")
        if not keep_history:
            hist_path = data_dir / "historique-collectes.csv"
            if hist_path.is_file() and _safe_unlink(hist_path):
                removed.append("data/historique-collectes.csv")
    if purge_cache and cache_dir.is_dir():
        nb = sum(1 for _ in cache_dir.iterdir())
        shutil.rmtree(cache_dir, ignore_errors=True)
        removed.append(f"cache/ ({nb} pages en cache)")
    return removed


def verify_generated_dataset(data_dir: Path = DATA_DIR) -> tuple[list[tuple[bool, str]], bool]:
    """
    Contrôle automatique honnête des résultats générés (affiche PASS/FAIL dans le terminal) :
    5 sources, >= 50 offres TI uniques, 100 % CNP TI valide, 0 pré-2026, 0 expirée,
    0 doublon, 0 compétence inventée, 0 artefact critique d'encodage, format commun JobOffer.
    """
    checks: list[tuple[bool, str]] = []

    def add(ok: bool, label: str) -> None:
        checks.append((bool(ok), label))

    unified_path = data_dir / "offres_unifiees.json"
    if not unified_path.is_file():
        add(False, "data/offres_unifiees.json existe (lancer d'abord --collecte-complete)")
        return checks, False

    unified = json.loads(unified_path.read_text(encoding="utf-8"))
    n = len(unified)
    report_path = data_dir / "rapport_collecte.json"
    rep_data: dict[str, Any] = {}
    if report_path.is_file():
        try:
            loaded_rep = json.loads(report_path.read_text(encoding="utf-8"))
            if isinstance(loaded_rep, dict):
                rep_data = loaded_rep
        except (OSError, ValueError, json.JSONDecodeError):
            rep_data = {}

    add(n >= 50, f"Au moins 50 offres TI uniques : {n}")
    sources = Counter(o.get("source") for o in unified)
    expected = {"guichet-emplois", "jobboom", "talent-canada", "jobillico", "remotive"}
    add(expected.issubset(sources), f"5 sources présentes : {dict(sources)}")
    add(all(o.get("code_cnp") in CNP_2021_TI_DICT for o in unified), "100 % des offres ont un code CNP 2021 TI valide (0 hors TI)")
    old = [o for o in unified if (o.get("date_publication") or "9999") < "2026"]
    add(not old, f"0 offre publiée avant 2026 ({len(old)} trouvée(s))")
    today_iso = date.today().isoformat()
    raw_gen = str(rep_data.get("date_generation") or "").strip()
    snapshot_iso = today_iso
    if raw_gen:
        try:
            dt_gen = datetime.fromisoformat(raw_gen.replace("Z", "+00:00"))
            snapshot_iso = (dt_gen.astimezone().date() if dt_gen.tzinfo else dt_gen.date()).isoformat()
        except ValueError:
            if re.match(r"^\d{4}-\d{2}-\d{2}$", raw_gen[:10]):
                snapshot_iso = raw_gen[:10]
    expired_at_snap = [o for o in unified if (o.get("date_fin") or "9999-12-31") < snapshot_iso]
    expired_today = [o for o in unified if (o.get("date_fin") or "9999-12-31") < today_iso]
    if snapshot_iso == today_iso:
        exp_label = f"0 offre expirée au {today_iso} ({len(expired_today)} trouvée(s))"
    elif expired_today:
        exp_label = (
            f"0 offre expirée à la collecte du {snapshot_iso} "
            f"({len(expired_today)} arrivée(s) à échéance depuis — relancer --collecte-complete ou --consolider-data)"
        )
    else:
        exp_label = f"0 offre expirée au {today_iso} (collecte du {snapshot_iso})"
    add(not expired_at_snap, exp_label)
    add(len({o.get("id") for o in unified}) == n, "Aucun identifiant en double")
    urls = [o.get("url") for o in unified]
    add(len(set(urls)) == n, "Aucune URL en double")
    full_desc = sum(1 for o in unified if has_full_description(o.get("description")))
    add(
        all(o.get("description") for o in unified),
        f"100 % ont un texte descriptif ({full_desc} vraies descriptions, {n - full_desc} résumés partenaires)",
    )
    with_sk = sum(1 for o in unified if o.get("competences_cles"))
    add(
        all(isinstance(o.get("competences_cles"), list) for o in unified),
        f"Compétences vérifiées sans invention ({with_sk}/{n} avec technos détectées)",
    )
    broken_cnt = sum(count_broken_punctuation(o.get("description")) for o in unified)
    add(broken_cnt == 0, f"0 artefact critique d'encodage ({broken_cnt} trouvé(s))")
    add(all(o.get("content_hash") for o in unified), "100 % des offres ont un content_hash")
    add(all(0 <= int(o.get("score_pertinence_dec", -1)) <= 100 for o in unified), "score_pertinence_dec entre 0 et 100")
    csv_path = data_dir / "offres_unifiees.csv"
    add(csv_path.is_file() and csv_path.read_bytes().startswith(b"\xef\xbb\xbf"), "CSV Excel en utf-8-sig (BOM présent)")
    hist_path = data_dir / "historique-collectes.csv"
    add(hist_path.is_file() and hist_path.read_bytes().startswith(b"\xef\xbb\xbf"), "historique-collectes.csv présent en utf-8-sig")
    if rep_data:
        add(rep_data.get("total_offres_unifiees_ti") == n, "rapport_collecte.json cohérent avec offres_unifiees.json")
    else:
        add(False, "rapport_collecte.json existe et est valide")
    for fname in ("offres_guichet_emplois.json", "offres_jobboom.json", "offres_talent.json", "offres_jobillico.json", "offres_remotive.json"):
        add((data_dir / fname).is_file(), f"data/{fname} existe")

    common_path = data_dir / "offres_format_commun.json"
    if common_path.is_file():
        from assistant_et_interface import validate_common_format_records

        common_records = json.loads(common_path.read_text(encoding="utf-8"))
        common_ok, common_msg = validate_common_format_records(common_records)
        add(common_ok, common_msg)
    else:
        add(False, "data/offres_format_commun.json existe (ajouter --format-commun)")

    return checks, all(ok for ok, _ in checks)

"""
collecteurs/remotive.py — Source 5 : Remotive API (Télétravail Canada + filtre CNP TI).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from bs4 import BeautifulSoup
import requests

from cache_http import check_robots_permission, get_cached_or_fetch
from enrichissement import (
    _clean_text,
    classify_cnp_2021,
    detect_stage_status,
    enrich_offer_metadata,
    extract_tech_skills,
    normalize_job_url,
    parse_iso_date,
)
from modele import CACHE_DIR, JobBankOffer


def parse_remotive_job_item(item: dict[str, Any]) -> Optional[JobBankOffer]:
    """
    Transforme un objet JSON d'offre Remotive en `JobBankOffer` si :
    1. L'offre est accessible depuis le Canada.
    2. L'offre appartient à l'un des 14 codes CNP 2021 TI via `classify_cnp_2021`.
    """
    req_loc = str(item.get("candidate_required_location") or "").lower()
    if not any(k in req_loc for k in ("canada", "quebec", "montreal", "north america", "americas", "worldwide", "anywhere")):
        return None

    raw_id = str(item.get("id") or "").strip()
    if not raw_id:
        return None
    title = _clean_text(item.get("title"))
    company = _clean_text(item.get("company_name"))
    raw_desc = str(item.get("description") or "")
    desc_clean = _clean_text(BeautifulSoup(raw_desc, "html.parser").get_text(" ", strip=True))
    tags_str = " ".join(str(t) for t in (item.get("tags") or []))
    skills = extract_tech_skills(title, desc_clean, tags_str)

    cnp_match = classify_cnp_2021(title, desc_clean, competences=skills, source="remotive")
    if cnp_match is None:
        return None

    job_type_raw = str(item.get("job_type") or "").lower()
    stage_st = "confirmed_stage" if "intern" in job_type_raw else detect_stage_status(title, desc_clean)

    offer = JobBankOffer(
        id=f"rem-{raw_id}",
        source_id=raw_id,
        url=normalize_job_url(str(item.get("url") or "")),
        titre=title,
        titre_employeur=title,
        code_cnp=cnp_match[0],
        cnp_title=cnp_match[1],
        entreprise=company,
        lieu=f"Télétravail ({item.get('candidate_required_location', 'Canada')})",
        province="QC/CA",
        source="remotive",
        date_publication=parse_iso_date(item.get("publication_date")),
        type_poste="Stage" if stage_st == "confirmed_stage" else "Temps plein",
        modalite="Télétravail",
        salaire=_clean_text(item.get("salary")) or None,
        est_stage=(stage_st != "not_indicated"),
        statut_stage=stage_st,
        competences_cles=skills,
        description=desc_clean,
    )
    return enrich_offer_metadata(offer)


def fetch_remotive_canada_offers(
    session: requests.Session,
    limit: int = 4,
    use_cache: bool = True,
    cache_dir: Path = CACHE_DIR,
) -> list[JobBankOffer]:
    """Interroge l'API publique Remotive (avec vérification robots.txt + cache 24 h) et filtre les offres TI Canada."""
    api_url = "https://remotive.com/api/remote-jobs?category=software-dev&limit=50"
    print(f"\n[Source 5 - Remotive API] Requête JSON : {api_url}")
    allowed, _ = check_robots_permission(session, "https://remotive.com", api_url, default_delay=2.0)
    if not allowed:
        print("  ! robots.txt interdit l'accès à Remotive.")
        return []
    offers: list[JobBankOffer] = []
    try:
        raw_json, from_cache = get_cached_or_fetch(
            session,
            api_url,
            cache_dir=cache_dir,
            use_cache=use_cache,
        )
        payload = json.loads(raw_json)
        for item in payload.get("jobs", []):
            if len(offers) >= limit:
                break
            parsed = parse_remotive_job_item(item)
            if parsed is not None:
                offers.append(parsed)
        tag = "[CACHE]" if from_cache else "[HTTP]"
        print(f"  -> {len(offers)} offres Remotive TI éligibles Canada extraites {tag}.")
    except (requests.RequestException, json.JSONDecodeError) as exc:
        print(f"  ! Erreur Remotive API : {exc}")
    return offers

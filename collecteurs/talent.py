"""
collecteurs/talent.py — Source 2 : Talent.com Canada (JSON-LD @graph + coordonnées GPS + CNP TI).
"""

from __future__ import annotations

import json
from typing import Optional

from bs4 import BeautifulSoup

from enrichissement import (
    _clean_text,
    classify_cnp_2021,
    detect_stage_status,
    enrich_offer_metadata,
    extract_tech_skills,
    normalize_job_url,
    parse_iso_date,
)
from modele import JobBankOffer


def parse_talent_search_json_ld(html_text: str) -> list[str]:
    """Extrait les URLs d'offres depuis l'objet JSON-LD ItemList (#jobList) de Talent.com."""
    soup = BeautifulSoup(html_text, "html.parser")
    urls: list[str] = []
    for script in soup.find_all("script", type="application/ld+json"):
        if not script.string:
            continue
        try:
            data = json.loads(script.string.strip())
            graph = data.get("@graph", [data]) if isinstance(data, dict) else []
            for node in graph:
                if isinstance(node, dict) and node.get("@type") == "ItemList":
                    for item in node.get("itemListElement", []):
                        u = item.get("item", {}).get("url")
                        if u and u not in urls:
                            urls.append(u)
        except json.JSONDecodeError:
            continue
    return urls


def parse_talent_job_detail_html(html_text: str, url: str) -> Optional[JobBankOffer]:
    """
    Extrait l'offre complète et ses coordonnées GPS depuis le JSON-LD JobPosting de Talent.com.
    Filtre strictement toute offre hors TI via `classify_cnp_2021` (retourne `None` si hors TI).
    """
    soup = BeautifulSoup(html_text, "html.parser")
    for script in soup.find_all("script", type="application/ld+json"):
        if not script.string:
            continue
        try:
            data = json.loads(script.string.strip())
            graph = data.get("@graph", [data]) if isinstance(data, dict) else []
            for node in graph:
                if isinstance(node, dict) and node.get("@type") == "JobPosting":
                    raw_id = url.split("id=")[-1].split("&")[0] if "id=" in url else str(abs(hash(url)))[:10]
                    title = _clean_text(node.get("title"))
                    org = node.get("hiringOrganization") or {}
                    company = _clean_text(org.get("name")) if isinstance(org, dict) else None
                    loc = node.get("jobLocation") or {}
                    if isinstance(loc, list) and loc:
                        loc = loc[0]
                    addr = loc.get("address") or {} if isinstance(loc, dict) else {}
                    geo = loc.get("geo") or {} if isinstance(loc, dict) else {}
                    city = _clean_text(addr.get("addressLocality"))
                    region = _clean_text(addr.get("addressRegion")) or "QC"
                    postal = _clean_text(addr.get("postalCode"))

                    raw_desc_html = str(node.get("description") or "")
                    desc_clean = _clean_text(BeautifulSoup(raw_desc_html, "html.parser").get_text(" ", strip=True))
                    skills = extract_tech_skills(title, desc_clean)

                    cnp_match = classify_cnp_2021(title, desc_clean, competences=skills, source="talent-canada")
                    if cnp_match is None:
                        return None

                    stage_st = detect_stage_status(title, desc_clean)
                    lat = float(geo["latitude"]) if geo.get("latitude") is not None else None
                    lon = float(geo["longitude"]) if geo.get("longitude") is not None else None

                    offer = JobBankOffer(
                        id=f"tc-{raw_id}",
                        source_id=raw_id,
                        url=normalize_job_url(url),
                        titre=title,
                        titre_employeur=title,
                        code_cnp=cnp_match[0],
                        cnp_title=cnp_match[1],
                        entreprise=company,
                        lieu=f"{city} ({region})" if city else region,
                        code_postal=postal,
                        province=region,
                        source="talent-canada",
                        date_publication=parse_iso_date(node.get("datePosted")),
                        type_poste="Stage" if stage_st == "confirmed_stage" else _clean_text(str(node.get("employmentType") or "Temps plein")),
                        est_stage=(stage_st != "not_indicated"),
                        statut_stage=stage_st,
                        competences_cles=skills,
                        latitude=lat,
                        longitude=lon,
                        description=desc_clean,
                    )
                    return enrich_offer_metadata(offer)
        except (json.JSONDecodeError, ValueError, TypeError):
            continue
    return None

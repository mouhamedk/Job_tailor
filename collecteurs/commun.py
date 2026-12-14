"""
collecteurs/commun.py — Outils partagés par les collecteurs (filtre fraîcheur 2026 & JSON-LD).
"""

from __future__ import annotations

from datetime import date
import json
import re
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


def is_recent_and_valid_offer(
    offer: JobBankOffer,
    min_year: int = 2026,
    reference_date: Optional[str] = None,
) -> bool:
    """
    Filtre de fraîcheur et de validité 2026 (inspiré des travaux d'Elvira) :
    - Rejette toute annonce obsolète publiée avant `min_year`.
    - Rejette toute annonce dont la date de fin d'affichage (`date_fin`) est antérieure à `reference_date`
      (par défaut la date du jour ; passer `""` pour ignorer l'expiration).
    """
    if offer.date_publication and len(offer.date_publication) >= 4:
        try:
            if int(offer.date_publication[:4]) < min_year:
                return False
        except ValueError:
            pass
    eff_ref = date.today().isoformat() if reference_date is None else reference_date
    if eff_ref and offer.date_fin and re.match(r"^\d{4}-\d{2}-\d{2}$", offer.date_fin):
        if offer.date_fin < eff_ref:
            return False
    return True


def split_recent_offers(
    offers: list[JobBankOffer],
    min_year: int = 2026,
    reference_date: Optional[str] = None,
) -> tuple[list[JobBankOffer], int]:
    """Sépare les offres 2026 valides des annonces obsolètes ou expirées. Retourne `(offres_retenues, nb_rejetees)`."""
    kept = [o for o in offers if is_recent_and_valid_offer(o, min_year=min_year, reference_date=reference_date)]
    return kept, len(offers) - len(kept)


def parse_json_ld_job_posting(html_text: str, url: str, source_name: str, id_prefix: str) -> Optional[JobBankOffer]:
    """
    Parseur générique de fiche JSON-LD Schema.org JobPosting (Jobboom & Jobillico).
    Filtre strictement toute offre hors TI via `classify_cnp_2021` (retourne `None` si hors TI).
    """
    soup = BeautifulSoup(html_text, "html.parser")
    for script in soup.find_all("script", type="application/ld+json"):
        if not script.string:
            continue
        try:
            data = json.loads(script.string.strip())
            if not (isinstance(data, dict) and data.get("@type") == "JobPosting"):
                continue
            m_id = re.search(r"(\d{5,})", url)
            raw_id = m_id.group(1) if m_id else str(abs(hash(url)))[:8]
            title = _clean_text(data.get("title"))
            org = data.get("hiringOrganization") or {}
            company = _clean_text(org.get("name")) if isinstance(org, dict) else None

            loc = data.get("jobLocation") or {}
            if isinstance(loc, list) and loc:
                loc = loc[0]
            addr = loc.get("address") or {} if isinstance(loc, dict) else {}
            city = _clean_text(addr.get("addressLocality"))
            region = _clean_text(addr.get("addressRegion")) or "QC"
            postal = _clean_text(addr.get("postalCode"))

            raw_desc = str(data.get("description") or "")
            desc_clean = _clean_text(BeautifulSoup(raw_desc, "html.parser").get_text(" ", strip=True))
            skills = extract_tech_skills(title, desc_clean)

            cnp_match = classify_cnp_2021(title, desc_clean, competences=skills, source=source_name)
            if cnp_match is None:
                return None

            stage_st = detect_stage_status(title, desc_clean)

            salary_str: Optional[str] = None
            base_sal = data.get("baseSalary")
            if isinstance(base_sal, dict):
                val_obj = base_sal.get("value")
                if isinstance(val_obj, dict):
                    min_v = val_obj.get("minValue")
                    max_v = val_obj.get("maxValue")
                    unit = val_obj.get("unitText", "")
                    if min_v and max_v:
                        salary_str = f"{min_v} $ à {max_v} $ ({unit})"
                    elif min_v:
                        salary_str = f"{min_v} $ ({unit})"

            modalite = None
            if desc_clean:
                low_d = desc_clean.lower()
                if "télétravail" in low_d or "100% remote" in low_d:
                    modalite = "Télétravail"
                elif "hybride" in low_d:
                    modalite = "Hybride"

            offer = JobBankOffer(
                id=f"{id_prefix}-{raw_id}",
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
                source=source_name,
                date_publication=parse_iso_date(data.get("datePosted")),
                date_fin=parse_iso_date(data.get("validThrough")),
                type_poste="Stage" if stage_st == "confirmed_stage" else "Temps plein",
                modalite=modalite,
                salaire=salary_str,
                est_stage=(stage_st != "not_indicated"),
                statut_stage=stage_st,
                competences_cles=skills,
                description=desc_clean,
            )
            return enrich_offer_metadata(offer)
        except (json.JSONDecodeError, ValueError, TypeError):
            continue
    return None

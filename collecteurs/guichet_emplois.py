"""
collecteurs/guichet_emplois.py — Source 1 : Guichet-Emplois Canada (14 codes CNP TI + RDFa/DOM).
"""

from __future__ import annotations

import re
import time
from typing import Optional
from urllib.parse import urlencode

from bs4 import BeautifulSoup
import requests

from enrichissement import (
    CNP_2021_TI_DICT,
    CNP_CODES_TI,
    _clean_text,
    _parse_number_token,
    detect_stage_status,
    enrich_offer_metadata,
    extract_tech_skills,
    normalize_job_url,
    parse_iso_date,
)
from modele import GUICHET_BASE_URL, GUICHET_SEARCH_PATH, JobBankOffer


def build_cnp_search_url(
    province: str = "QC",
    cnp_codes: tuple[str, ...] = CNP_CODES_TI,
    student_only: bool = False,
    keyword: Optional[str] = None,
    page: int = 1,
    guichet_direct_only: bool = False,
) -> str:
    """
    Construit l'URL de recherche Guichet-Emplois avec les 14 codes CNP TI et filtres.
    Note : `fsrc=16` filtre la source Guichet-Emplois directe (excluant les partenaires)
    et n'est donc activé que si `guichet_direct_only=True`.
    """
    params: list[tuple[str, str]] = []
    if keyword:
        params.append(("searchstring", keyword.strip()))
    for code in cnp_codes:
        params.append(("fn21", code))
    if province:
        params.append(("fprov", province))
    if guichet_direct_only:
        params.append(("fsrc", "16"))
    params.append(("sort", "D"))
    if page > 1:
        params.append(("page", str(page)))
    return f"{GUICHET_BASE_URL}{GUICHET_SEARCH_PATH}?{urlencode(params)}"


def parse_search_results_html(html_text: str) -> list[JobBankOffer]:
    """Extrait les cartes d'offres de la page de résultats Guichet-Emplois."""
    soup = BeautifulSoup(html_text, "html.parser")

    noc_node = soup.select_one("span.aa_jobbank_job_noccode")
    if noc_node:
        noc_code = _clean_text(noc_node.get_text(" ", strip=True))
        if noc_code in CNP_2021_TI_DICT:
            offer.code_cnp = noc_code
            offer.origine_cnp = "officiel"
    offers: list[JobBankOffer] = []
    seen_ids: set[str] = set()

    for article in soup.select("article[id^='article-']"):
        art_id = str(article.get("id", "")).replace("article-", "").strip()
        if not art_id or art_id in seen_ids:
            continue
        seen_ids.add(art_id)

        title_node = article.select_one("span.noctitle")
        cnp_title = _clean_text(title_node.get_text(" ", strip=True)) if title_node else None

        biz_node = article.select_one("li.business")
        employer = _clean_text(biz_node.get_text(" ", strip=True)) if biz_node else None

        tele_node = article.select_one("span.telework")
        workplace_mode = _clean_text(tele_node.get_text(" ", strip=True)) if tele_node else None

        loc_node = article.select_one("li.location")
        location = None
        if loc_node:
            loc_copy = BeautifulSoup(str(loc_node), "html.parser")
            for hidden in loc_copy.select(".wb-inv, .telework"):
                hidden.decompose()
            location = _clean_text(loc_copy.get_text(" ", strip=True))

        sal_node = article.select_one("li.salary")
        salary = None
        if sal_node:
            sal_copy = BeautifulSoup(str(sal_node), "html.parser")
            for hidden in sal_copy.select(".wb-inv"):
                hidden.decompose()
            raw_sal = _clean_text(sal_copy.get_text(" ", strip=True))
            if raw_sal:
                raw_sal = re.sub(r"^Salaire\s*:\s*", "", raw_sal, flags=re.I).strip()
            if raw_sal and not any(k in raw_sal.lower() for k in ("non disponible", "not available")):
                salary = raw_sal

        date_node = article.select_one("li.date")
        raw_date = _clean_text(date_node.get_text(" ", strip=True)) if date_node else None
        published_at = parse_iso_date(raw_date)

        partner_node = article.select_one("li.source span.wb-inv")
        origin_partner = _clean_text(partner_node.get_text(" ", strip=True)) if partner_node else "Guichet-Emplois"

        clean_url = f"{GUICHET_BASE_URL}/rechercheemplois/offredemploi/{art_id}"
        stage_st = detect_stage_status(cnp_title, None)

        off = JobBankOffer(
            id=f"ge-{art_id}",
            source_id=art_id,
            url=clean_url,
            cnp_title=cnp_title,
            titre=cnp_title,
            entreprise=employer,
            lieu=location,
            salaire=salary,
            date_publication=published_at,
            modalite=workplace_mode,
            source="guichet-emplois",
            source_partenaire=origin_partner,
            est_stage=(stage_st != "not_indicated"),
            statut_stage=stage_st,
            competences_cles=extract_tech_skills(cnp_title),
        )
        enrich_offer_metadata(off)
        offers.append(off)

    return offers


def collect_guichet_paginated_offers(
    session: requests.Session,
    pages: int = 1,
    province: str = "QC",
    student_only: bool = False,
    keyword: Optional[str] = None,
    delay: float = 0.0,
) -> list[JobBankOffer]:
    """Parcourt jusqu'à `pages` pages de résultats Guichet-Emplois CNP TI et déduplique par identifiant."""
    aggregated: list[JobBankOffer] = []
    seen_ids: set[str] = set()
    max_pages = max(1, pages)

    for page_num in range(1, max_pages + 1):
        if page_num > 1 and delay > 0:
            time.sleep(delay)
        page_url = build_cnp_search_url(
            province=province,
            student_only=student_only,
            keyword=keyword,
            page=page_num,
        )
        print(f"\n[Source 1 - Guichet-Emplois CNP TI] Page {page_num}/{max_pages} : {page_url}")
        resp = session.get(page_url, timeout=15)
        resp.raise_for_status()
        page_offers = parse_search_results_html(resp.text)
        if not page_offers:
            break
        for off in page_offers:
            if off.id not in seen_ids:
                seen_ids.add(off.id)
                aggregated.append(off)

    return aggregated


def parse_job_detail_html(html_text: str, offer: JobBankOffer, student_filter: bool = False) -> JobBankOffer:
    """
    Enrichit une offre Guichet-Emplois à partir du HTML de sa fiche détaillée :
    RDFa (`description`, `baseSalary`, `responsibilities`), repli DOM et bandeau résumé.
    """
    soup = BeautifulSoup(html_text, "html.parser")

    noc_node = soup.select_one("span.aa_jobbank_job_noccode")
    if noc_node:
        noc_code = _clean_text(noc_node.get_text(" ", strip=True))
        if noc_code in CNP_2021_TI_DICT:
            offer.code_cnp = noc_code
            offer.origine_cnp = "officiel"

    title_prop = soup.find(attrs={"property": "title"})
    if title_prop:
        detail_title = _clean_text(title_prop.get_text(" ", strip=True))
        if detail_title:
            offer.titre = detail_title

    source_title_tag = soup.select_one(".source-title-inner")
    if source_title_tag:
        sc_copy = BeautifulSoup(str(source_title_tag), "html.parser")
        for lbl in sc_copy.select(".orig-title-label"):
            lbl.decompose()
        emp_title = _clean_text(sc_copy.get_text(" ", strip=True))
        if emp_title:
            offer.titre_employeur = emp_title

    ext_link = soup.select_one("a#externalJobLink[href]")
    if ext_link:
        href_val = str(ext_link.get("href", "")).strip()
        if href_val.startswith("http"):
            offer.url_partenaire = normalize_job_url(href_val)

    if not offer.entreprise:
        org_prop = soup.find(attrs={"property": "hiringOrganization"})
        if org_prop:
            name_prop = org_prop.find(attrs={"property": "name"}) or org_prop
            offer.entreprise = _clean_text(name_prop.get_text(" ", strip=True))

    postal_node = soup.find(attrs={"property": "postalCode"})
    if postal_node:
        pc_val = _clean_text(postal_node.get_text(" ", strip=True))
        if pc_val:
            offer.code_postal = pc_val.upper()

    city_node = soup.find(attrs={"property": "addressLocality"})
    if city_node and not offer.ville:
        offer.ville = _clean_text(city_node.get_text(" ", strip=True))

    min_sal_node = soup.find(attrs={"property": "minValue"})
    max_sal_node = soup.find(attrs={"property": "maxValue"})
    unit_sal_node = soup.find(attrs={"property": "unitText"})
    if min_sal_node:
        raw_min = str(min_sal_node.get("content") or min_sal_node.get_text(" ", strip=True))
        offer.salaire_min = _parse_number_token(raw_min)
        if max_sal_node:
            raw_max = str(max_sal_node.get("content") or max_sal_node.get_text(" ", strip=True))
            offer.salaire_max = _parse_number_token(raw_max) or offer.salaire_min
        else:
            offer.salaire_max = offer.salaire_min
    if unit_sal_node:
        raw_u = _clean_text(str(unit_sal_node.get("content") or unit_sal_node.get_text(" ", strip=True))) or ""
        unit_map = {"HOUR": "heure", "YEAR": "année", "MONTH": "mois", "WEEK": "semaine", "DAY": "jour"}
        offer.unite_salaire = unit_map.get(raw_u.upper(), offer.unite_salaire)

    brief_node = soup.select_one("ul.job-posting-brief")
    brief_summary: Optional[str] = None
    if brief_node:
        brief_summary = _clean_text(brief_node.get_text(" | ", strip=True))
        brief_low = (brief_summary or "").lower()
        if not offer.modalite:
            if "télétravail" in brief_low or "remote" in brief_low:
                offer.modalite = "Télétravail"
            elif "hybride" in brief_low or "hybrid" in brief_low:
                offer.modalite = "Hybride"
            elif "sur place" in brief_low or "on site" in brief_low:
                offer.modalite = "Sur place"

    rdfa_tasks: list[str] = []
    for resp_block in soup.find_all(attrs={"property": "responsibilities"}):
        for li in resp_block.find_all("li"):
            t_txt = _clean_text(li.get_text(" ", strip=True))
            if t_txt:
                rdfa_tasks.append(t_txt)

    description_text: Optional[str] = None
    for desc_candidate in soup.find_all(attrs={"property": "description"}):
        raw_desc = desc_candidate.get_text(" ", strip=True)
        if "<" in raw_desc and ">" in raw_desc:
            raw_desc = BeautifulSoup(raw_desc, "html.parser").get_text(" ", strip=True)
        cleaned_candidate = _clean_text(raw_desc)
        if cleaned_candidate and len(cleaned_candidate) > 25:
            description_text = cleaned_candidate
            break

    if not description_text:
        for selector in ("#job-posting-detail", "section.job-posting-detail-requirements", "div.job-posting-detail-requirements"):
            dom_node = soup.select_one(selector)
            if dom_node:
                cleaned_dom = _clean_text(dom_node.get_text(" ", strip=True))
                if cleaned_dom and len(cleaned_dom) > 30:
                    description_text = cleaned_dom
                    break

    if not description_text and brief_summary:
        parts = []
        if offer.titre_employeur:
            parts.append(f"Intitulé employeur : {offer.titre_employeur}.")
        parts.append(f"Caractéristiques de l'offre ({offer.source_partenaire or 'Guichet-Emplois'}) : {brief_summary}")
        description_text = " ".join(parts)

    offer.description = description_text

    valid_node = soup.find(attrs={"property": "validThrough"})
    if valid_node:
        offer.date_fin = _clean_text(valid_node.get_text(" ", strip=True))

    emp_parts: list[str] = []
    for prop_name in ("employmentType", "workHours"):
        node = soup.find(attrs={"property": prop_name})
        if node:
            val = _clean_text(node.get_text(" ", strip=True))
            if val and val not in emp_parts:
                emp_parts.append(val)
    if emp_parts:
        offer.type_poste = ", ".join(emp_parts)

    edu_node = soup.find(attrs={"property": "educationRequirements"})
    if edu_node:
        offer.niveau_etudes = _clean_text(edu_node.get_text(" ", strip=True))

    exp_node = soup.find(attrs={"property": "experienceRequirements"})
    if exp_node:
        offer.experience_requise = _clean_text(exp_node.get_text(" ", strip=True))

    return enrich_offer_metadata(offer, rdfa_tasks=rdfa_tasks, student_filter=student_filter)

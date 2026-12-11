"""
collecteurs/jobboom.py — Source 3 : Jobboom Québec (Catégorie Technologies `_i10lfr` + JSON-LD).
"""

from __future__ import annotations

import time

from bs4 import BeautifulSoup
import requests


def build_jobboom_listing_url(page: int = 1) -> str:
    """Construit l'URL de la catégorie Technologies (_i10lfr) de Jobboom pour la page demandée."""
    return f"https://www.jobboom.com/fr/technologies-medias-numeriques/_i10lfr?sortBy=date&page={max(1, page)}"


def parse_jobboom_listing_html(html_text: str) -> list[str]:
    """Extrait les URLs d'offres TI sur Jobboom dans l'ordre d'affichage (hors commandites)."""
    soup = BeautifulSoup(html_text, "html.parser")
    urls: list[str] = []
    for card in soup.select("div.job_item[data-url]"):
        classes = card.get("class") or []
        if "job_item_sponsorship" in classes:
            continue
        path = str(card.get("data-url", "")).strip()
        if path.startswith("/fr/offre-emploi/"):
            full_u = f"https://www.jobboom.com{path}"
            if full_u not in urls:
                urls.append(full_u)
    return urls


def collect_jobboom_paginated_urls(
    session: requests.Session,
    pages: int = 1,
    delay: float = 0.0,
) -> list[str]:
    """Parcourt jusqu'à `pages` pages de la catégorie TI de Jobboom et agrège les URLs sans doublons."""
    aggregated_urls: list[str] = []
    max_pages = max(1, pages)

    for page_num in range(1, max_pages + 1):
        if page_num > 1 and delay > 0:
            time.sleep(delay)
        jb_url = build_jobboom_listing_url(page=page_num)
        print(f"\n[Source 3 - Jobboom Québec TI] Page {page_num}/{max_pages} : {jb_url}")
        jb_resp = session.get(jb_url, timeout=15)
        jb_resp.raise_for_status()
        page_urls = parse_jobboom_listing_html(jb_resp.text)
        if not page_urls:
            break
        for u in page_urls:
            if u not in aggregated_urls:
                aggregated_urls.append(u)

    return aggregated_urls

"""
collecteurs/jobillico.py — Source 4 : Jobillico Québec (Recherche TI + fiches JSON-LD).
"""

from __future__ import annotations

from bs4 import BeautifulSoup


def parse_jobillico_listing_html(html_text: str) -> list[str]:
    """Extrait les URLs d'offres depuis la page de résultats Jobillico."""
    soup = BeautifulSoup(html_text, "html.parser")
    urls: list[str] = []
    for a_tag in soup.select("a[href*='/fr/offre-d-emploi/']"):
        href = str(a_tag.get("href", "")).split("?")[0].split("#")[0].strip()
        if href.startswith("/fr/offre-d-emploi/"):
            full_u = f"https://www.jobillico.com{href}"
            if full_u not in urls:
                urls.append(full_u)
    return urls

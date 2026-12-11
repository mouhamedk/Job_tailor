"""
collecteurs/__init__.py — Point d'accès unifié aux 5 collecteurs de sources d'offres TI.
"""

from __future__ import annotations

from collecteurs.commun import is_recent_and_valid_offer, parse_json_ld_job_posting, split_recent_offers
from collecteurs.guichet_emplois import (
    build_cnp_search_url,
    collect_guichet_paginated_offers,
    parse_job_detail_html,
    parse_search_results_html,
)
from collecteurs.jobboom import (
    build_jobboom_listing_url,
    collect_jobboom_paginated_urls,
    parse_jobboom_listing_html,
)
from collecteurs.jobillico import parse_jobillico_listing_html
from collecteurs.remotive import fetch_remotive_canada_offers, parse_remotive_job_item
from collecteurs.talent import parse_talent_job_detail_html, parse_talent_search_json_ld

__all__ = [
    "build_cnp_search_url",
    "build_jobboom_listing_url",
    "collect_guichet_paginated_offers",
    "collect_jobboom_paginated_urls",
    "fetch_remotive_canada_offers",
    "is_recent_and_valid_offer",
    "parse_job_detail_html",
    "parse_jobboom_listing_html",
    "parse_jobillico_listing_html",
    "parse_json_ld_job_posting",
    "parse_remotive_job_item",
    "parse_search_results_html",
    "parse_talent_job_detail_html",
    "parse_talent_search_json_ld",
    "split_recent_offers",
]

"""
modele.py — Modèle de données canonique `JobBankOffer` (44 champs) et constantes de chemins.

Chaque offre collectée sur l'une des 5 plateformes (Guichet-Emplois, Jobboom, Talent.com,
Jobillico, Remotive) est normalisée dans cet objet unique avant d'être dédupliquée,
filtrée, exportée ou analysée par l'assistant CV/lettre et la vue Web.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / "cache"
DATA_DIR = BASE_DIR / "data"
DEFAULT_CACHE_TTL_SECONDS = 86400  # 24 heures

GUICHET_BASE_URL = "https://www.guichetemplois.gc.ca"
GUICHET_SEARCH_PATH = "/jobsearch/rechercheemplois"
USER_AGENT = "jobtailor-osullivan/2.0 (projet-session; mamadou)"
DEFAULT_CRAWL_DELAY = 5.0


@dataclass
class JobBankOffer:
    """
    Modèle de données enrichi et unifié pour l'ensemble des 5 sources.
    Zéro donnée inventée : `None` si l'information est absente de l'annonce source.
    """

    id: str
    source_id: str
    url: str
    titre: Optional[str] = None
    titre_employeur: Optional[str] = None
    code_cnp: Optional[str] = None
    cnp_title: Optional[str] = None
    domaine_ti: Optional[str] = None
    entreprise: Optional[str] = None
    lieu: Optional[str] = None
    ville: Optional[str] = None
    region_administrative: Optional[str] = None
    code_postal: Optional[str] = None
    province: str = "QC"
    pays: str = "Canada"
    source: str = "guichet-emplois"
    source_partenaire: Optional[str] = None
    url_partenaire: Optional[str] = None
    date_publication: Optional[str] = None
    date_fin: Optional[str] = None
    type_poste: Optional[str] = None
    modalite: Optional[str] = None
    niveau_etudes: Optional[str] = None
    experience_requise: Optional[str] = None
    niveau_seniorite: Optional[str] = None
    salaire: Optional[str] = None
    salaire_min: Optional[float] = None
    salaire_max: Optional[float] = None
    unite_salaire: Optional[str] = None
    est_stage: bool = False
    statut_stage: str = "not_indicated"
    competences_cles: list[str] = field(default_factory=list)
    missions_cles: list[str] = field(default_factory=list)
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    score_pertinence_dec: int = 0
    http_status: int = 200
    content_hash: Optional[str] = None
    description: Optional[str] = None
    doublons: list[str] = field(default_factory=list)
    nouvelle: bool = False
    origine_cnp: Optional[str] = None
    description_complete: bool = False
    date_extraction: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    # Alias de rétrocompatibilité avec les tests unitaires initiaux
    @property
    def title(self) -> Optional[str]:
        return self.titre

    @title.setter
    def title(self, value: Optional[str]) -> None:
        self.titre = value

    @property
    def employer(self) -> Optional[str]:
        return self.entreprise

    @employer.setter
    def employer(self, value: Optional[str]) -> None:
        self.entreprise = value

    @property
    def location(self) -> Optional[str]:
        return self.lieu

    @location.setter
    def location(self, value: Optional[str]) -> None:
        self.lieu = value

    @property
    def salary(self) -> Optional[str]:
        return self.salaire

    @salary.setter
    def salary(self, value: Optional[str]) -> None:
        self.salaire = value

    @property
    def published_at(self) -> Optional[str]:
        return self.date_publication

    @published_at.setter
    def published_at(self, value: Optional[str]) -> None:
        self.date_publication = value

    @property
    def valid_through(self) -> Optional[str]:
        return self.date_fin

    @valid_through.setter
    def valid_through(self, value: Optional[str]) -> None:
        self.date_fin = value

    @property
    def workplace_mode(self) -> Optional[str]:
        return self.modalite

    @workplace_mode.setter
    def workplace_mode(self, value: Optional[str]) -> None:
        self.modalite = value

    @property
    def employment_type(self) -> Optional[str]:
        return self.type_poste

    @employment_type.setter
    def employment_type(self, value: Optional[str]) -> None:
        self.type_poste = value

    @property
    def education_level(self) -> Optional[str]:
        return self.niveau_etudes

    @education_level.setter
    def education_level(self, value: Optional[str]) -> None:
        self.niveau_etudes = value

    @property
    def origin_partner(self) -> Optional[str]:
        return self.source_partenaire

    @origin_partner.setter
    def origin_partner(self, value: Optional[str]) -> None:
        self.source_partenaire = value

    @property
    def stage_status(self) -> str:
        return self.statut_stage

    @stage_status.setter
    def stage_status(self, value: str) -> None:
        self.statut_stage = value
        self.est_stage = value in ("confirmed_stage", "possible_stage")

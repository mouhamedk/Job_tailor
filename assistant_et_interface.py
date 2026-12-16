"""
Module d'exploration, de filtrage multicritère, d'aide à la candidature (Piste 3 & Piste 4 :
Matching CV .txt/.md/.docx/.json + Audit de lettre de motivation), de conversion au format
commun de la classe (modèle JobOffer de Grégory) et de génération du portail Web interactif
autonome (`portail_ti_jobtailor.html`).

Auteur : Mamadou (Livrable 3 — Bonification inspirée des travaux de Grégory, Kandet, Elvira et Hugo
         et de notre moteur personnel JobTailor_V3).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import html
import io
import json
from pathlib import Path
import re
import time
from typing import Any, Optional
import zipfile
from xml.etree import ElementTree

from collecteurs import is_recent_and_valid_offer
from enrichissement import (
    CNP_2021_TI_DICT,
    NON_TI_TITLE_EXCLUSIONS,
    TECH_PATTERNS,
    _normalize_for_match,
    _strip_accents,
    detect_ti_domain,
    extract_candidate_location,
    extract_education_level,
    extract_experience_and_seniority,
    extract_tech_skills,
    parse_min_experience_years,
)
from modele import JobBankOffer

WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MAX_DOCX_XML_BYTES = 5 * 1024 * 1024  # 5 Mo décompressés max (protection zip-bomb)
MAX_PDF_BYTES = 10 * 1024 * 1024  # 10 Mo max
MAX_PDF_PAGES = 30  # Protection anti-DoS sur les PDF trop longs
PLACEHOLDER_RE = re.compile(r"\[[^\]\n]{2,50}\]|<[^>\n]{2,50}>|\bX{3,}\b|_{4,}|\.{5,}")

SENIORITY_RANK: dict[str, int] = {
    "Étudiant / Stage": 0,
    "Junior / DEC": 1,
    "Intermédiaire": 2,
    "Senior": 3,
}

STOPWORDS_MISSIONS: set[str] = {
    "avec", "dans", "pour", "les", "des", "une", "sur", "par", "aux", "leur", "leurs",
    "vous", "nous", "votre", "notre", "cette", "ainsi", "plus", "etre", "avoir", "faire",
    "autres", "autre", "selon", "entre", "comme", "tous", "toutes", "toute", "tout",
    "sont", "elle", "elles", "ils", "mais", "donc", "afin", "aussi", "lors", "chez",
    "travail", "poste", "emploi", "offre", "taches", "equipe", "entreprise", "client",
    "clients", "mettre", "effectuer", "assurer", "realiser", "permettre", "utiliser",
    "participer", "contribuer", "collaborer",
}

EMPLOYER_GENERIC_WORDS: set[str] = {
    "les", "des", "the", "and", "inc", "ltee", "ltd", "cie", "enr", "corp", "corporation",
    "groupe", "group", "technologies", "technologie", "solutions", "services", "service",
    "conseils", "consultants", "canada", "quebec", "montreal", "international", "systemes",
    "systems", "informatique",
}


# ==============================================================================
# 1. Filtre de fraîcheur et validité 2026 (importé de `collecteurs.commun`)
# ==============================================================================


# ==============================================================================
# 2. Filtrage multicritère hors ligne (inspiré de Kandet & Elvira)
# ==============================================================================
def filter_offers(
    offers: list[JobBankOffer],
    ville: Optional[str] = None,
    region: Optional[str] = None,
    domaine: Optional[str] = None,
    code_cnp: Optional[str] = None,
    techno: Optional[str] = None,
    seniorite: Optional[str] = None,
    source: Optional[str] = None,
    stages_only: bool = False,
    salaire_min: Optional[float] = None,
    unite_salaire: Optional[str] = None,
    modalite: Optional[str] = None,
    search_query: Optional[str] = None,
    recent_only: bool = True,
) -> list[JobBankOffer]:
    """Filtre une liste d'offres TI hors ligne selon les critères fournis (insensible aux accents/casse)."""
    result: list[JobBankOffer] = []

    v_norm = _normalize_for_match(ville) if ville else ""
    r_norm = _normalize_for_match(region) if region else ""
    d_norm = _normalize_for_match(domaine) if domaine else ""
    cnp_norm = (code_cnp or "").strip()
    t_norm = _strip_accents(techno.lower().strip()) if techno else ""
    s_norm = _normalize_for_match(seniorite) if seniorite else ""
    src_norm = _normalize_for_match(source) if source else ""
    u_norm = _strip_accents(unite_salaire.lower().strip()) if unite_salaire else ""
    mod_norm = _normalize_for_match(modalite) if modalite else ""
    q_norm = _normalize_for_match(search_query) if search_query else ""

    for off in offers:
        if recent_only and not is_recent_and_valid_offer(off):
            continue
        if stages_only and not off.est_stage:
            continue
        if v_norm and v_norm not in _normalize_for_match(f"{off.ville or ''} {off.lieu or ''}"):
            continue
        if r_norm and r_norm not in _normalize_for_match(off.region_administrative or ""):
            continue
        if d_norm and d_norm not in _normalize_for_match(off.domaine_ti or ""):
            continue
        if cnp_norm and (off.code_cnp or "") != cnp_norm:
            continue
        if src_norm and src_norm not in _normalize_for_match(off.source):
            continue
        if s_norm and s_norm not in _normalize_for_match(off.niveau_seniorite or ""):
            continue
        if mod_norm and mod_norm not in _normalize_for_match(off.modalite or ""):
            continue
        if t_norm:
            skills_joined = _strip_accents(" ".join(off.competences_cles or []).lower())
            if t_norm not in skills_joined:
                continue
        if q_norm:
            haystack = _normalize_for_match(
                " ".join(
                    [
                        off.titre or "",
                        off.titre_employeur or "",
                        off.entreprise or "",
                        off.ville or "",
                        off.region_administrative or "",
                        " ".join(off.competences_cles or []),
                        off.description or "",
                    ]
                )
            )
            if q_norm not in haystack:
                continue
        if salaire_min is not None:
            if off.salaire_min is None:
                continue
            if u_norm and u_norm not in _strip_accents((off.unite_salaire or "").lower()):
                continue
            if (off.salaire_max or off.salaire_min) < salaire_min:
                continue

        result.append(off)

    return result


# ==============================================================================
# 3. Aide à la candidature : Lecture CV (.txt, .md, .docx, .json) & Matching ATS
# ==============================================================================
@dataclass
class CandidateCVProfile:
    """Profil candidat extrait d'un fichier CV (.txt, .md, .docx ou .json JobTailor_V3)."""

    raw_text: str
    competences: list[str]
    domaine_principal: str
    niveau_seniorite: str
    experience_mentionnee: Optional[str]
    cherche_stage: bool
    langues: list[str] = field(default_factory=list)
    niveau_etudes: str = "Non précisé dans le CV"
    ville_detectee: Optional[str] = None
    region_detectee: Optional[str] = None
    annees_experience: Optional[float] = None
    est_etudiant_ou_finissant: bool = False
    preuves_experience: Optional[list[str]] = None


@dataclass
class OfferCVMatchResult:
    """Résultat de correspondance CV/offre (0-100) entre un CV et une offre TI."""

    offer: JobBankOffer
    score_ats: int
    competences_communes: list[str] = field(default_factory=list)
    competences_manquantes: list[str] = field(default_factory=list)
    raisons_score: list[str] = field(default_factory=list)
    suggestions_adaptation_cv: list[str] = field(default_factory=list)
    eligible: bool = True
    motif_exclusion: Optional[str] = None


@dataclass
class CoverLetterAuditResult:
    """Diagnostic déterministe d'une lettre de motivation face à une offre TI."""

    offer_id: str
    offer_title: str
    employer: str
    word_count: int
    mentionne_employeur: bool
    mentionne_titre: bool
    structure_vous_moi_nous: bool
    technologies_citees: list[str] = field(default_factory=list)
    technologies_manquantes: list[str] = field(default_factory=list)
    mots_cles_missions_manquants: list[str] = field(default_factory=list)
    zones_a_remplir_oubliees: list[str] = field(default_factory=list)
    conseils: list[str] = field(default_factory=list)


@dataclass
class TailoredCVPlan:
    """Plan concret et traçable d'adaptation d'un CV vers une offre TI précise (0 invention)."""

    offer_id: str
    offer_title: str
    employer: str
    score_ats: int
    titre_suggere: str
    accroche_suggeree: str
    competences_a_remonter: list[str] = field(default_factory=list)
    competences_cv_complementaires: list[str] = field(default_factory=list)
    competences_manquantes_honnetes: list[str] = field(default_factory=list)
    reformulations_star: list[str] = field(default_factory=list)
    checklist_ats: list[str] = field(default_factory=list)
    cv_adapte_markdown: str = ""


@dataclass
class TailoredCoverLetter:
    """Lettre de motivation personnalisée ou révisée (Vous / Moi / Nous) ancrée dans le CV réel."""

    offer_id: str
    offer_title: str
    employer: str
    mode: str
    lettre_texte: str
    elements_cv_utilises: list[str] = field(default_factory=list)
    alertes_honnetete: list[str] = field(default_factory=list)
    audit_avant: Optional[CoverLetterAuditResult] = None
    audit_apres: Optional[CoverLetterAuditResult] = None


def _normalize_cv_document_text(raw_text: str) -> str:
    """
    Assainit le texte extrait d'un CV (.pdf, .docx, .md, .txt) :
    - recolle les mots coupés par trait d'union en fin de ligne PDF (`développe-\\nment` -> `développement`)
    - unifie les sauts de ligne et espaces multiples tout en préservant les sections et puces.
    """
    if not raw_text:
        return ""
    txt = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    txt = txt.replace("\u00a0", " ").replace("\u202f", " ").replace("\t", " ")
    # Recolle les coupures syllabiques en bout de ligne sans toucher aux tirets de liste ni aux `---`
    txt = re.sub(r"([A-Za-zÀ-ÿ0-9])-\s*\n\s*([A-Za-zÀ-ÿ0-9])", r"\1\2", txt)
    cleaned_lines = [re.sub(r" {2,}", " ", ln).strip() for ln in txt.split("\n")]
    return "\n".join(cleaned_lines).strip()


def extract_text_from_docx_bytes(raw_bytes: bytes) -> str:
    """Extrait le texte d'un document Word `.docx` en lecture bornée (protection zip-bomb)."""
    if len(raw_bytes) > MAX_PDF_BYTES:
        raise ValueError("Le fichier .docx dépasse la taille maximale autorisée (10 Mo).")
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            info = zf.getinfo("word/document.xml")
            if info.file_size > MAX_DOCX_XML_BYTES:
                raise ValueError("Contenu XML .docx trop volumineux (> 5 Mo).")
            chunks_xml: list[bytes] = []
            total_read = 0
            with zf.open("word/document.xml") as doc_stream:
                while True:
                    block = doc_stream.read(65536)
                    if not block:
                        break
                    total_read += len(block)
                    if total_read > MAX_DOCX_XML_BYTES:
                        raise ValueError("Contenu XML .docx trop volumineux (> 5 Mo décompressés).")
                    chunks_xml.append(block)
            root = ElementTree.fromstring(b"".join(chunks_xml))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as exc:
        raise ValueError("Le fichier fourni n'est pas un document Word (.docx) valide.") from exc

    paragraphs: list[str] = []
    for p_node in root.iter(WORD_NS + "p"):
        chunks: list[str] = []
        for node in p_node.iter():
            if node.tag == WORD_NS + "t" and node.text:
                chunks.append(node.text)
            elif node.tag == WORD_NS + "tab":
                chunks.append(" ")
            elif node.tag in (WORD_NS + "br", WORD_NS + "cr"):
                chunks.append("\n")
        if chunks:
            paragraphs.append("".join(chunks))
    return _normalize_cv_document_text("\n".join(paragraphs))


def extract_text_from_pdf_bytes(raw_bytes: bytes) -> str:
    """Extrait le texte d'un fichier `.pdf` via `pypdf` (avec message explicite si PDF scanné)."""
    if len(raw_bytes) > MAX_PDF_BYTES:
        raise ValueError("Le fichier .pdf dépasse la taille maximale autorisée (10 Mo).")
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ValueError("Bibliothèque 'pypdf' absente : exécutez 'pip install -r requirements.txt'.") from exc

    try:
        reader = PdfReader(io.BytesIO(raw_bytes))
        if len(reader.pages) > MAX_PDF_PAGES:
            raise ValueError(f"Le fichier .pdf dépasse la limite autorisée ({MAX_PDF_PAGES} pages maximum).")
        pages_txt = [(page.extract_text() or "").strip() for page in reader.pages]
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Impossible de lire le fichier PDF : {exc}") from exc

    combined = _normalize_cv_document_text("\n\n".join(p for p in pages_txt if p))
    if not combined:
        raise ValueError("Aucun texte extractible dans ce PDF (il s'agit peut-être d'un PDF scanné en image).")
    return combined


def read_cv_document(path: Path) -> str:
    """
    Lit le texte d'un CV ou d'une lettre aux formats `.txt`, `.md`, `.pdf`, `.docx` ou `.json`.
    """
    if not path.is_file():
        raise FileNotFoundError(f"Fichier introuvable : {path}")

    suffix = path.suffix.lower()
    if suffix in {".txt", ".md"}:
        raw_bytes = path.read_bytes()
        try:
            return _normalize_cv_document_text(raw_bytes.decode("utf-8-sig"))
        except UnicodeDecodeError:
            return _normalize_cv_document_text(raw_bytes.decode("cp1252", errors="replace"))

    if suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        return json.dumps(data, ensure_ascii=False, indent=2)

    if suffix == ".docx":
        return extract_text_from_docx_bytes(path.read_bytes())

    if suffix == ".pdf":
        return extract_text_from_pdf_bytes(path.read_bytes())

    raise ValueError(
        f"Format '{suffix}' non pris en charge hors ligne. "
        "Veuillez fournir votre document en .pdf, .docx, .txt, .md ou .json."
    )


def build_candidate_profile_from_text(cv_text: str) -> CandidateCVProfile:
    """Construit le profil candidat (`CandidateCVProfile`) sans inventer de diplôme ni de séniorité."""
    cv_text = _normalize_cv_document_text(cv_text)
    norm = _strip_accents(cv_text.lower())
    skills = extract_tech_skills(cv_text)

    wants_stage = bool(
        re.search(
            r"\b(?:recherche|cherche|disponible\s+pour|objectif|cible)\b[^.]{0,60}\b(?:stage|stagiaire|internship|intern)\b"
            r"|\b(?:stagiaire\s+en\s+informatique|etudiant\w*\s+au\s+dec)\b",
            norm,
        )
    )
    exp_str, seniority = extract_experience_and_seniority(
        title="Stagiaire" if wants_stage else cv_text[:120],
        description=cv_text,
        est_stage=wants_stage,
        default_seniority="Non précisé dans le CV",
    )
    has_ti_signal = bool(
        skills
        or re.search(
            r"\b(?:informatique|developp\w*|programmeur\w*|analyste|systeme|reseau\w*|cybersecurit\w*|devops|cloud|donnees|data|logiciel|web|software|developer|helpdesk|support\s+technique|ti)\b",
            norm,
        )
    )
    dom = detect_ti_domain(cv_text[:200], description=cv_text, competences=skills) if has_ti_signal else "Aucun domaine TI détecté"

    langs: list[str] = []
    if re.search(r"\b(?:francais|french|bilingue|bilingual)\b", norm):
        langs.append("Français")
    if re.search(r"\b(?:anglais|english|bilingue|bilingual)\b", norm):
        langs.append("Anglais")

    edu = _extract_candidate_highest_education(cv_text)
    ville_det, region_det = extract_candidate_location(cv_text)

    is_student_or_grad = bool(
        wants_stage
        or re.search(
            r"\b(?:etudiant\w*\s+finissant\w*|etudiant\w*\s+au\s+dec|finissant\w*\s+au\s+dec|"
            r"nouveau\w*\s+diplome\w*|fraichement\s+diplome\w*|stage\s+de\s+fin\s+d['’\s]*etudes)\b",
            norm,
        )
    )
    explicit_cv_years = parse_min_experience_years(None, description=cv_text, est_stage=False)
    if explicit_cv_years is not None:
        cand_years: Optional[float] = explicit_cv_years
    elif is_student_or_grad:
        cand_years = 0.0
    else:
        cand_years = parse_min_experience_years(exp_str, description=None, est_stage=False)

    _, preuves_cv = _extract_candidate_header_and_evidence(cv_text)

    return CandidateCVProfile(
        raw_text=cv_text,
        competences=skills,
        domaine_principal=dom,
        niveau_seniorite=seniority,
        experience_mentionnee=exp_str,
        cherche_stage=wants_stage,
        langues=langs,
        niveau_etudes=edu,
        ville_detectee=ville_det,
        region_detectee=region_det,
        annees_experience=cand_years,
        est_etudiant_ou_finissant=is_student_or_grad,
        preuves_experience=preuves_cv,
    )


def _extract_candidate_highest_education(cv_text: str) -> str:
    """Extrait le plus haut diplôme détenu ou en cours dans un CV (sans confondre DEC + Bac avec « DEC seulement »)."""
    if not cv_text:
        return "Non précisé dans le CV"
    norm = _strip_accents(cv_text.lower())
    if re.search(r"\b(?:doctorat|phd)\b", norm):
        return "Universitaire (Doctorat / PhD)"
    if re.search(r"\b(?:maitrise|master|m\.sc)\b", norm):
        return "Universitaire (Maîtrise / Master)"
    if re.search(r"\b(?:baccalaureat|bachelor|b\.sc|b\.ing|computer\s+science|genie\s+informatique|genie\s+logiciel)\b", norm):
        return "Universitaire (Baccalauréat)"
    if re.search(r"\b(?:dec|collegial|aec|cegep)\b", norm):
        return "Collégial (DEC / AEC)"
    if re.search(r"\b(?:dep|diplome\s+d\s*etudes\s+professionnelles)\b", norm):
        return "Professionnel (DEP)"
    return extract_education_level(None, cv_text) or "Non précisé dans le CV"


def _education_rank(edu_label: Optional[str], *, highest: bool = False) -> Optional[int]:
    """
    Convertit un libellé d'études en rang numérique (0=DEP, 1=DEC/Collégial, 2=Bac, 3=Maîtrise, 4=Doctorat).
    - `highest=False` (offre d'emploi) : rang minimal accepté (ex. « DEC ou Baccalauréat » -> 1).
    - `highest=True` (candidat CV) : plus haut diplôme obtenu (ex. « Universitaire (Baccalauréat) » -> 2).
    """
    if not edu_label:
        return None
    norm = _strip_accents(edu_label.lower().strip())
    if not norm or "non precise" in norm:
        return None
    ranks: list[int] = []
    if re.search(r"\b(?:doctorat|phd)\b", norm):
        ranks.append(4)
    if re.search(r"\b(?:maitrise|master)\b", norm):
        ranks.append(3)
    if re.search(r"\b(?:baccalaureat|bachelor)\b", norm) or ("universit" in norm and "non universit" not in norm):
        ranks.append(2)
    if re.search(r"\b(?:dec|collegial|aec|cegep|non\s+universitaire|college)\b", norm):
        ranks.append(1)
    if re.search(r"\b(?:dep|secondaire|professionnel)\b", norm):
        ranks.append(0)
    if not ranks:
        return None
    return max(ranks) if highest else min(ranks)


METRO_NEIGHBOR_REGIONS: dict[str, frozenset[str]] = {
    "Capitale-Nationale": frozenset({"Capitale-Nationale", "Chaudière-Appalaches"}),
    "Chaudière-Appalaches": frozenset({"Chaudière-Appalaches", "Capitale-Nationale"}),
    "Montréal": frozenset({"Montréal", "Laval", "Montérégie", "Laurentides", "Lanaudière"}),
    "Laval": frozenset({"Laval", "Montréal", "Laurentides", "Lanaudière", "Montérégie"}),
    "Montérégie": frozenset({"Montérégie", "Montréal", "Laval", "Estrie", "Centre-du-Québec"}),
    "Laurentides": frozenset({"Laurentides", "Laval", "Montréal", "Lanaudière"}),
    "Lanaudière": frozenset({"Lanaudière", "Laval", "Montréal", "Laurentides"}),
}


def _is_remote_offer(offer: JobBankOffer) -> bool:
    mod_norm = _strip_accents((offer.modalite or "").lower())
    lieu_norm = _strip_accents((offer.lieu or "").lower())
    return (
        mod_norm == "teletravail"
        or "teletravail" in lieu_norm
        or "remote" in lieu_norm
        or (offer.region_administrative == "Hors QC / Télétravail" and mod_norm != "sur place")
    )


def match_cv_with_offer(
    profile: CandidateCVProfile,
    offer: JobBankOffer,
    *,
    region_filter: Optional[str] = None,
    zone_mode: str = "auto",
    target_type: str = "auto",
) -> OfferCVMatchResult:
    """
    Calcule le score d'adéquation mots-clés & profil (0 à 100) ET vérifie l'éligibilité
    réelle du candidat (expérience exigée en années, séniorité, diplôme, statut stage/emploi et zone géographique).
    """
    off_skills = list(offer.competences_cles or [])
    cand_set = {s.lower(): s for s in profile.competences}

    shared = [s for s in off_skills if s.lower() in cand_set]
    missing = [s for s in off_skills if s.lower() not in cand_set]
    reasons: list[str] = []
    exclusion_reasons: list[str] = []

    title_norm = _normalize_for_match(offer.titre_employeur or offer.titre)
    if NON_TI_TITLE_EXCLUSIONS.search(title_norm):
        exclusion_reasons.append("Intitulé hors cible praticien TI (ex. enseignement)")

    evidence_lines = (
        profile.preuves_experience
        if profile.preuves_experience is not None
        else _extract_candidate_header_and_evidence(profile.raw_text)[1]
    )
    raw_norm = _strip_accents(profile.raw_text.lower())
    has_profile_context = bool(
        evidence_lines
        or profile.experience_mentionnee
        or re.search(
            r"\b(?:etudiant\w*|stage|projet\w*|realisation\w*|experience\w*|developp\w*|concu\w*|administre\w*|dec|aec|baccalaureat|diplome|formation|cree|deploi\w*)\b",
            raw_norm,
        )
    )

    # 1. Score Technologies & Compétences (sur 52 points)
    if not profile.competences:
        tech_points = 0.0
        reasons.append("Aucune compétence TI détectée dans le CV (0 pt technique)")
        exclusion_reasons.append("Aucune compétence TI détectée dans le CV")
    elif off_skills:
        coverage_ratio = len(shared) / len(off_skills)
        volume_bonus = min(len(shared), 4) / 4.0
        tech_points = 52.0 * (0.60 * coverage_ratio + 0.40 * volume_bonus)
        if len(off_skills) == 1:
            tech_points *= 0.80
        elif len(off_skills) == 2:
            tech_points *= 0.90
        reasons.append(f"Technologies en commun : {len(shared)}/{len(off_skills)}")
        if len(shared) == 0 and not (profile.cherche_stage and offer.est_stage):
            exclusion_reasons.append("Aucune technologie commune avec l'offre")
    else:
        if len(profile.competences) >= 3 and ((profile.cherche_stage and offer.est_stage) or offer.domaine_ti == profile.domaine_principal):
            tech_points = 34.0
            reasons.append("Offre TI généraliste (sans outil imposé) compatible avec votre bagage technique")
        else:
            tech_points = 16.0
            reasons.append("L'offre ne liste pas de technos précises (score technique neutre)")

    # 2. Preuves concrètes de projets/expérience/parcours (sur 13 points)
    if len(evidence_lines) >= 2:
        substance_points = 13.0
        reasons.append("Preuves concrètes de projets ou d'expérience présentes dans le CV")
    elif len(evidence_lines) == 1 or has_profile_context:
        substance_points = 7.0
    else:
        substance_points = 0.0

    # 3. Score Domaine TI (sur 15 points)
    if profile.domaine_principal == "Aucun domaine TI détecté":
        domain_points = 0.0
    elif offer.domaine_ti == profile.domaine_principal:
        domain_points = 15.0
        reasons.append(f"Domaine TI aligné ({offer.domaine_ti})")
    elif {offer.domaine_ti, profile.domaine_principal} <= {"tech_backend", "tech_frontend", "devops_cloud", "data_ia"}:
        domain_points = 9.0
    else:
        domain_points = 4.0

    # 4. Score Niveau de séniorité & Années d'expérience (sur 20 points)
    off_rank = SENIORITY_RANK.get(offer.niveau_seniorite or "Intermédiaire", 2)
    min_off_yrs = parse_min_experience_years(offer.experience_requise, offer.description, est_stage=offer.est_stage)
    is_student_candidate = bool(
        profile.cherche_stage
        or profile.est_etudiant_ou_finissant
        or (profile.niveau_seniorite == "Étudiant / Stage" and (profile.annees_experience or 0.0) < 1.0)
    )

    if profile.niveau_seniorite == "Non précisé dans le CV":
        level_points = 4.0 if profile.competences else 0.0
        reasons.append("Séniorité / expérience TI non précisée dans le CV")
        if off_rank >= 2 or (min_off_yrs is not None and min_off_yrs >= 1.0):
            exclusion_reasons.append(
                f"Expérience requise ({offer.experience_requise or offer.niveau_seniorite}) non démontrée dans le CV"
            )
    else:
        cand_rank = SENIORITY_RANK.get(profile.niveau_seniorite, 1)
        diff = off_rank - cand_rank
        if diff <= 0:
            level_points = 20.0
            reasons.append(f"Niveau accessible ({offer.niveau_seniorite})")
        elif diff == 1:
            level_points = 11.0
            reasons.append(f"Niveau un cran au-dessus ({offer.niveau_seniorite})")
        elif diff == 2:
            level_points = 3.0
            reasons.append(f"Niveau exigeant ({offer.niveau_seniorite})")
        else:
            level_points = 0.0
            reasons.append(f"Niveau très exigeant ({offer.niveau_seniorite})")

    total_score = int(round(tech_points + substance_points + domain_points + level_points))

    # Contrôle strict des années d'expérience exigées vs expérience du candidat
    if is_student_candidate:
        if not offer.est_stage:
            if min_off_yrs is not None and min_off_yrs >= 1.0:
                exp_lbl = offer.experience_requise or f"{min_off_yrs:g} an(s)"
                total_score -= 18
                reasons.append(f"Expérience exigée ({exp_lbl}) incompatible avec un profil aux études / finissant (-18 pts)")
                exclusion_reasons.append(f"Exige {exp_lbl} d'expérience (profil étudiant / finissant)")
            if off_rank >= 3:
                total_score -= 16
                reasons.append("Poste Senior incompatible avec une recherche de stage / débutant (-16 pts)")
                exclusion_reasons.append("Niveau Senior incompatible avec un profil étudiant / finissant")
            elif off_rank == 2:
                total_score -= 10
                reasons.append("Poste Intermédiaire non affiché comme stage (-10 pts)")
                exclusion_reasons.append("Niveau Intermédiaire incompatible avec un profil étudiant / finissant")
        else:
            total_score = min(100, total_score + 14)
            reasons.append("Bonus Stage confirmé (+14 pts)")
    else:
        if offer.est_stage:
            total_score -= 20
            reasons.append("Offre de stage étudiant alors que votre profil ne mentionne pas de recherche de stage (-20 pts)")
            exclusion_reasons.append("Stage réservé aux étudiants")
        if profile.annees_experience is not None and min_off_yrs is not None and min_off_yrs > (profile.annees_experience + 0.25):
            exp_lbl = offer.experience_requise or f"{min_off_yrs:g} ans"
            total_score -= 18
            reasons.append(
                f"Expérience exigée supérieure ({exp_lbl} vs {profile.annees_experience:g} an(s) détecté(s) dans votre CV, -18 pts)"
            )
            exclusion_reasons.append(f"Exige {exp_lbl} d'expérience (votre CV indique {profile.annees_experience:g} an(s))")
        if profile.niveau_seniorite != "Non précisé dans le CV":
            cand_rank_chk = SENIORITY_RANK.get(profile.niveau_seniorite, 1)
            cand_yrs_val = profile.annees_experience if profile.annees_experience is not None else 0.0
            if (
                off_rank - cand_rank_chk >= 2
                or (cand_rank_chk <= 1 and cand_yrs_val < 2.0 and off_rank >= 2)
                or (off_rank >= 3 and (cand_rank_chk < 3 and cand_yrs_val < 4.5))
            ):
                total_score -= 15
                exclusion_reasons.append(f"Niveau {offer.niveau_seniorite} trop élevé pour un profil {profile.niveau_seniorite}")

    # Filtre explicite de type de poste demandé par l'utilisateur
    if target_type == "stages" and not offer.est_stage:
        exclusion_reasons.append("Filtre actif : stages uniquement")
    elif target_type == "junior" and offer.niveau_seniorite not in ("Étudiant / Stage", "Junior / DEC"):
        exclusion_reasons.append("Filtre actif : stages et postes Junior / DEC uniquement")

    # 5. Alignement du niveau d'études (DEC vs Baccalauréat / Maîtrise)
    cand_edu_rank = _education_rank(profile.niveau_etudes, highest=True)
    off_edu_rank = _education_rank(offer.niveau_etudes, highest=False)
    if cand_edu_rank is None and off_edu_rank is not None and off_edu_rank >= 2:
        has_equiv_exp = not is_student_candidate and (profile.annees_experience or 0.0) >= 3.0
        if not has_equiv_exp:
            total_score -= 14
            reasons.append(f"Diplôme requis ({offer.niveau_etudes}) non mentionné dans le CV (-14 pts)")
            exclusion_reasons.append(f"Diplôme supérieur requis ({offer.niveau_etudes})")
    elif cand_edu_rank is not None and off_edu_rank is not None:
        if off_edu_rank > cand_edu_rank:
            equiv_ok = bool(
                re.search(
                    r"equival",
                    _strip_accents(f"{offer.niveau_etudes or ''} {(offer.description or '')[:500]}".lower()),
                )
            )
            has_equiv_exp = not is_student_candidate and (profile.annees_experience or 0.0) >= 2.0
            if equiv_ok and has_equiv_exp:
                penalty = 6
                total_score -= penalty
                reasons.append(
                    f"Études demandées : {offer.niveau_etudes} (équivalence d'expérience possible, -{penalty} pts)"
                )
            else:
                penalty = 14
                total_score -= penalty
                reasons.append(
                    f"Diplôme supérieur requis : {offer.niveau_etudes} (écart avec votre {profile.niveau_etudes}, -{penalty} pts)"
                )
                exclusion_reasons.append(f"Diplôme supérieur requis ({offer.niveau_etudes})")
        else:
            total_score = min(100, total_score + 4)
            reasons.append(f"Formation compatible ({offer.niveau_etudes})")

    # 6. Alignement géographique (ville/région détectée dans le CV ou filtre manuel)
    active_region = (region_filter or "").strip() or (profile.region_detectee if zone_mode != "all" else None)
    if active_region:
        is_rem = _is_remote_offer(offer)
        off_reg = (offer.region_administrative or "").strip()
        neighbors = METRO_NEIGHBOR_REGIONS.get(active_region, frozenset({active_region}))
        if off_reg == active_region:
            total_score = min(100, total_score + 8)
            reasons.append(f"Localisation dans votre région ({offer.ville or active_region}, +8 pts)")
        elif is_rem:
            total_score = min(100, total_score + 6)
            reasons.append("Accessible depuis votre région en Télétravail (+6 pts)")
        elif zone_mode != "strict_region" and off_reg in neighbors:
            total_score = min(100, total_score + 4)
            reasons.append(f"Région voisine accessible ({offer.ville or off_reg}, +4 pts)")
        else:
            total_score -= 14
            loc_lbl = offer.ville or off_reg or offer.lieu or "Autre région"
            reasons.append(f"Hors de votre zone géographique ({loc_lbl} vs {active_region}, -14 pts)")
            if zone_mode in ("auto", "strict_region"):
                exclusion_reasons.append(f"Hors zone géographique ({loc_lbl} vs {active_region})")

    # Garde-fous anti-remplissage / profil vide
    if profile.competences and substance_points == 0.0:
        if total_score > 48:
            total_score = 48
        reasons.append("Mots-clés sans contexte d'expérience ou de projet (plafonné à 48/100)")
    elif not profile.competences and not evidence_lines:
        total_score = min(total_score, 10)
        reasons.append("Aucune compétence TI ni preuve vérifiable détectée")

    total_score = max(0, min(100, total_score))

    # Suggestions concrètes d'adaptation du CV (0 invention / 0 hallucination)
    suggestions: list[str] = []
    target_title = offer.titre_employeur or offer.titre or "ce poste"
    if shared:
        suggestions.append(
            f"Mettez en évidence en haut de votre CV vos compétences vérifiées demandées par l'offre : {', '.join(shared[:6])}."
        )
    if missing:
        suggestions.append(
            f"Compétences demandées absentes de votre CV (Gap Analysis) : {', '.join(missing[:5])}. "
            "Si vous les avez pratiquées en projet académique ou personnel, ajoutez-les avec une preuve concrète ; sinon, ne les inventez jamais."
        )
    if offer.missions_cles:
        suggestions.append(
            f"Orientez vos puces d'expérience (méthode STAR) vers la mission clé de l'offre : « {offer.missions_cles[0]} »."
        )
    else:
        suggestions.append(
            f"Adaptez votre titre de profil CV en mentionnant l'intitulé « {target_title} » ({offer.code_cnp} - {offer.domaine_ti})."
        )

    is_eligible = len(exclusion_reasons) == 0
    return OfferCVMatchResult(
        offer=offer,
        score_ats=total_score,
        competences_communes=shared,
        competences_manquantes=missing,
        raisons_score=reasons,
        suggestions_adaptation_cv=suggestions,
        eligible=is_eligible,
        motif_exclusion=exclusion_reasons[0] if exclusion_reasons else None,
    )


def match_cv_against_offers_detailed(
    cv_text: str,
    offers: list[JobBankOffer],
    top_n: int = 10,
    *,
    strict_eligibility: bool = True,
    region_filter: Optional[str] = None,
    zone_mode: str = "auto",
    target_type: str = "auto",
) -> tuple[CandidateCVProfile, list[OfferCVMatchResult], dict[str, Any]]:
    """
    Analyse un CV face aux offres actives, filtre les incohérences de profil / expérience / diplôme / zone
    lorsque `strict_eligibility=True`, et retourne `(profile, matches, diagnostics)`.
    """
    t0 = time.perf_counter()
    profile = build_candidate_profile_from_text(cv_text)
    active_offers = [off for off in offers if is_recent_and_valid_offer(off)]

    effective_zone_mode = zone_mode if (region_filter or profile.region_detectee) else "all"
    all_evals = [
        match_cv_with_offer(
            profile,
            off,
            region_filter=region_filter,
            zone_mode=effective_zone_mode,
            target_type=target_type,
        )
        for off in active_offers
    ]

    exclusions_by_cat: dict[str, int] = {}
    for ev in all_evals:
        if not ev.eligible and ev.motif_exclusion:
            reason_txt = ev.motif_exclusion
            if "zone géographique" in reason_txt:
                cat = "Hors de votre zone géographique"
            elif "Stage réservé" in reason_txt or "Filtre actif" in reason_txt:
                cat = reason_txt
            elif "Diplôme supérieur" in reason_txt:
                cat = "Diplôme supérieur requis"
            elif "Aucune technologie commune" in reason_txt:
                cat = "Aucune technologie commune"
            elif "Intitulé hors cible" in reason_txt:
                cat = "Rôle hors cible (enseignement / hors TI)"
            else:
                cat = "Expérience ou séniorité trop élevée pour votre profil"
            exclusions_by_cat[cat] = exclusions_by_cat.get(cat, 0) + 1

    retained = [m for m in all_evals if m.eligible] if strict_eligibility else list(all_evals)
    retained.sort(
        key=lambda m: (
            1 if m.eligible else 0,
            1 if (profile.cherche_stage and m.offer.est_stage) else 0,
            m.score_ats,
            len(m.competences_communes),
            m.offer.score_pertinence_dec,
        ),
        reverse=True,
    )
    limited = retained[: max(1, top_n)]
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    active_reg_lbl = (region_filter or "").strip() or (
        f"{profile.ville_detectee + ' — ' if profile.ville_detectee else ''}{profile.region_detectee}"
        if (profile.region_detectee and effective_zone_mode != "all")
        else "Toutes les régions du Québec / Canada"
    )
    diagnostics: dict[str, Any] = {
        "duree_analyse_ms": elapsed_ms,
        "total_offres_analysees": len(active_offers),
        "offres_eligibles_total": sum(1 for m in all_evals if m.eligible),
        "offres_ecartees_total": sum(1 for m in all_evals if not m.eligible),
        "offres_affichees": len(limited),
        "plafond_top_n": max(1, top_n),
        "strict_eligibility": strict_eligibility,
        "zone_appliquee": active_reg_lbl,
        "zone_mode": effective_zone_mode,
        "target_type": target_type,
        "exclusions_par_categorie": exclusions_by_cat,
    }
    return profile, limited, diagnostics


def match_cv_against_offers(
    cv_text: str,
    offers: list[JobBankOffer],
    top_n: int = 10,
    *,
    strict_eligibility: bool = False,
    region_filter: Optional[str] = None,
    zone_mode: str = "all",
    target_type: str = "auto",
) -> tuple[CandidateCVProfile, list[OfferCVMatchResult]]:
    """Compare un CV à l'ensemble des offres TI et retourne `(profile, matches)`."""
    profile, matches, _ = match_cv_against_offers_detailed(
        cv_text,
        offers,
        top_n=top_n,
        strict_eligibility=strict_eligibility,
        region_filter=region_filter,
        zone_mode=zone_mode,
        target_type=target_type,
    )
    return profile, matches


# ==============================================================================
# 4. Audit de Lettre de Motivation (Méthode Vous / Moi / Nous + Mots-clés offre)
# ==============================================================================
def audit_cover_letter(
    letter_text: str,
    offer: JobBankOffer,
    cv_text: Optional[str] = None,
) -> CoverLetterAuditResult:
    """
    Vérifie une lettre de motivation par rapport à une offre TI précise :
    - Mention de l'employeur et du titre du poste
    - Présence des technologies de l'offre (en distinguant celles présentes dans le CV)
    - Mots-clés des missions clés (`missions_cles`)
    - Structure Vous / Moi / Nous (`JobTailor_V3`) et absence de crochets oubliés (`[nom du poste]`, `XXX`).
    """
    words = re.findall(r"\w+(?:['’]\w+)?", letter_text)
    word_count = len(words)
    letter_norm = _normalize_for_match(letter_text)
    letter_tokens = set(letter_norm.split())
    letter_stems = {w[:5] for w in letter_tokens if len(w) >= 4}

    # 1. Mention de l'employeur (mots distinctifs hors Inc, Ltée, Solutions, Technologies...)
    emp_name = offer.entreprise or ""
    emp_tokens = [
        w for w in _normalize_for_match(emp_name).split()
        if len(w) >= 3 and w not in EMPLOYER_GENERIC_WORDS
    ]
    if not emp_tokens:
        emp_tokens = [w for w in _normalize_for_match(emp_name).split() if len(w) >= 3]
    mentionne_employeur = any(w in letter_tokens for w in emp_tokens) if emp_tokens else True

    # 2. Mention du titre du poste (au moins la moitié des racines significatives du titre)
    raw_title = offer.titre_employeur or offer.titre or ""
    clean_title = re.sub(r"/[^\s/]+", "", raw_title)
    title_words = [
        w for w in _normalize_for_match(clean_title).split()
        if len(w) >= 4 and w not in STOPWORDS_MISSIONS
    ]
    if title_words:
        matched_t = sum(1 for w in title_words if w[:5] in letter_stems)
        mentionne_titre = (matched_t * 2) >= len(title_words)
    else:
        mentionne_titre = True

    # 3. Technologies citées vs manquantes
    cited_skills = {s.lower() for s in extract_tech_skills(letter_text)}
    off_skills = list(offer.competences_cles or [])
    tech_cited = [s for s in off_skills if s.lower() in cited_skills]
    tech_missing = [s for s in off_skills if s.lower() not in cited_skills]

    # 4. Mots-clés des missions clés absents de la lettre
    missions_corpus = " ".join(offer.missions_cles or []) or (offer.description or "")[:400]
    mission_keywords: list[str] = []
    seen_stems: set[str] = set()
    for w in re.findall(r"[^\W\d_]{5,}", missions_corpus.lower()):
        nw = _strip_accents(w)
        if nw not in STOPWORDS_MISSIONS and nw[:5] not in seen_stems:
            seen_stems.add(nw[:5])
            if nw[:5] not in letter_stems:
                mission_keywords.append(w)
            if len(mission_keywords) >= 6:
                break

    # 5. Structure Vous / Moi / Nous et placeholders oubliés
    placeholders = list(dict.fromkeys(PLACEHOLDER_RE.findall(letter_text)))
    has_vous = any(w in letter_tokens for w in ("votre", "vos", "equipe", "entreprise")) or mentionne_employeur
    has_moi = any(w in letter_tokens for w in ("mon", "mes", "j", "ai", "experience", "formation", "parcours"))
    has_nous = any(w in letter_tokens for w in ("ensemble", "contribuer", "apporter", "entrevue", "entretien", "echanger"))
    structure_ok = has_vous and has_moi and has_nous

    # 6. Conseils actionnables
    conseils: list[str] = []
    display_title = offer.titre_employeur or offer.titre or "le poste"
    if placeholders:
        conseils.append(f"Attention : remplacez les zones à remplir oubliées : {', '.join(placeholders)}.")
    if not mentionne_employeur and offer.entreprise:
        conseils.append(f"Bloc VOUS (Accroche) : citez explicitement l'employeur « {offer.entreprise} ».")
    if not mentionne_titre:
        conseils.append(f"Objet & Accroche : mentionnez clairement l'intitulé du poste « {display_title} ».")
    if tech_cited:
        conseils.append(f"Points forts : votre lettre valorise déjà {', '.join(tech_cited)}.")
    if tech_missing:
        if cv_text:
            cv_skills_low = {s.lower() for s in extract_tech_skills(cv_text)}
            in_cv = [s for s in tech_missing if s.lower() in cv_skills_low]
            not_in_cv = [s for s in tech_missing if s.lower() not in cv_skills_low]
            if in_cv:
                conseils.append(
                    f"Bloc MOI (Preuves) : vous maîtrisez {', '.join(in_cv)} dans votre CV mais ne les citez pas dans la lettre. Ajoutez un exemple concret !"
                )
            if not_in_cv:
                conseils.append(
                    f"Compétences de l'offre absentes du CV et de la lettre : {', '.join(not_in_cv[:4])} (ne les mentionnez que si vous les connaissez réellement)."
                )
        else:
            conseils.append(
                f"Technologies de l'offre non mentionnées dans la lettre : {', '.join(tech_missing[:5])}. Citez celles que vous maîtrisez."
            )
    if mission_keywords:
        conseils.append(
            f"Vocabulaire ATS des missions à intégrer si pertinent : {', '.join(mission_keywords[:5])}."
        )
    if word_count < 160:
        conseils.append(f"Longueur ({word_count} mots) : lettre un peu courte (visez 200 à 380 mots selon la méthode Vous / Moi / Nous).")
    elif word_count > 450:
        conseils.append(f"Longueur ({word_count} mots) : lettre un peu longue (allégez pour tenir sur une page, ~250-380 mots).")
    if not structure_ok:
        conseils.append("Structure recommandée (JobTailor) : 1. Accroche (VOUS), 2. Adéquation & Preuves (MOI), 3. Synergie (NOUS), 4. Appel à l'action (Entrevue).")

    return CoverLetterAuditResult(
        offer_id=offer.id,
        offer_title=display_title,
        employer=offer.entreprise or "Non spécifié",
        word_count=word_count,
        mentionne_employeur=mentionne_employeur,
        mentionne_titre=mentionne_titre,
        structure_vous_moi_nous=structure_ok,
        technologies_citees=tech_cited,
        technologies_manquantes=tech_missing,
        mots_cles_missions_manquants=mission_keywords,
        zones_a_remplir_oubliees=placeholders,
        conseils=conseils,
    )


def _extract_candidate_header_and_evidence(cv_text: str) -> tuple[str, list[str]]:
    """
    Extrait prudemment l'intitulé de tête du CV (sans inventer de nom) et les lignes
    de preuves concrètes (projets, expériences, réalisations) en recollant les puces coupées sur plusieurs lignes.
    """
    normalized_cv = _normalize_cv_document_text(cv_text)
    raw_lines: list[str] = []
    for ln in normalized_cv.splitlines():
        s = re.sub(r"\*\*|__|``|`", "", ln).strip()
        if not s or re.match(r"^[-=_*|]{3,}$", s):
            continue
        raw_lines.append(s)

    bullet_start_re = re.compile(r"^(?:[-•*▪‣]|\d+[.)])\s+")
    heading_re = re.compile(
        r"^(?:#{1,6}\s+|(?:EXP[ÉE]RIENCES?|PROJETS?|FORMATION|[ÉE]TUDES|COMP[ÉE]TENCES|LANGUES?|PROFIL|OBJECTIF|CERTIFICATIONS?|R[ÉE]ALISATIONS?)\b[^a-z]*$|.*:\s*$)"
    )

    merged_lines: list[str] = []
    for s in raw_lines:
        if (
            merged_lines
            and bullet_start_re.match(merged_lines[-1])
            and not bullet_start_re.match(s)
            and not heading_re.match(s)
            and not any(k in s.lower() for k in ("@", "http", "linkedin.com", "github.com", "courriel", "téléphone"))
            and len(merged_lines[-1]) < 180
        ):
            merged_lines[-1] = f"{merged_lines[-1]} {s}"
        else:
            merged_lines.append(s)

    candidate_name = "[Votre Prénom Nom]"
    for cand_ln in merged_lines[:3]:
        cleaned_hdr = re.sub(r"^#+\s*", "", cand_ln).strip("-•*# ")
        cleaned_hdr = re.sub(r"^(?:curriculum\s+vitae|cv)\s*[—–|:\-]?\s*", "", cleaned_hdr, flags=re.I).strip()
        first = re.split(r"\s+[—–|]\s+", cleaned_hdr)[0].strip()
        words = first.split()
        low = first.lower()
        if (
            2 <= len(words) <= 4
            and not any(k in low for k in ("cv", "curriculum", "profil", "competence", "etudiant", "experience", "formation", "resume"))
            and not any(ch.isdigit() or ch in "@:," for ch in first)
            and not extract_tech_skills(first)
        ):
            candidate_name = first
            break

    evidence: list[str] = []
    skip_prefix_re = re.compile(
        r"^(?:#{1,6}\s*)?(?:objectif|comp[ée]tences|langues?|langages?|frameworks?|formation|[ée]tudes|disponibilit[ée]|"
        r"programmation|d[ée]veloppement|bases?\s+de\s+donn[ée]es|devops|syst[èe]mes|m[ée]thodologies|outils|profil|"
        r"support|r[ée]seaux|front[\s-]*end|back[\s-]*end|int[ée]gration)[^:\n]{0,35}:",
        re.I,
    )
    evidence_action_re = re.compile(
        r"\b(?:projet\w*|r[ée]alis\w*|d[ée]velopp\w*|con[çc]\w*|mise\s+en\s+(?:place|oeuvre)|conteneuris\w*|automatis\w*|"
        r"stage\w*|exp[ée]rience\w*|soutien|administ\w*|g[ée]r\w*|cr[ée]\w*|d[ée]ploi\w*|maint\w*|optimis\w*|"
        r"surveill\w*|configur\w*|api|base\s+de\s+donn[ée]es|infrastructure|titulaire|baccalaur[ée]at|ma[îi]trise|doctorat|dec)\b",
        re.I,
    )
    bullet_ev: list[str] = []
    other_ev: list[str] = []
    for ln in merged_lines:
        if ln.startswith("|") and ln.count("|") >= 2:
            continue
        if heading_re.match(ln):
            continue
        clean_ln = re.sub(r"^#+\s*", "", ln).lstrip("-•*▪‣ ").strip()
        if len(clean_ln) < 18 or len(clean_ln) > 240 or clean_ln.endswith(":") or skip_prefix_re.match(clean_ln):
            continue
        if candidate_name != "[Votre Prénom Nom]" and candidate_name in clean_ln:
            continue
        if re.match(r"^(?:[A-Za-zÀ-ÿ0-9.+#/(),\-\s]{2,35}\s*\|\s*){1,}[A-Za-zÀ-ÿ0-9.+#/(),\-\s]{2,35}$", clean_ln) and ("|" in clean_ln):
            continue
        if any(k in clean_ln.lower() for k in ("@", "linkedin.com", "github.com", "courriel", "téléphone", "telephone")):
            continue
        is_bullet = bool(bullet_start_re.match(ln))
        has_action = bool(evidence_action_re.search(clean_ln))
        non_skill_words = len([w for w in re.findall(r"[A-Za-zÀ-ÿ]{3,}", clean_ln) if not extract_tech_skills(w)])
        if has_action or (is_bullet and non_skill_words >= 4):
            target_bucket = bullet_ev if is_bullet else other_ev
            if clean_ln not in bullet_ev and clean_ln not in other_ev:
                target_bucket.append(clean_ln)
        if len(bullet_ev) + len(other_ev) >= 8:
            break
    evidence = (bullet_ev + other_ev)[:5]
    return candidate_name, evidence


def build_tailored_cv_plan(
    profile: CandidateCVProfile,
    offer: JobBankOffer,
    match_res: Optional[OfferCVMatchResult] = None,
) -> TailoredCVPlan:
    """
    Construit un plan concret d'adaptation du CV vers `offer` (0 compétence inventée) :
    titre suggéré, accroche contextualisée, compétences du CV à remonter en tête,
    écarts honnêtes, pistes STAR alignées sur `missions_cles` et version Markdown prête à copier.
    """
    m_res = match_res or match_cv_with_offer(profile, offer)
    target_title = offer.titre_employeur or offer.titre or "Poste TI"
    employer = offer.entreprise or "l'entreprise"
    _, cv_evidence = _extract_candidate_header_and_evidence(profile.raw_text)

    edu_known = profile.niveau_etudes and profile.niveau_etudes != "Non précisé dans le CV"
    sen_known = profile.niveau_seniorite and profile.niveau_seniorite != "Non précisé dans le CV"

    titre_suggere = f"{target_title} — {profile.niveau_etudes}" if edu_known else target_title
    if profile.cherche_stage and offer.est_stage and "stagiaire" not in target_title.lower() and "stage" not in target_title.lower():
        titre_suggere = f"Stagiaire — {target_title} ({profile.niveau_etudes})" if edu_known else f"Stagiaire — {target_title}"

    top_shared = m_res.competences_communes[:6]
    autres_cv = [s for s in profile.competences if s not in m_res.competences_communes][:8]
    missing = list(m_res.competences_manquantes)

    if profile.cherche_stage:
        role_phrase = "Candidat(e) à la recherche d'un stage"
    elif sen_known:
        role_phrase = f"Profil {profile.niveau_seniorite}"
    else:
        role_phrase = "Candidat(e)"

    skills_phrase = (
        f"maîtrisant {', '.join(top_shared)}"
        if top_shared
        else (f"compétences vérifiées : {', '.join(profile.competences[:5])}" if profile.competences else "[compétences réelles à préciser]")
    )
    edu_suffix = f" ({profile.niveau_etudes})" if edu_known else ""
    accroche = (
        f"{role_phrase}{edu_suffix}, {skills_phrase}, "
        f"souhaitant contribuer comme {target_title} chez {employer}."
    )

    star_suggestions: list[str] = []
    missions = list(offer.missions_cles or [])
    if missions:
        for idx, mission in enumerate(missions[:3]):
            linked_sk = extract_tech_skills(mission)
            cand_linked = [s for s in linked_sk if s in profile.competences]
            ev_hint = cv_evidence[idx] if idx < len(cv_evidence) else (cv_evidence[0] if cv_evidence else "un projet réalisé dans votre formation")
            sk_txt = f" ({', '.join(cand_linked)})" if cand_linked else (f" (en mobilisant {', '.join(top_shared[:3])})" if top_shared else "")
            star_suggestions.append(
                f"Mission ciblée : « {mission} » -> Reliez cette attente à votre preuve réelle « {ev_hint} »{sk_txt} en précisant Contexte, Action technique et Résultat mesurable."
            )
    elif top_shared:
        star_suggestions.append(
            f"Reformulez 2 puces de projets/expériences selon le format Verbe d'action + {', '.join(top_shared[:3])} + Résultat obtenu."
        )

    checklist: list[str] = [
        f"Placer le titre ciblé « {titre_suggere} » en haut du CV.",
    ]
    if top_shared:
        checklist.append(f"Remonter ces compétences vérifiées dans la section Compétences : {', '.join(top_shared)}.")
    if offer.modalite or offer.ville:
        loc_txt = ", ".join(x for x in (offer.ville, offer.modalite) if x)
        checklist.append(f"Indiquer clairement votre disponibilité ({loc_txt}).")
    if profile.langues:
        checklist.append(f"Conserver les langues vérifiées ({', '.join(profile.langues)}).")
    if missing:
        checklist.append(
            f"Écarts à ne PAS inventer ({len(missing)}) : {', '.join(missing[:6])} — préparez une réponse honnête sur votre capacité d'apprentissage."
        )

    md_lines = [
        f"# Plan d'adaptation CV — {target_title} ({employer})",
        f"> Offre `[{offer.id}]` | Score d'adéquation (mots-clés & profil) : **{m_res.score_ats}/100** | *Règle stricte : aucune compétence ajoutée sans présence dans votre CV.*",
        "",
        "## 1. Titre & Accroche recommandés",
        f"**Titre du CV :** {titre_suggere}",
        "",
        f"> {accroche}",
        "",
        "## 2. Compétences vérifiées du CV à mettre en priorité",
        f"- **Mots-clés communs avec l'offre :** {', '.join(top_shared) if top_shared else 'Aucun mot-clé technique exact détecté — appuyez-vous sur vos projets ci-dessous.'}",
        f"- **Autres atouts réels de votre CV :** {', '.join(autres_cv) if autres_cv else '—'}",
        "",
        "## 3. Écarts honnêtes (Gap Analysis — zéro invention)",
        f"- **Absentes de votre CV :** {', '.join(missing) if missing else 'Aucune lacune technique détectée sur cette offre !'}",
        "",
        "## 4. Pistes de reformulation STAR (expériences & projets du CV)",
    ]
    for st in star_suggestions:
        md_lines.append(f"- {st}")
    if cv_evidence:
        md_lines.append("")
        md_lines.append("### Preuves extraites de votre CV à valoriser")
        for ev in cv_evidence[:4]:
            md_lines.append(f"- {ev}")
    md_lines.extend(["", "## 5. Checklist avant envoi"])
    for chk in checklist:
        md_lines.append(f"- [ ] {chk}")

    return TailoredCVPlan(
        offer_id=offer.id,
        offer_title=target_title,
        employer=employer,
        score_ats=m_res.score_ats,
        titre_suggere=titre_suggere,
        accroche_suggeree=accroche,
        competences_a_remonter=top_shared,
        competences_cv_complementaires=autres_cv,
        competences_manquantes_honnetes=missing,
        reformulations_star=star_suggestions,
        checklist_ats=checklist,
        cv_adapte_markdown="\n".join(md_lines),
    )


_ENGLISH_PROSE_RE = re.compile(
    r"\b(?:the|and|with|for|our|your|you\s+will|responsibilities|requirements|experience\s+with|work\s+with|build\s+and)\b",
    re.I,
)
_RECRUITMENT_AGENCY_RE = re.compile(
    r"\b(?:randstad|robert\s+half|michael\s+page|teksystems|procom|adecco|kelly\s+services|manpower|hays|quantum|altis|agence\s+de\s+(?:placement|recrutement)|cabinet\s+de\s+recrutement|staffing)\b",
    re.I,
)


def _is_predominantly_english(text: str) -> bool:
    """Détecte une phrase majoritairement rédigée en anglais pour éviter de la coller telle quelle dans une lettre en français."""
    if not text:
        return False
    en_hits = len(_ENGLISH_PROSE_RE.findall(text))
    fr_hits = len(re.findall(r"\b(?:de|des|du|le|la|les|pour|avec|nous|vous|votre|au\s+sein|gestion)\b|[éèêàùç]", text, re.I))
    return en_hits >= 2 and en_hits > fr_hits


def generate_tailored_cover_letter(
    cv_text: str,
    offer: JobBankOffer,
    existing_letter_text: Optional[str] = None,
) -> TailoredCoverLetter:
    """
    Génère une lettre de motivation personnalisée (ou une version révisée d'un brouillon)
    structurée selon la méthode *Vous / Moi / Nous*, ancrée exclusivement dans les faits réels
    du CV (`cv_text`) et les attendus de `offer` (zéro compétence ni diplôme inventé).
    """
    profile = build_candidate_profile_from_text(cv_text)
    m_res = match_cv_with_offer(profile, offer)
    audit_avant = audit_cover_letter(existing_letter_text, offer, cv_text=cv_text) if (existing_letter_text or "").strip() else None
    candidate_name, cv_evidence = _extract_candidate_header_and_evidence(cv_text)

    display_title = offer.titre_employeur or offer.titre or "le poste"
    employer = offer.entreprise or "votre entreprise"
    city_label = offer.ville or offer.region_administrative or "Québec"

    verified_shared = list(m_res.competences_communes)
    verified_extra = [s for s in profile.competences if s not in verified_shared]
    skills_to_highlight = verified_shared[:6] or verified_extra[:6]

    used_items: list[str] = [f"Niveau d'études détecté : {profile.niveau_etudes}"]
    if skills_to_highlight:
        used_items.append(f"Compétences vérifiées du CV citées : {', '.join(skills_to_highlight)}")
    if cv_evidence:
        used_items.append(f"Preuve issue du CV : {cv_evidence[0]}")
    if profile.langues:
        used_items.append(f"Langues vérifiées : {', '.join(profile.langues)}")

    missions = [m for m in (offer.missions_cles or []) if not _is_predominantly_english(m)]
    has_english_only_missions = bool(offer.missions_cles) and not missions
    if missions:
        mission_clause = f" notamment sur les volets suivants : « {missions[0]} »"
    elif has_english_only_missions and offer.competences_cles:
        mission_clause = f" notamment sur l'environnement technique décrit dans votre offre ({', '.join(offer.competences_cles[:4])})"
    else:
        dom_txt = offer.domaine_ti or "des technologies de l'information"
        mission_clause = f" dans le domaine {dom_txt}"
    second_mission = (
        f" Je suis particulièrement motivé(e) par la perspective de contribuer à « {missions[1]} »."
        if len(missions) >= 2
        else ""
    )

    edu_known = profile.niveau_etudes != "Non précisé dans le CV"
    if edu_known:
        if profile.cherche_stage or offer.est_stage:
            parcours_intro = f"Étudiant(e) en formation {profile.niveau_etudes} et à la recherche d'un stage"
        elif profile.niveau_seniorite != "Non précisé dans le CV":
            parcours_intro = f"Titulaire d'une formation {profile.niveau_etudes} ({profile.niveau_seniorite})"
        else:
            parcours_intro = f"Titulaire d'une formation {profile.niveau_etudes}"
    elif profile.cherche_stage or offer.est_stage:
        parcours_intro = "Candidat(e) à la recherche d'un stage en TI [À préciser : votre programme d'études]"
    elif profile.niveau_seniorite != "Non précisé dans le CV":
        parcours_intro = f"Professionnel(le) en TI ({profile.niveau_seniorite}) [À préciser : votre formation]"
    else:
        parcours_intro = "Candidat(e) en TI [À préciser : votre formation et votre expérience]"

    if skills_to_highlight:
        skills_sentence = f"J'ai notamment mis en pratique {', '.join(skills_to_highlight)}."
    else:
        skills_sentence = "[À compléter : indiquez uniquement vos compétences techniques réelles en lien avec ce poste]."

    proof_txt = cv_evidence[0].rstrip(". ") if cv_evidence else ""
    proof_sentence = (
        f" Dans mes réalisations récentes, j'ai travaillé sur : {proof_txt}."
        if proof_txt
        else (" [À compléter : ajoutez un exemple concret de projet ou de réalisation issu de votre parcours]." if not skills_to_highlight else "")
    )
    langs_str = " et ".join(l.lower() for l in profile.langues)
    langs_sentence = f" Je m'exprime également en {langs_str}." if langs_str else ""

    role_phrase = (
        f"pour le poste « {display_title} »"
        if display_title.lower().startswith("stage")
        else f"à titre de {display_title}"
    )
    body_lines = [
        f"Objet : Candidature — {display_title} ({city_label})",
        "",
        "Madame, Monsieur,",
        "",
        f"[VOUS] L'opportunité de rejoindre {employer} {role_phrase} ({city_label}) a retenu mon attention en raison des défis techniques présentés{mission_clause}.",
        "",
        f"[MOI] {parcours_intro}.{proof_sentence} {skills_sentence}{langs_sentence}".replace("  ", " "),
        "",
        f"[NOUS] En collaborant avec {employer}, je souhaite mettre ces acquis vérifiés au service de vos projets dès mon arrivée.{second_mission} Je suis disponible pour une entrevue afin d'échanger concrètement sur mes réalisations.",
        "",
        "Je vous remercie de l'attention portée à ma candidature et vous prie d'agréer mes salutations distinguées.",
        "",
        candidate_name,
    ]
    generated_text = "\n".join(body_lines)
    # Nettoyage des marqueurs explicatifs [VOUS]/[MOI]/[NOUS] pour une lettre prête à envoyer
    ready_letter = (
        generated_text.replace("[VOUS] ", "").replace("[MOI] ", "").replace("[NOUS] ", "")
    )
    audit_apres = audit_cover_letter(ready_letter, offer, cv_text=cv_text)

    alerts: list[str] = []
    if not edu_known:
        alerts.append("Aucun diplôme ou niveau d'études détecté dans le CV : complétez la mention [À préciser] avant envoi.")
    if not skills_to_highlight:
        alerts.append("Aucune compétence TI détectée dans le CV : aucune compétence n'a été inventée ; complétez la zone [À compléter].")
    if m_res.competences_manquantes:
        alerts.append(
            f"Compétences de l'offre absentes de votre CV (volontairement non mentionnées dans la lettre) : {', '.join(m_res.competences_manquantes)}."
        )
    if _RECRUITMENT_AGENCY_RE.search(f"{offer.entreprise or ''} {(offer.description or '')[:500]}"):
        alerts.append("Employeur identifié comme cabinet/agence de recrutement : adaptez la lettre pour distinguer le cabinet de l'entreprise cliente.")
    if candidate_name == "[Votre Prénom Nom]":
        alerts.append("Ajoutez votre nom et vos coordonnées en signature si vous copiez ce texte.")
    if audit_avant and audit_avant.zones_a_remplir_oubliees:
        alerts.append(f"Votre brouillon contenait des zones à remplir corrigées : {', '.join(audit_avant.zones_a_remplir_oubliees)}.")

    return TailoredCoverLetter(
        offer_id=offer.id,
        offer_title=display_title,
        employer=employer,
        mode="revised" if audit_avant else "generated",
        lettre_texte=ready_letter,
        elements_cv_utilises=used_items,
        alertes_honnetete=alerts,
        audit_avant=audit_avant,
        audit_apres=audit_apres,
    )


# ==============================================================================
# 5. Convertisseur vers le Format Commun (`JobOffer` — 18 champs normalisés)
# ==============================================================================
COMMON_FORMAT_FIELDS: tuple[str, ...] = (
    "id",
    "titre",
    "entreprise",
    "lieu",
    "province",
    "pays",
    "url",
    "source",
    "source_partenaire",
    "date_publication",
    "type_poste",
    "modalite",
    "est_stage",
    "statut_stage",
    "description",
    "competences_cles",
    "salaire",
    "date_extraction",
)
VALID_STAGE_STATUSES: frozenset[str] = frozenset({"confirmed_stage", "possible_stage", "not_indicated"})


def convert_to_common_format_dict(offer: JobBankOffer) -> dict[str, Any]:
    """
    Convertit un `JobBankOffer` vers les 18 champs exacts du modèle pivot
    `JobOffer` de Grégory (`equipe/gregory/livrable3/models.py`), sans aucune donnée devinée.
    Conventions alignées avec `equipe/kandet/format-commun/` et `equipe/dan/format-commun/` :
    - `None` (jamais `""`) pour les champs optionnels absents (`source_partenaire`, `date_publication`,
      `type_poste`, `modalite`, `description`, `salaire`) ;
    - `date_publication` au format ISO `AAAA-MM-JJ` ou `None` ;
    - `est_stage` cohérent avec `statut_stage` (`confirmed_stage` / `possible_stage` -> `True`).
    """
    statut = offer.statut_stage if offer.statut_stage in VALID_STAGE_STATUSES else "not_indicated"
    est_stage = (statut != "not_indicated") or bool(offer.est_stage)
    if est_stage and statut == "not_indicated":
        statut = "possible_stage"
    pub_date = (offer.date_publication or "").strip()[:10] or None

    return {
        "id": offer.id,
        "titre": offer.titre_employeur or offer.titre or "Non spécifié",
        "entreprise": offer.entreprise or "Non spécifié",
        "lieu": offer.lieu or "Non spécifié",
        "province": offer.province or "Non spécifié",
        "pays": offer.pays or "Non spécifié",
        "url": offer.url,
        "source": offer.source,
        "source_partenaire": offer.source_partenaire or None,
        "date_publication": pub_date,
        "type_poste": offer.type_poste or None,
        "modalite": offer.modalite or None,
        "est_stage": est_stage,
        "statut_stage": statut,
        "description": offer.description or None,
        "competences_cles": list(offer.competences_cles or []),
        "salaire": offer.salaire or None,
        "date_extraction": offer.date_extraction,
    }


def validate_common_format_records(
    records: Any,
    gregory_models_path: Optional[Path] = None,
) -> tuple[bool, str]:
    """
    Valide qu'une liste d'offres au format commun respecte exactement les 18 champs,
    types et conventions du modèle `JobOffer` (`equipe/gregory/livrable3/models.py`).
    """
    if not isinstance(records, list) or not records:
        return False, "offres_format_commun.json est vide ou n'est pas une liste JSON"

    expected_keys = set(COMMON_FORMAT_FIELDS)
    iso_date_re = re.compile(r"^\d{4}-\d{2}-\d{2}$")
    nullable_str_fields = ("source_partenaire", "date_publication", "type_poste", "modalite", "description", "salaire")
    required_str_fields = ("id", "titre", "entreprise", "lieu", "province", "pays", "url", "source", "date_extraction")

    for idx, item in enumerate(records):
        if not isinstance(item, dict):
            return False, f"Entrée #{idx} n'est pas un objet JSON"
        keys = set(item.keys())
        if keys != expected_keys:
            missing = sorted(expected_keys - keys)
            extra = sorted(keys - expected_keys)
            return False, f"Entrée #{idx} ({item.get('id', '?')}) : clés invalides (manquantes={missing}, en trop={extra})"
        for f_name in required_str_fields:
            if not isinstance(item[f_name], str) or not item[f_name].strip():
                return False, f"Entrée #{idx} ({item.get('id', '?')}) : champ requis '{f_name}' vide ou non-str"
        for f_name in nullable_str_fields:
            val = item[f_name]
            if val is not None and (not isinstance(val, str) or val == ""):
                return False, f"Entrée #{idx} ({item.get('id', '?')}) : '{f_name}' doit être None ou str non vide"
        if item["date_publication"] is not None and not iso_date_re.match(item["date_publication"]):
            return False, f"Entrée #{idx} ({item.get('id', '?')}) : date_publication '{item['date_publication']}' non ISO AAAA-MM-JJ"
        if not isinstance(item["est_stage"], bool):
            return False, f"Entrée #{idx} ({item.get('id', '?')}) : est_stage doit être bool"
        if item["statut_stage"] not in VALID_STAGE_STATUSES:
            return False, f"Entrée #{idx} ({item.get('id', '?')}) : statut_stage invalide '{item['statut_stage']}'"
        if not isinstance(item["competences_cles"], list) or not all(isinstance(c, str) for c in item["competences_cles"]):
            return False, f"Entrée #{idx} ({item.get('id', '?')}) : competences_cles doit être list[str]"

    models_file = gregory_models_path
    if models_file and models_file.is_file():
        import importlib.util
        import sys

        try:
            spec = importlib.util.spec_from_file_location("_gregory_livrable3_models", models_file)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = mod
                spec.loader.exec_module(mod)
                job_offer_cls = getattr(mod, "JobOffer", None)
                if job_offer_cls is not None:
                    if set(job_offer_cls.model_fields.keys()) != expected_keys:
                        return False, "Divergence entre COMMON_FORMAT_FIELDS et JobOffer.model_fields"
                    for idx, item in enumerate(records):
                        job_offer_cls(**item)
        except Exception as exc:
            return False, f"Validation Pydantic JobOffer échouée : {exc}"

    return True, f"Format commun valide ({len(records)} offres, 18 champs exacts conformes à JobOffer)"


def export_common_format_json(offers: list[JobBankOffer], output_path: Path) -> Path:
    """Exporte les offres au format commun `JobOffer` de la classe dans `output_path`."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    common_list = [convert_to_common_format_dict(o) for o in offers if is_recent_and_valid_offer(o)]
    output_path.write_text(json.dumps(common_list, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return output_path


def load_offers_from_json(json_path: Path) -> list[JobBankOffer]:
    """Charge un fichier JSON d'offres (`offres_unifiees.json`, etc.) en liste de `JobBankOffer`."""
    if not json_path.is_file():
        raise FileNotFoundError(f"Fichier d'offres introuvable : {json_path}")
    raw_list = json.loads(json_path.read_text(encoding="utf-8"))
    valid_fields = set(JobBankOffer.__dataclass_fields__.keys())
    loaded: list[JobBankOffer] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        kwargs = {k: v for k, v in item.items() if k in valid_fields}
        if "id" not in kwargs or "source_id" not in kwargs or "url" not in kwargs:
            continue
        loaded.append(JobBankOffer(**kwargs))
    return loaded


def format_filtered_offers_summary(offers: list[JobBankOffer], limit: int = 15) -> str:
    """Formate un résumé lisible des offres filtrées hors ligne pour le terminal."""
    lines = [
        f"\n================================================================================",
        f" RÉSULTATS DU FILTRAGE HORS LIGNE : {len(offers)} offre(s) TI correspondante(s)",
        f"================================================================================",
    ]
    for idx, o in enumerate(offers[: max(1, limit)], start=1):
        title = o.titre_employeur or o.titre or "Sans titre"
        skills_str = ", ".join((o.competences_cles or [])[:6]) or "Aucune détectée"
        sal_str = f" | {o.salaire}" if o.salaire else ""
        stage_str = " | [STAGE]" if o.est_stage else ""
        also_parts: list[str] = []
        if getattr(o, "source_partenaire", None):
            also_parts.append(str(o.source_partenaire))
        if getattr(o, "doublons", None):
            also_parts.extend(o.doublons)
        also_line = f"\n     Aussi publié sur : {', '.join(also_parts)}" if also_parts else ""
        lines.append(
            f" {idx:2d}. [{o.id} | CNP {o.code_cnp} | {o.domaine_ti}] {title}\n"
            f"     Employeur : {o.entreprise or 'Non spécifié'} — {o.ville or o.lieu or 'Québec'} ({o.region_administrative or 'QC'})"
            f"{sal_str}{stage_str} | Pertinence DEC : {o.score_pertinence_dec}/100\n"
            f"     Technos   : {skills_str}\n"
            f"     Lien      : {o.url}{also_line}"
        )
    if len(offers) > limit:
        lines.append(f"\n ... et {len(offers) - limit} autre(s) offre(s) (utilisez --html pour tout explorer).")
    return "\n".join(lines)


def format_cv_matching_report(
    profile: CandidateCVProfile,
    matches: list[OfferCVMatchResult],
    diagnostics: Optional[dict[str, Any]] = None,
) -> str:
    """Formate le rapport complet d'appariement CV <-> Offres (Piste 4 + JobTailor_V3)."""
    loc_str = (
        f"{profile.ville_detectee or ''} ({profile.region_detectee})".strip()
        if profile.region_detectee
        else "Non précisée dans le CV"
    )
    exp_lbl = (
        "0 an (Étudiant / finissant)"
        if (profile.annees_experience == 0.0 and profile.est_etudiant_ou_finissant)
        else (f"{profile.annees_experience:g} an(s)" if profile.annees_experience is not None else "Non précisée")
    )
    lines = [
        "\n================================================================================",
        " ASSISTANT DE CANDIDATURE JOBTAILOR (PISTE 4) — PROFIL DÉTECTÉ DANS VOTRE CV",
        "================================================================================",
        f" • Domaine TI principal : {profile.domaine_principal}",
        f" • Niveau / Séniorité   : {profile.niveau_seniorite} | Expérience TI : {exp_lbl} | Études : {profile.niveau_etudes}",
        f" • Localisation détectée: {loc_str}",
        f" • Objectif & Langues   : {'Recherche de stage détectée' if profile.cherche_stage else 'Emploi / Stage'} | Langues : {', '.join(profile.langues) if profile.langues else 'Français'}",
        f" • Compétences TI ({len(profile.competences)}) : {', '.join(profile.competences) if profile.competences else 'Aucune détectée'}",
    ]
    if diagnostics:
        lines.append(
            f" • Filtrage d'éligibilité : {diagnostics.get('total_offres_analysees', 0)} offres analysées en {diagnostics.get('duree_analyse_ms', 0)} ms "
            f"-> {diagnostics.get('offres_ecartees_total', 0)} écartées (incohérence expérience/diplôme/zone) "
            f"-> {diagnostics.get('offres_eligibles_total', 0)} compatibles ({diagnostics.get('zone_appliquee', '')})"
        )
    lines.extend(
        [
            "\n================================================================================",
            f" {len(matches)} OFFRE(S) TI COMPATIBLE(S) RETENUE(S) (SCORE D'ADÉQUATION / 100)",
            "================================================================================",
        ]
    )
    if not matches:
        lines.append("\n Aucune offre active ne respecte simultanément votre niveau d'expérience, votre diplôme et votre zone géographique.")
        return "\n".join(lines)
    for rank, m in enumerate(matches, start=1):
        o = m.offer
        title = o.titre_employeur or o.titre or "Sans titre"
        shared_str = ", ".join(m.competences_communes) if m.competences_communes else "Aucune en commun"
        missing_str = ", ".join(m.competences_manquantes[:6]) if m.competences_manquantes else "Aucune compétence manquante (100 % couvert !)"
        also_parts: list[str] = []
        if getattr(o, "source_partenaire", None):
            also_parts.append(str(o.source_partenaire))
        if getattr(o, "doublons", None):
            also_parts.extend(o.doublons)
        also_line = f"\n    Aussi publié sur : {', '.join(also_parts)}" if also_parts else ""
        lines.append(
            f"\n #{rank} — SCORE D'ADÉQUATION : {m.score_ats}/100 | [{o.id}] {title}\n"
            f"    Employeur       : {o.entreprise or 'Non spécifié'} ({o.ville or o.lieu or 'QC'} — {o.region_administrative or 'QC'})\n"
            f"    CNP / Domaine   : CNP {o.code_cnp} ({o.cnp_title}) | {o.domaine_ti} | {o.niveau_seniorite}\n"
            f"    ✓ Maîtrisées    : {shared_str}\n"
            f"    ✗ À travailler  : {missing_str}\n"
            f"    Conseil CV      : {m.suggestions_adaptation_cv[0] if m.suggestions_adaptation_cv else ''}\n"
            f"    Lien            : {o.url}{also_line}"
        )
    return "\n".join(lines)


def format_cover_letter_audit_report(audit: CoverLetterAuditResult) -> str:
    """Formate le rapport d'audit de lettre de motivation (Méthode Vous / Moi / Nous)."""
    lines = [
        "\n================================================================================",
        f" AUDIT DE LETTRE DE MOTIVATION (JOBTAILOR VOUS/MOI/NOUS) — Offre [{audit.offer_id}]",
        "================================================================================",
        f" • Poste ciblé             : {audit.offer_title} — {audit.employer}",
        f" • Longueur de la lettre   : {audit.word_count} mots (cible : 200 à 380 mots)",
        f" • Mention de l'employeur  : {'OUI ✓' if audit.mentionne_employeur else 'NON ✗ (à ajouter)'}",
        f" • Mention de l'intitulé   : {'OUI ✓' if audit.mentionne_titre else 'NON ✗ (à ajouter)'}",
        f" • Structure Vous/Moi/Nous : {'COMPLÈTE ✓' if audit.structure_vous_moi_nous else 'INCOMPLÈTE ✗'}",
        f" • Technos de l'offre citées ({len(audit.technologies_citees)}) : {', '.join(audit.technologies_citees) or 'Aucune'}",
        f" • Technos non citées ({len(audit.technologies_manquantes)})        : {', '.join(audit.technologies_manquantes) or 'Aucune'}",
    ]
    if audit.zones_a_remplir_oubliees:
        lines.append(f" • ⚠ Zones oubliées        : {', '.join(audit.zones_a_remplir_oubliees)}")
    lines.append("\n CONSEILS D'OPTIMISATION (ZÉRO HALLUCINATION) :")
    for tip in audit.conseils:
        lines.append(f"   -> {tip}")
    return "\n".join(lines)


def format_tailored_cv_plan_report(plan: TailoredCVPlan) -> str:
    """Formate le plan concret d'adaptation CV dans le terminal."""
    lines = [
        "\n================================================================================",
        f" PLAN D'ADAPTATION CV — Offre [{plan.offer_id}] {plan.offer_title} ({plan.employer})",
        "================================================================================",
        f" • Score d'adéquation : {plan.score_ats}/100 (mots-clés & profil)",
        f" • Titre suggéré : {plan.titre_suggere}",
        f" • Accroche      : {plan.accroche_suggeree}",
        f" • À remonter    : {', '.join(plan.competences_a_remonter) or 'Aucune techno commune'}",
        f" • Écarts        : {', '.join(plan.competences_manquantes_honnetes) or 'Aucun écart détecté'}",
    ]
    if plan.reformulations_star:
        lines.append("\n PISTES DE REFORMULATION STAR :")
        for s in plan.reformulations_star:
            lines.append(f"   -> {s}")
    return "\n".join(lines)


def format_tailored_cover_letter_report(letter_res: TailoredCoverLetter) -> str:
    """Formate la proposition/révision de lettre prête à copier dans le terminal."""
    label = "VERSION RÉVISÉE" if letter_res.mode == "revised" else "PROPOSITION PERSONNALISÉE"
    lines = [
        "\n================================================================================",
        f" LETTRE DE MOTIVATION ({label}) — Offre [{letter_res.offer_id}] {letter_res.offer_title}",
        "================================================================================",
        letter_res.lettre_texte,
        "\n --- TRAÇABILITÉ (ÉLÉMENTS VÉRIFIÉS DU CV UTILISÉS) ---",
    ]
    for item in letter_res.elements_cv_utilises:
        lines.append(f"   ✓ {item}")
    for al in letter_res.alertes_honnetete:
        lines.append(f"   ⚠ {al}")
    return "\n".join(lines)


# ==============================================================================
# 6. Générateur du Portail Web Interactif Autonome (`portail_ti_jobtailor.html`)
# ==============================================================================
def generate_interactive_html_portal(
    offers: list[JobBankOffer],
    output_path: Path,
) -> Path:
    """
    Génère une application Web monopage autonome (`portail_ti_jobtailor.html`)
    ouvrable d'un double-clic dans le navigateur (zéro serveur, zéro dépendance externe,
    rendu sécurisé via `textContent` contre toute injection XSS) permettant :
    - Recherche plein texte et filtrage par Source (5 sites), Code CNP 2021 (14 codes),
      Domaine TI (6 domaines JobTailor), Région administrative (17 régions QC),
      Technologie, Séniorité, Stages uniquement et Salaire.
    - Comparaison interactive avec le CV de l'étudiant (.txt/.md/.docx ou texte collé)
      et classement en direct par Score d'adéquation (/100) avec compétences maîtrisées vs manquantes.
    - Vérificateur interactif de lettre de motivation par offre.
    - Export CSV Excel (`utf-8-sig`) en un clic.
    """
    valid_offers = [o for o in offers if is_recent_and_valid_offer(o)]
    serialized_offers = [asdict(o) for o in valid_offers]
    # Échapper `</` en `<\/` pour empêcher toute balise `</script>` de casser le bloc JSON embarqué
    safe_json = json.dumps(serialized_offers, ensure_ascii=False).replace("</", "<\\/")
    safe_cnp_dict = json.dumps(CNP_2021_TI_DICT, ensure_ascii=False)
    safe_tech_patterns = json.dumps([[lbl, pat.pattern] for lbl, pat in TECH_PATTERNS], ensure_ascii=False).replace("</", "<\\/")

    html_content = f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>JobTailor — Portail d'offres TI Québec</title>
  <style>
    :root {{
      --bg: #0f172a;
      --panel: #1e293b;
      --card: #1e293b;
      --border: #334155;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-hover: #0284c7;
      --green: #22c55e;
      --orange: #f59e0b;
      --purple: #a855f7;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }}
    header {{
      background: linear-gradient(135deg, #0f172a 0%, #1e3a8a 100%);
      border-bottom: 1px solid var(--border);
      padding: 1.25rem 1.5rem;
    }}
    .header-inner {{
      max-width: 1400px;
      margin: 0 auto;
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 1rem;
    }}
    h1 {{ margin: 0; font-size: 1.4rem; color: #fff; }}
    .subtitle {{ color: var(--muted); font-size: 0.9rem; margin-top: 0.2rem; }}
    .stats-bar {{
      display: flex;
      flex-wrap: wrap;
      gap: 0.6rem;
    }}
    .stat-pill {{
      background: rgba(255,255,255,0.08);
      border: 1px solid rgba(255,255,255,0.15);
      padding: 0.35rem 0.75rem;
      border-radius: 999px;
      font-size: 0.82rem;
      font-weight: 600;
    }}
    .container {{
      max-width: 1400px;
      margin: 1.25rem auto;
      padding: 0 1.25rem;
      display: grid;
      grid-template-columns: 340px 1fr;
      gap: 1.25rem;
    }}
    @media (max-width: 960px) {{
      .container {{ grid-template-columns: 1fr; }}
    }}
    .sidebar {{
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 1.1rem;
      height: fit-content;
    }}
    .sidebar h2 {{
      margin: 0 0 0.8rem 0;
      font-size: 1.05rem;
      color: var(--accent);
      border-bottom: 1px solid var(--border);
      padding-bottom: 0.45rem;
    }}
    .field {{ margin-bottom: 0.75rem; }}
    .field label {{
      display: block;
      font-size: 0.8rem;
      color: var(--muted);
      margin-bottom: 0.25rem;
      font-weight: 600;
    }}
    input[type="text"], input[type="number"], select, textarea {{
      width: 100%;
      background: #0f172a;
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.5rem 0.65rem;
      font-size: 0.88rem;
    }}
    textarea {{ resize: vertical; min-height: 95px; font-family: inherit; }}
    .checkbox-row {{
      display: flex;
      align-items: center;
      gap: 0.5rem;
      font-size: 0.86rem;
      margin: 0.6rem 0;
      cursor: pointer;
    }}
    .btn {{
      display: inline-block;
      background: var(--accent);
      color: #0f172a;
      font-weight: 700;
      border: none;
      border-radius: 8px;
      padding: 0.55rem 0.9rem;
      font-size: 0.85rem;
      cursor: pointer;
      text-decoration: none;
      text-align: center;
    }}
    .btn:hover {{ background: var(--accent-hover); color: #fff; }}
    .btn-secondary {{
      background: #334155;
      color: var(--text);
    }}
    .btn-row {{
      display: flex;
      gap: 0.5rem;
      flex-wrap: wrap;
      margin-top: 0.6rem;
    }}
    .offer-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 1.1rem 1.25rem;
      margin-bottom: 0.9rem;
      transition: border-color 0.15s;
    }}
    .offer-card:hover {{ border-color: var(--accent); }}
    .card-top {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 0.75rem;
      flex-wrap: wrap;
    }}
    .card-title {{
      margin: 0;
      font-size: 1.1rem;
      color: #fff;
    }}
    .card-company {{
      color: var(--accent);
      font-weight: 600;
      font-size: 0.92rem;
      margin-top: 0.15rem;
    }}
    .badges {{
      display: flex;
      flex-wrap: wrap;
      gap: 0.4rem;
      margin: 0.55rem 0;
    }}
    .badge {{
      font-size: 0.75rem;
      padding: 0.2rem 0.55rem;
      border-radius: 6px;
      background: #0f172a;
      border: 1px solid var(--border);
      color: var(--muted);
    }}
    .badge-cnp {{ border-color: #38bdf8; color: #38bdf8; }}
    .badge-stage {{ background: rgba(34,197,94,0.15); border-color: var(--green); color: #4ade80; font-weight: 700; }}
    .badge-score {{ background: rgba(168,85,247,0.15); border-color: var(--purple); color: #c084fc; font-weight: 700; }}
    .badge-cv {{ background: rgba(34,197,94,0.2); border-color: var(--green); color: #86efac; font-weight: 700; }}
    .skills-row {{
      display: flex;
      flex-wrap: wrap;
      gap: 0.35rem;
      margin: 0.55rem 0;
    }}
    .skill-tag {{
      font-size: 0.74rem;
      padding: 0.18rem 0.5rem;
      border-radius: 999px;
      background: rgba(56,189,248,0.12);
      color: #7dd3fc;
      border: 1px solid rgba(56,189,248,0.3);
      cursor: pointer;
    }}
    .skill-match {{
      background: rgba(34,197,94,0.2);
      color: #86efac;
      border-color: var(--green);
    }}
    .skill-gap {{
      background: rgba(245,158,11,0.15);
      color: #fcd34d;
      border-color: var(--orange);
    }}
    .desc-preview {{
      font-size: 0.87rem;
      color: #cbd5e1;
      margin: 0.5rem 0;
    }}
    details {{
      margin-top: 0.55rem;
      font-size: 0.84rem;
      color: var(--muted);
    }}
    details summary {{
      cursor: pointer;
      color: var(--accent);
      font-weight: 600;
    }}
    .letter-box {{
      margin-top: 0.65rem;
      padding: 0.75rem;
      background: #0f172a;
      border: 1px solid var(--border);
      border-radius: 8px;
    }}
  </style>
</head>
<body>
  <header>
    <div class="header-inner">
      <div>
        <h1>Portail TI Québec &amp; JobTailor — 5 Sources Unifiées (Mamadou)</h1>
        <div class="subtitle">Guichet-Emplois · Jobboom · Talent.com (GPS) · Jobillico · Remotive | 14 codes CNP 2021 TI | 17 régions QC</div>
      </div>
      <div class="stats-bar">
        <span class="stat-pill" id="stat-count">0 offres affichées</span>
        <span class="stat-pill" id="stat-sources">5 plateformes TI</span>
        <button class="btn" id="btn-export-csv" type="button">Exporter en CSV (Excel)</button>
      </div>
    </div>
  </header>

  <main class="container">
    <aside class="sidebar">
      <h2>1. Filtres &amp; Recherche TI</h2>
      <div class="field">
        <label for="f-q">Recherche par mots-clés (titre, entreprise, techno, ville)</label>
        <input type="text" id="f-q" placeholder="Ex. Python, FastAPI, Desjardins, Québec...">
      </div>
      <div class="field">
        <label for="f-source">Plateforme source (5 sites)</label>
        <select id="f-source">
          <option value="">Toutes les sources</option>
          <option value="guichet-emplois">Guichet-Emplois Canada</option>
          <option value="jobboom">Jobboom Québec</option>
          <option value="talent-canada">Talent.com Canada (GPS)</option>
          <option value="jobillico">Jobillico Québec</option>
          <option value="remotive">Remotive (Télétravail)</option>
        </select>
      </div>
      <div class="field">
        <label for="f-cnp">Code CNP 2021 TI (14 professions)</label>
        <select id="f-cnp">
          <option value="">Tous les 14 codes CNP TI</option>
        </select>
      </div>
      <div class="field">
        <label for="f-domaine">Sous-domaine TI (JobTailor)</label>
        <select id="f-domaine">
          <option value="">Tous les sous-domaines TI</option>
          <option value="tech_backend">Développement Backend &amp; Logiciel</option>
          <option value="tech_frontend">Développement Frontend &amp; Web</option>
          <option value="tech_support">Support TI, Systèmes &amp; Réseaux</option>
          <option value="devops_cloud">DevOps, SRE &amp; Infonuagique</option>
          <option value="data_ia">Science des données, BI &amp; IA</option>
          <option value="cybersecurite">Cybersécurité</option>
        </select>
      </div>
      <div class="field">
        <label for="f-region">Région administrative (17 régions QC)</label>
        <select id="f-region">
          <option value="">Toutes les régions</option>
        </select>
      </div>
      <div class="field">
        <label for="f-techno">Technologie / Compétence clé</label>
        <select id="f-techno">
          <option value="">Toutes les technologies</option>
        </select>
      </div>
      <div class="field">
        <label for="f-seniorite">Niveau de séniorité</label>
        <select id="f-seniorite">
          <option value="">Tous les niveaux</option>
          <option value="Étudiant / Stage">Étudiant / Stage</option>
          <option value="Junior / DEC">Junior / DEC</option>
          <option value="Intermédiaire">Intermédiaire</option>
          <option value="Senior">Senior</option>
        </select>
      </div>
      <div class="field">
        <label for="f-sort">Trier par</label>
        <select id="f-sort">
          <option value="dec">Score pertinence DEC (0-100)</option>
          <option value="cv">Compatibilité avec mon CV (/100)</option>
          <option value="date">Date de publication (récentes)</option>
          <option value="salary">Salaire chiffré</option>
        </select>
      </div>
      <label class="checkbox-row">
        <input type="checkbox" id="f-stage">
        <span>Afficher uniquement les stages TI</span>
      </label>
      <div class="btn-row">
        <button class="btn btn-secondary" id="btn-reset" type="button">Réinitialiser les filtres</button>
      </div>

      <h2 style="margin-top:1.4rem;">2. Matching CV (Piste 4 JobTailor)</h2>
      <div class="field">
        <label for="cv-file">Chargez votre CV (.txt, .md, .json ou .docx) :</label>
        <input type="file" id="cv-file" accept=".txt,.md,.json,.docx">
        <div id="cv-file-status" style="font-size:0.75rem;color:#94a3b8;margin-top:0.3rem;"></div>
      </div>
      <div class="field">
        <label for="cv-input">… ou collez le texte de votre CV pour calculer votre score d'adéquation (/100) sur chaque offre :</label>
        <textarea id="cv-input" placeholder="Ex. Étudiant au DEC en informatique (Collège O'Sullivan). Compétences : Python, SQL, PostgreSQL, Docker, Git, Linux, FastAPI, React, Soutien TI..."></textarea>
      </div>
      <div class="btn-row">
        <button class="btn" id="btn-apply-cv" type="button">Comparer mon CV</button>
        <button class="btn btn-secondary" id="btn-clear-cv" type="button">Effacer CV</button>
      </div>
      <div id="cv-summary" style="font-size:0.8rem;color:#86efac;margin-top:0.5rem;"></div>
    </aside>

    <section>
      <div id="offers-list"></div>
    </section>
  </main>

  <script id="offers-data" type="application/json">{safe_json}</script>
  <script id="cnp-data" type="application/json">{safe_cnp_dict}</script>
  <script id="tech-patterns-data" type="application/json">{safe_tech_patterns}</script>
  <script>
    const OFFERS = JSON.parse(document.getElementById('offers-data').textContent);
    const CNP_DICT = JSON.parse(document.getElementById('cnp-data').textContent);
    const TECH_REGEX_SPECS = JSON.parse(document.getElementById('tech-patterns-data').textContent);
    let activeCvSkills = new Set();
    let lastFilteredOffers = OFFERS.slice();

    function norm(s) {{
      return (s || '').toString().toLowerCase().normalize('NFD').replace(/[\\u0300-\\u036f]/g, '');
    }}

    // Initialiser les listes déroulantes dynamiques
    const cnpSel = document.getElementById('f-cnp');
    Object.entries(CNP_DICT).forEach(([code, title]) => {{
      const opt = document.createElement('option');
      opt.value = code;
      opt.textContent = code + ' — ' + title;
      cnpSel.appendChild(opt);
    }});

    const regions = Array.from(new Set(OFFERS.map(o => o.region_administrative).filter(Boolean))).sort();
    const regSel = document.getElementById('f-region');
    regions.forEach(r => {{
      const opt = document.createElement('option');
      opt.value = r;
      opt.textContent = r;
      regSel.appendChild(opt);
    }});

    const allTechs = new Map();
    OFFERS.forEach(o => (o.competences_cles || []).forEach(t => allTechs.set(t, (allTechs.get(t) || 0) + 1)));
    const techSel = document.getElementById('f-techno');
    Array.from(allTechs.entries()).sort((a, b) => b[1] - a[1]).forEach(([t, count]) => {{
      const opt = document.createElement('option');
      opt.value = t;
      opt.textContent = t + ' (' + count + ')';
      techSel.appendChild(opt);
    }});

    function extractCvSkillsFromText(text) {{
      const raw = (text || '').toString();
      const found = new Set();
      for (const [label, patternSrc] of TECH_REGEX_SPECS) {{
        try {{
          const rx = new RegExp(patternSrc, 'i');
          if (rx.test(raw)) {{
            found.add(label);
          }}
        }} catch (_err) {{
          // Ignore les motifs incompatibles sans faux positifs de sous-chaînes
        }}
      }}
      return found;
    }}

    function computeCvScore(offer) {{
      if (activeCvSkills.size === 0) return null;
      const skills = offer.competences_cles || [];
      if (skills.length === 0) return 40;
      const shared = skills.filter(s => activeCvSkills.has(s));
      const ratio = shared.length / skills.length;
      const vol = Math.min(shared.length, 4) / 4;
      let score = Math.round(70 * (0.6 * ratio + 0.4 * vol) + (offer.score_pertinence_dec * 0.3));
      return Math.max(5, Math.min(100, score));
    }}

    function renderOffers() {{
      const q = norm(document.getElementById('f-q').value);
      const src = document.getElementById('f-source').value;
      const cnp = document.getElementById('f-cnp').value;
      const dom = document.getElementById('f-domaine').value;
      const reg = document.getElementById('f-region').value;
      const tech = document.getElementById('f-techno').value;
      const sen = document.getElementById('f-seniorite').value;
      const sortBy = document.getElementById('f-sort').value;
      const stageOnly = document.getElementById('f-stage').checked;

      const filtered = OFFERS.filter(o => {{
        if (stageOnly && !o.est_stage) return false;
        if (src && o.source !== src) return false;
        if (cnp && o.code_cnp !== cnp) return false;
        if (dom && o.domaine_ti !== dom) return false;
        if (reg && o.region_administrative !== reg) return false;
        if (sen && o.niveau_seniorite !== sen) return false;
        if (tech && !(o.competences_cles || []).includes(tech)) return false;
        if (q) {{
          const hay = norm([o.titre, o.titre_employeur, o.entreprise, o.ville, o.region_administrative, (o.competences_cles || []).join(' '), o.description].join(' '));
          if (!hay.includes(q)) return false;
        }}
        return true;
      }});

      filtered.sort((a, b) => {{
        if (sortBy === 'cv' && activeCvSkills.size > 0) {{
          return (computeCvScore(b) || 0) - (computeCvScore(a) || 0);
        }}
        if (sortBy === 'date') {{
          return (b.date_publication || '').localeCompare(a.date_publication || '');
        }}
        if (sortBy === 'salary') {{
          return (b.salaire_min || 0) - (a.salaire_min || 0);
        }}
        return (b.score_pertinence_dec || 0) - (a.score_pertinence_dec || 0);
      }});

      lastFilteredOffers = filtered.slice();
      document.getElementById('stat-count').textContent = filtered.length + ' / ' + OFFERS.length + ' offres TI';
      const listEl = document.getElementById('offers-list');
      listEl.textContent = '';

      filtered.slice(0, 120).forEach(o => {{
        const card = document.createElement('article');
        card.className = 'offer-card';

        const top = document.createElement('div');
        top.className = 'card-top';
        const left = document.createElement('div');
        const h3 = document.createElement('h3');
        h3.className = 'card-title';
        h3.textContent = o.titre_employeur || o.titre || 'Poste TI';
        const comp = document.createElement('div');
        comp.className = 'card-company';
        comp.textContent = (o.entreprise || 'Employeur') + ' — ' + (o.ville || o.lieu || 'Québec') + (o.region_administrative ? ' (' + o.region_administrative + ')' : '');
        left.appendChild(h3);
        left.appendChild(comp);

        const link = document.createElement('a');
        link.className = 'btn';
        link.href = /^https?:\\/\\//i.test(o.url || '') ? o.url : '#';
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.textContent = 'Voir l\\'offre (' + o.source + ')';
        top.appendChild(left);
        top.appendChild(link);
        card.appendChild(top);

        const badges = document.createElement('div');
        badges.className = 'badges';
        const addBadge = (txt, cls) => {{
          if (!txt) return;
          const b = document.createElement('span');
          b.className = 'badge ' + (cls || '');
          b.textContent = txt;
          badges.appendChild(b);
        }};
        if (o.nouvelle) addBadge('NOUVELLE', 'badge-stage');
        if (o.est_stage) addBadge('STAGE TI', 'badge-stage');
        addBadge('CNP ' + (o.code_cnp || '') + ' : ' + (o.cnp_title || ''), 'badge-cnp');
        addBadge('Domaine : ' + (o.domaine_ti || ''), '');
        addBadge('Niveau : ' + (o.niveau_seniorite || ''), '');
        addBadge('Pertinence DEC : ' + o.score_pertinence_dec + '/100', 'badge-score');
        if (o.salaire) addBadge('Salaire : ' + o.salaire, '');
        if (o.modalite) addBadge(o.modalite, '');
        if (o.date_publication) addBadge('Publiée : ' + o.date_publication, '');
        const alsoSources = [];
        if (o.source_partenaire) alsoSources.push(o.source_partenaire);
        if (Array.isArray(o.doublons) && o.doublons.length > 0) alsoSources.push(...o.doublons);
        if (alsoSources.length > 0) addBadge('Aussi publié sur : ' + alsoSources.join(', '), '');

        const cvSc = computeCvScore(o);
        if (cvSc !== null) {{
          addBadge('Match CV : ' + cvSc + ' / 100', 'badge-cv');
        }}
        card.appendChild(badges);

        const skillsRow = document.createElement('div');
        skillsRow.className = 'skills-row';
        (o.competences_cles || []).forEach(sk => {{
          const st = document.createElement('span');
          let cls = 'skill-tag';
          if (activeCvSkills.size > 0) {{
            cls += activeCvSkills.has(sk) ? ' skill-match' : ' skill-gap';
          }}
          st.className = cls;
          st.textContent = sk;
          st.onclick = () => {{
            document.getElementById('f-techno').value = sk;
            renderOffers();
          }};
          skillsRow.appendChild(st);
        }});
        card.appendChild(skillsRow);

        const descP = document.createElement('p');
        descP.className = 'desc-preview';
        const dText = o.description || '';
        descP.textContent = dText.length > 260 ? dText.slice(0, 260) + '…' : dText;
        card.appendChild(descP);

        const det = document.createElement('details');
        const sum = document.createElement('summary');
        sum.textContent = 'Plus de détails, missions clés & vérificateur de lettre de motivation';
        det.appendChild(sum);

        const fullD = document.createElement('p');
        fullD.textContent = dText;
        det.appendChild(fullD);

        if (o.missions_cles && o.missions_cles.length > 0) {{
          const ul = document.createElement('ul');
          o.missions_cles.forEach(m => {{
            const li = document.createElement('li');
            li.textContent = m;
            ul.appendChild(li);
          }});
          det.appendChild(ul);
        }}

        const lBox = document.createElement('div');
        lBox.className = 'letter-box';
        const lArea = document.createElement('textarea');
        lArea.placeholder = 'Collez votre brouillon de lettre de motivation pour vérifier son alignement avec cette offre (' + (o.entreprise || '') + ')...';
        const lBtn = document.createElement('button');
        lBtn.className = 'btn';
        lBtn.style.marginTop = '0.4rem';
        lBtn.type = 'button';
        lBtn.textContent = 'Vérifier ma lettre pour cette offre';
        const lRes = document.createElement('ul');
        lBtn.onclick = () => {{
          lRes.textContent = '';
          const txt = lArea.value || '';
          const nTxt = norm(txt);
          const words = txt.trim() ? txt.trim().split(/\\s+/).length : 0;
          const tips = [];
          tips.push('Longueur : ' + words + ' mots (recommandé : 200 à 380 mots).');
          if (o.entreprise && !nTxt.includes(norm(o.entreprise).split(' ')[0])) {{
            tips.push('À corriger : citez explicitement l\\'employeur « ' + o.entreprise + ' ».');
          }} else {{
            tips.push('OK : l\\'employeur est bien mentionné.');
          }}
          const missingSk = (o.competences_cles || []).filter(s => !nTxt.includes(norm(s).split(' ')[0]));
          if (missingSk.length > 0) {{
            tips.push('Compétences de l\\'offre non citées dans la lettre : ' + missingSk.join(', '));
          }} else {{
            tips.push('Excellent : toutes les compétences clés de l\\'offre sont citées.');
          }}
          tips.forEach(t => {{
            const li = document.createElement('li');
            li.textContent = t;
            lRes.appendChild(li);
          }});
        }};
        lBox.appendChild(lArea);
        lBox.appendChild(lBtn);
        lBox.appendChild(lRes);
        det.appendChild(lBox);

        card.appendChild(det);
        listEl.appendChild(card);
      }});
    }}

    ['f-q', 'f-source', 'f-cnp', 'f-domaine', 'f-region', 'f-techno', 'f-seniorite', 'f-sort', 'f-stage'].forEach(id => {{
      document.getElementById(id).addEventListener('input', renderOffers);
      document.getElementById(id).addEventListener('change', renderOffers);
    }});

    document.getElementById('btn-reset').onclick = () => {{
      ['f-q', 'f-source', 'f-cnp', 'f-domaine', 'f-region', 'f-techno', 'f-seniorite'].forEach(id => document.getElementById(id).value = '');
      document.getElementById('f-sort').value = 'dec';
      document.getElementById('f-stage').checked = false;
      renderOffers();
    }};

    async function readDocxText(arrayBuffer) {{
      // Lecture native d'un .docx (archive ZIP) sans dépendance : répertoire central + DecompressionStream.
      const bytes = new Uint8Array(arrayBuffer);
      const view = new DataView(arrayBuffer);
      let eocd = -1;
      for (let i = bytes.length - 22; i >= Math.max(0, bytes.length - 66000); i--) {{
        if (view.getUint32(i, true) === 0x06054b50) {{ eocd = i; break; }}
      }}
      if (eocd < 0) throw new Error('Archive .docx invalide');
      const entries = view.getUint16(eocd + 10, true);
      let ptr = view.getUint32(eocd + 16, true);
      for (let e = 0; e < entries; e++) {{
        if (view.getUint32(ptr, true) !== 0x02014b50) break;
        const method = view.getUint16(ptr + 10, true);
        const compSize = view.getUint32(ptr + 20, true);
        const nameLen = view.getUint16(ptr + 28, true);
        const extraLen = view.getUint16(ptr + 30, true);
        const commentLen = view.getUint16(ptr + 32, true);
        const localOffset = view.getUint32(ptr + 42, true);
        const name = new TextDecoder().decode(bytes.subarray(ptr + 46, ptr + 46 + nameLen));
        if (name === 'word/document.xml') {{
          const lNameLen = view.getUint16(localOffset + 26, true);
          const lExtraLen = view.getUint16(localOffset + 28, true);
          const start = localOffset + 30 + lNameLen + lExtraLen;
          const data = bytes.subarray(start, start + compSize);
          let xmlBytes = data;
          if (method === 8) {{
            const stream = new Blob([data]).stream().pipeThrough(new DecompressionStream('deflate-raw'));
            xmlBytes = new Uint8Array(await new Response(stream).arrayBuffer());
          }}
          const xml = new TextDecoder('utf-8').decode(xmlBytes);
          const withBreaks = xml.replace(/<\\/w:p>/g, '\\n').replace(/<w:tab\\/>/g, ' ');
          const doc = new DOMParser().parseFromString('<r>' + withBreaks.replace(/<[^>]+>/g, '') + '</r>', 'text/xml');
          return (doc.documentElement.textContent || '').trim();
        }}
        ptr += 46 + nameLen + extraLen + commentLen;
      }}
      throw new Error('word/document.xml introuvable dans le .docx');
    }}

    document.getElementById('cv-file').addEventListener('change', async (ev) => {{
      const file = ev.target.files && ev.target.files[0];
      const status = document.getElementById('cv-file-status');
      if (!file) return;
      try {{
        let text = '';
        if (file.name.toLowerCase().endsWith('.docx')) {{
          text = await readDocxText(await file.arrayBuffer());
        }} else {{
          text = await file.text();
        }}
        document.getElementById('cv-input').value = text;
        status.textContent = 'Fichier chargé : ' + file.name + ' (' + text.length + ' caractères).';
        document.getElementById('btn-apply-cv').click();
      }} catch (err) {{
        status.textContent = 'Lecture impossible : ' + err.message + ' — collez le texte du CV ci-dessous.';
      }}
    }});

    document.getElementById('btn-apply-cv').onclick = () => {{
      const txt = document.getElementById('cv-input').value || '';
      activeCvSkills = extractCvSkillsFromText(txt);
      document.getElementById('f-sort').value = 'cv';
      document.getElementById('cv-summary').textContent = 'Compétences détectées dans votre CV (' + activeCvSkills.size + ') : ' + Array.from(activeCvSkills).join(', ');
      renderOffers();
    }};

    document.getElementById('btn-clear-cv').onclick = () => {{
      document.getElementById('cv-input').value = '';
      activeCvSkills = new Set();
      document.getElementById('cv-summary').textContent = '';
      document.getElementById('f-sort').value = 'dec';
      renderOffers();
    }};

    document.getElementById('btn-export-csv').onclick = () => {{
      const headers = ['id','source','code_cnp','domaine_ti','titre','entreprise','ville','region_administrative','niveau_seniorite','salaire','score_pertinence_dec','competences_cles','url'];
      const rows = [headers.join(';')];
      lastFilteredOffers.forEach(o => {{
        const vals = headers.map(h => {{
          let v = o[h];
          if (Array.isArray(v)) v = v.join(', ');
          v = (v === null || v === undefined) ? '' : String(v).replace(/"/g, '""');
          return '"' + v + '"';
        }});
        rows.push(vals.join(';'));
      }});
      const blob = new Blob(['\\uFEFF' + rows.join('\\r\\n')], {{ type: 'text/csv;charset=utf-8;' }});
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = 'offres_ti_selection.csv';
      a.click();
    }};

    renderOffers();
  </script>
</body>
</html>
"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html_content, encoding="utf-8")
    return output_path

"""
enrichissement.py — Nettoyage, classification CNP 2021 TI et enrichissement des offres.

Regroupe toute la logique métier appliquée sur chaque `JobBankOffer` (sans aucun appel réseau) :
- Nettoyage de texte, URL (retrait de `;jsessionid` et `utm_*`), empreinte SHA-256 et dates ISO.
- Détection des compétences TI (49 technos/outils sans faux positifs français) et statut de stage.
- Classification dans les **14 codes CNP 2021 TI** + rejet strict des offres hors TI.
- Détection du sous-domaine TI (`tech_backend`, `tech_frontend`, `tech_support`, `devops_cloud`,
  `data_ia`, `cybersecurite`), missions clés, études, séniorité, salaire structuré et 17 régions QC.
- Calcul du score de pertinence DEC (`0-100`).
"""

from __future__ import annotations

import csv
from datetime import date, datetime
from functools import lru_cache
import hashlib
import html
from pathlib import Path
import re
from typing import Optional
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from modele import JobBankOffer

# Paramètres de pistage (tracking) retirés lors de la normalisation d'URL (repris de JobTailor_V3)
TRACKING_PARAMS: set[str] = {
    "lshs", "upg", "lijn", "lijp", "lirk", "lids", "lisp", "liet",
    "source", "utm_source", "utm_medium", "utm_campaign", "utm_term",
    "utm_content", "fbclid", "gclid", "lang",
}

# 14 codes CNP 2021 officiels du domaine informatique (Classification nationale des professions)
CNP_2021_TI_DICT: dict[str, str] = {
    "20012": "Gestionnaires des systèmes informatiques",
    "21211": "Spécialistes des données",
    "21220": "Spécialistes en cybersécurité",
    "21221": "Spécialistes des systèmes d'affaires",
    "21222": "Spécialistes en informatique",
    "21223": "Analystes de bases de données et administrateurs de données",
    "21230": "Développeurs de systèmes informatiques et programmeurs",
    "21231": "Ingénieurs et concepteurs en logiciel",
    "21232": "Développeurs et programmeurs de logiciels",
    "21233": "Concepteurs Web",
    "21234": "Développeurs et programmeurs Web",
    "22220": "Techniciens de réseaux informatiques",
    "22221": "Agents de soutien aux utilisateurs",
    "22222": "Évaluateurs de systèmes informatiques",
}

CNP_CODES_TI: tuple[str, ...] = tuple(CNP_2021_TI_DICT.keys())

# Catalogue de détection de compétences TI (sans faux positifs français sur "C" ou "Vue")
TECH_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Python", re.compile(r"\bpython\b", re.I)),
    ("Java", re.compile(r"\bjava\b(?!script)", re.I)),
    ("JavaScript", re.compile(r"(?<!\.)\b(?:javascript|js)\b", re.I)),
    ("TypeScript", re.compile(r"\btypescript\b", re.I)),
    ("C#", re.compile(r"\bc#(?=[^\w#]|$)", re.I)),
    ("C++", re.compile(r"\bc\+\+(?=[^\w\+]|$)", re.I)),
    ("C", re.compile(r"(?:\blangage\s+c\b|\bprogrammation\s+c\b|\bc\s*\/\s*c\+\+)", re.I)),
    ("React", re.compile(r"\breact(?:\.js|js)?\b", re.I)),
    ("Angular", re.compile(r"\bangular(?:\.js)?\b", re.I)),
    ("Vue.js", re.compile(r"\b(?:vue\.?js|vuejs|framework\s+vue)\b", re.I)),
    ("Node.js", re.compile(r"\bnode(?:\.js)?\b", re.I)),
    ("PHP", re.compile(r"\bphp\b", re.I)),
    ("Go", re.compile(r"\bgolang\b", re.I)),
    ("Rust", re.compile(r"\brust\b", re.I)),
    ("SQL", re.compile(r"\bsql\b", re.I)),
    ("PostgreSQL", re.compile(r"\bpostgres(?:ql)?\b", re.I)),
    ("MySQL", re.compile(r"\bmysql\b", re.I)),
    ("MongoDB", re.compile(r"\bmongo(?:db)?\b", re.I)),
    ("Docker", re.compile(r"\bdocker\b", re.I)),
    ("Kubernetes", re.compile(r"\b(?:kubernetes|k8s)\b", re.I)),
    ("AWS", re.compile(r"\baws\b|\bamazon\s+web\s+services\b", re.I)),
    ("Azure", re.compile(r"\bazure\b|\bentra\s+id\b", re.I)),
    ("GCP", re.compile(r"\bgcp\b|\bgoogle\s+cloud\b", re.I)),
    ("Git", re.compile(r"\bgit(?:hub|lab)?\b(?!e)", re.I)),
    ("Linux", re.compile(r"\blinux\b|\bubuntu\b|\bred\s*hat\b", re.I)),
    ("Windows Server", re.compile(r"\bwindows\s+server\b|\bactive\s+directory\b|\bintune\b", re.I)),
    ("VMware", re.compile(r"\bvmware\b|\bhyper-v\b|\bveeam\b", re.I)),
    ("Réseaux (TCP/IP, VLAN, VPN)", re.compile(r"\b(?:tcp\/ip|vlan|dhcp|dns|fortinet|pare-feu|firewall)\b", re.I)),
    ("FastAPI", re.compile(r"\bfastapi\b", re.I)),
    ("Django", re.compile(r"\bdjango\b", re.I)),
    ("Spring Boot", re.compile(r"\bspring\s*boot\b", re.I)),
    (".NET", re.compile(r"(?:(?<!\w)\.net\b|\basp\.net\b)", re.I)),
    ("CI/CD", re.compile(r"\bci[\/\-]cd\b|\bdevops\b|\bjenkins\b", re.I)),
    ("Agile / Scrum", re.compile(r"\b(?:agile|scrum)\b", re.I)),
    ("QA / Tests", re.compile(r"\b(?:assurance\s+qualit[eé]|selenium|cypress|pytest)\b", re.I)),
    ("IA / Machine Learning", re.compile(r"\b(?:intelligence\s+artificielle|machine\s+learning|llm|copilot|pytorch|tensorflow)\b", re.I)),
    ("HTML/CSS", re.compile(r"\b(?:html5?|css3?|tailwind|bootstrap|sass)\b", re.I)),
    ("Power BI / Tableau", re.compile(r"\b(?:power\s*bi|tableau\s+(?:software|desktop|server)|dax|ssrs|ssis)\b", re.I)),
    ("Microsoft 365 / SharePoint", re.compile(r"\b(?:(?:microsoft|office)\s*365|sharepoint|power\s*(?:apps|automate|platform)|exchange)\b", re.I)),
    ("SAP / ERP", re.compile(r"\b(?:sap|s\/4hana|abap|erp|netsuite)\b", re.I)),
    ("CRM (Salesforce / Dynamics)", re.compile(r"\b(?:salesforce|dynamics\s*365|d365|crm)\b", re.I)),
    ("ServiceNow / Jira / ITIL", re.compile(r"\b(?:servicenow|jira|confluence|glpi|itil)\b", re.I)),
    ("SQL Server / Oracle", re.compile(r"\b(?:sql\s+server|mssql|oracle|pl\/sql|t-sql)\b", re.I)),
    ("Terraform / Ansible", re.compile(r"\b(?:terraform|ansible|helm|openshift)\b", re.I)),
    ("PowerShell / Bash", re.compile(r"\b(?:powershell|bash)\b", re.I)),
    ("API REST / GraphQL", re.compile(r"\b(?:api\s+rest|rest(?:ful)?\s*api|graphql|microservices?)\b", re.I)),
    ("Mobile (iOS / Android)", re.compile(r"\b(?:android|ios|kotlin|swift|flutter|react\s+native)\b", re.I)),
    ("Cybersécurité (SIEM / SOC)", re.compile(r"\b(?:cybersecurit[eé]|cybersecurity|siem|iso\s*27001|soc|pentest\w*|zero\s+trust|edr|cisco)\b", re.I)),
    ("Soutien TI / Helpdesk", re.compile(r"\b(?:help\s*desk|service\s+desk|soutien\s+technique|soutien\s+aux\s+utilisateurs|bureau\s+de\s+d[eé]pannage|desktop\s+support)\b", re.I)),
]

# Origine du code CNP enregistré dans `JobBankOffer.origine_cnp` (traçabilité, zéro invention) :
# - "officiel"     : code publié par Guichet-Emplois sur la fiche (`span.aa_jobbank_job_noccode`).
# - "titre"        : code déduit de l'intitulé du poste (règles explicites ci-dessous).
# - "description"  : code déduit d'un signal TI explicite dans la description (DEC/bac en informatique...).
ORIGINES_CNP: tuple[str, ...] = ("officiel", "titre", "description")

# Préfixes des bandeaux de repli fabriqués quand la fiche n'expose pas de vraie description.
RESUME_PREFIXES: tuple[str, ...] = ("Intitulé employeur :", "Caractéristiques de l'offre")

MONTHS_FR_EN: dict[str, int] = {
    "janvier": 1, "fevrier": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6,
    "juillet": 7, "aout": 8, "septembre": 9, "octobre": 10, "novembre": 11, "decembre": 12,
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}

QUEBEC_CITY_TO_REGION_FALLBACK: dict[str, str] = {
    "rimouski": "Bas-Saint-Laurent", "riviere du loup": "Bas-Saint-Laurent", "matane": "Bas-Saint-Laurent", "la pocatiere": "Bas-Saint-Laurent",
    "saguenay": "Saguenay--Lac-Saint-Jean", "chicoutimi": "Saguenay--Lac-Saint-Jean", "jonquiere": "Saguenay--Lac-Saint-Jean",
    "alma": "Saguenay--Lac-Saint-Jean", "roberval": "Saguenay--Lac-Saint-Jean", "dolbeau mistassini": "Saguenay--Lac-Saint-Jean",
    "quebec": "Capitale-Nationale", "ville de quebec": "Capitale-Nationale", "quebec city": "Capitale-Nationale",
    "sainte foy": "Capitale-Nationale", "charlesbourg": "Capitale-Nationale", "beauport": "Capitale-Nationale",
    "ancienne lorette": "Capitale-Nationale", "l ancienne lorette": "Capitale-Nationale",
    "saint augustin de desmaures": "Capitale-Nationale", "wendake": "Capitale-Nationale",
    "baie saint paul": "Capitale-Nationale", "la malbaie": "Capitale-Nationale", "pont rouge": "Capitale-Nationale", "donnacona": "Capitale-Nationale",
    "trois rivieres": "Mauricie", "shawinigan": "Mauricie", "la tuque": "Mauricie", "louiseville": "Mauricie",
    "sherbrooke": "Estrie", "magog": "Estrie", "granby": "Estrie", "bromont": "Estrie",
    "cowansville": "Estrie", "coaticook": "Estrie", "valcourt": "Estrie", "windsor": "Estrie", "lac megantic": "Estrie",
    "montreal": "Montréal", "dorval": "Montréal", "pointe claire": "Montréal", "kirkland": "Montréal",
    "dollard des ormeaux": "Montréal", "beaconsfield": "Montréal", "baie d urfe": "Montréal",
    "sainte anne de bellevue": "Montréal", "westmount": "Montréal", "mont royal": "Montréal",
    "ville mont royal": "Montréal", "cote saint luc": "Montréal", "montreal est": "Montréal",
    "montreal ouest": "Montréal", "saint laurent": "Montréal", "ville saint laurent": "Montréal",
    "lachine": "Montréal", "lasalle": "Montréal", "verdun": "Montréal", "anjou": "Montréal",
    "outremont": "Montréal", "saint leonard": "Montréal", "pierrefonds": "Montréal", "rosemont": "Montréal", "hochelaga": "Montréal",
    "gatineau": "Outaouais", "hull": "Outaouais", "aylmer": "Outaouais", "buckingham": "Outaouais", "maniwaki": "Outaouais",
    "rouyn noranda": "Abitibi-Témiscamingue", "val d or": "Abitibi-Témiscamingue", "amos": "Abitibi-Témiscamingue", "la sarre": "Abitibi-Témiscamingue",
    "sept iles": "Côte-Nord", "baie comeau": "Côte-Nord", "fermont": "Côte-Nord",
    "chibougamau": "Nord-du-Québec", "matagami": "Nord-du-Québec", "lebel sur quevillon": "Nord-du-Québec",
    "gaspe": "Gaspésie--Îles-de-la-Madeleine", "carleton sur mer": "Gaspésie--Îles-de-la-Madeleine",
    "chandler": "Gaspésie--Îles-de-la-Madeleine", "sainte anne des monts": "Gaspésie--Îles-de-la-Madeleine",
    "levis": "Chaudière-Appalaches", "saint georges": "Chaudière-Appalaches", "thetford mines": "Chaudière-Appalaches",
    "montmagny": "Chaudière-Appalaches", "sainte marie": "Chaudière-Appalaches", "beauceville": "Chaudière-Appalaches",
    "saint romuald": "Chaudière-Appalaches", "charny": "Chaudière-Appalaches",
    "laval": "Laval",
    "terrebonne": "Lanaudière", "repentigny": "Lanaudière", "mascoudche": "Lanaudière", "mascouche": "Lanaudière",
    "joliette": "Lanaudière", "l assomption": "Lanaudière", "berthierville": "Lanaudière", "rawdon": "Lanaudière",
    "saint jerome": "Laurentides", "blainville": "Laurentides", "mirabel": "Laurentides", "saint eustache": "Laurentides",
    "boisbriand": "Laurentides", "sainte therese": "Laurentides", "rosemere": "Laurentides", "deux montagnes": "Laurentides",
    "saint sauveur": "Laurentides", "sainte agathe des monts": "Laurentides", "mont tremblant": "Laurentides", "lachute": "Laurentides",
    "longueuil": "Montérégie", "brossard": "Montérégie", "saint jean sur richelieu": "Montérégie", "saint hyacinthe": "Montérégie",
    "chateauguay": "Montérégie", "boucherville": "Montérégie", "salaberry de valleyfield": "Montérégie", "valleyfield": "Montérégie",
    "vaudreuil dorion": "Montérégie", "vaudreuil": "Montérégie", "sorel tracy": "Montérégie",
    "saint bruno de montarville": "Montérégie", "saint bruno": "Montérégie", "sainte julie": "Montérégie",
    "varennes": "Montérégie", "beloeil": "Montérégie", "chambly": "Montérégie", "candiac": "Montérégie",
    "la prairie": "Montérégie", "saint constant": "Montérégie", "sainte catherine": "Montérégie",
    "saint lambert": "Montérégie", "saint hubert": "Montérégie", "greenfield park": "Montérégie",
    "mont saint hilaire": "Montérégie", "marieville": "Montérégie", "saint antoine abbe": "Montérégie",
    "franklin": "Montérégie", "beauharnois": "Montérégie", "mercier": "Montérégie",
    "saint amable": "Montérégie", "contrecoeur": "Montérégie", "acton vale": "Montérégie",
    "drummondville": "Centre-du-Québec", "victoriaville": "Centre-du-Québec", "becancour": "Centre-du-Québec",
    "plessisville": "Centre-du-Québec", "nicolet": "Centre-du-Québec", "warwick": "Centre-du-Québec",
}

NON_TI_TITLE_EXCLUSIONS = re.compile(
    r"\b(?:"
    r"enneigement|menuisier|charpentier|ebeniste|soudeur|plombier|electricien|mecanicien|"
    r"programmeur\s+cnc|usinage|machiniste|journalier|manoeuvre|cariste|chauffeur|livreur|"
    r"commis|caissier|caissiere|epicerie|boulangerie|cuisinier|sous\s+chef|serveur|barista|"
    r"chef\s+des\s+ventes|representant\s+des\s+ventes|conseiller\s+aux\s+ventes|coordonnateur\s+ventes|"
    r"recrutement|recruteur|ressources\s+humaines|talent\s+acquisition|"
    r"audio\s+specialist|specialiste\s+audio|systemes\s+audiovisuels|audio\s+visual|"
    r"impression\s+3d|dessinateur\s+technique|"
    r"biens\s+de\s+consommation|consumer\s+goods|"
    r"youtube\s+creator|content\s+creator|office\s+assistant|adjoint\s+administratif|receptionniste|"
    r"video\s+annotation|data\s+annotator|"
    r"infirmier|infirmiere|prepose\s+aux\s+beneficiaires|comptable|paie|ventilation|"
    r"gerant\s+logistique|coordonnateur\s+logistique|"
    r"enseignant\w*|professeur\w*|formateur\w*|formatrice\w*|instructeur\w*|instructrice\w*|charge\w*\s+de\s+cours|teacher\w*"
    r")\b",
    re.I,
)

# Intitulés employeur clairement hors TI (création, marketing, CAO...) : appliqués seulement quand
# l'intitulé lui-même ne contient AUCUN signal TI. Corrige les annonces multi-villes (ex. Workada)
# classées par Guichet-Emplois dans un code TI alors que le poste réel est « Video Specialist ».
SOFT_NON_TI_TITLE_EXCLUSIONS = re.compile(
    r"\b(?:"
    r"video\w*|montage|monteur\w*|motion\s+design\w*|graphi\w+|graphics|design\s+graphique|"
    r"photoshop|illustrator|lightroom|canva|premiere\s+pro|after\s+effects|"
    r"e\s*commerce|shopify|woocommerce|marketing|seo|sem|social\s+media|medias\s+sociaux|"
    r"community\s+manager|copywrit\w*|redacteur\s+web|content\s+writer|traducteur\w*|translator|"
    r"cao|cad|autocad|solidworks|revit|dessinateur\w*|drafter|"
    r"virtual\s+assistant|assistant\w*\s+virtuel\w*|customer\s+service|service\s+a\s+la\s+clientele|"
    r"bookkeep\w*|tenue\s+de\s+livres|transcription\w*|data\s+entry|saisie\s+de\s+donnees"
    r")\b",
    re.I,
)

# Mots isolés réellement corrompus à la source (apostrophe ou tiret remplacés par « ? »).
BROKEN_APOSTROPHE_RE = re.compile(r"\b(qu|[dDlLnNjJsStTmMcC])\?(?=[aeiouyhéèêàâîôûAEIOUYHÉÈÊÀÂÎÔÛ])")
BROKEN_DASH_RE = re.compile(r"(?<=[a-zà-ÿ,]) \? (?=[a-zà-ÿ])")
BROKEN_BULLET_RE = re.compile(r":\?\s")

UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")
POSTAL_CODE_RE = re.compile(r"\b([A-CEGHJ-NPR-TVXY]\d[A-CEGHJ-NPR-TV-Z])\s?(\d[A-CEGHJ-NPR-TV-Z]\d)\b", re.I)


def _clean_text(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    raw_str = UNICODE_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 16)), str(text))
    unescaped = html.unescape(html.unescape(raw_str))
    unescaped = repair_broken_punctuation(unescaped.replace("\ufffd", " "))
    cleaned = re.sub(r"\s+", " ", unescaped).strip()
    return cleaned if cleaned else None


def repair_broken_punctuation(text: str) -> str:
    """
    Répare les artefacts d'encodage observés à la source (« d?entreprise », « sees ? from »,
    « suivants :? ») sans toucher aux vrais points d'interrogation (« ton code ? Tu... »).
    """
    fixed = BROKEN_APOSTROPHE_RE.sub(lambda m: f"{m.group(1)}’", text)
    fixed = BROKEN_DASH_RE.sub(" – ", fixed)
    return BROKEN_BULLET_RE.sub(": ", fixed)


def count_broken_punctuation(text: Optional[str]) -> int:
    """Compte les artefacts d'encodage restants (utilisé par `--verifier`)."""
    if not text:
        return 0
    return len(BROKEN_APOSTROPHE_RE.findall(text)) + len(BROKEN_BULLET_RE.findall(text)) + text.count("\ufffd")


def has_full_description(description: Optional[str]) -> bool:
    """Distingue une vraie description d'offre d'un simple bandeau résumé de repli."""
    txt = (description or "").strip()
    return bool(txt and len(txt) > 60 and not txt.startswith(RESUME_PREFIXES))


def _strip_accents(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _normalize_for_match(text: Optional[str]) -> str:
    """Normalise un texte en minuscules sans accents et retire les suffixes inclusifs (ne), (trice), .fe."""
    if not text:
        return ""
    no_acc = _strip_accents(str(text))
    no_gender = re.sub(r"\((?:ne|e|trice|euse|ere|s)\)|[·.](?:fe|ne|e|trice|euse)\b", "", no_acc)
    cleaned = re.sub(r"[^\w#+]+", " ", no_gender)
    return re.sub(r"\s+", " ", cleaned).strip()


def normalize_job_url(raw_url: Optional[str]) -> str:
    """Nettoie une URL d'offre (supprime `;jsessionid`, paramètres `utm_*` et fragments `#`)."""
    raw = (raw_url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    clean_path = parts.path.split(";")[0]
    filtered_q = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in TRACKING_PARAMS and not k.lower().startswith("utm_")
    ]
    return urlunsplit((parts.scheme, parts.netloc, clean_path, urlencode(filtered_q), ""))


def compute_content_hash(
    url: str,
    title: Optional[str],
    company: Optional[str],
    summary: Optional[str],
) -> str:
    """Calcule une empreinte SHA-256 (16 hex) stable du contenu utile pour le suivi d'intégrité."""
    payload = "|".join(
        [
            normalize_job_url(url),
            _normalize_for_match(title),
            _normalize_for_match(company),
            _normalize_for_match((summary or "")[:400]),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def parse_iso_date(raw_date: Optional[str]) -> Optional[str]:
    """Convertit une date brute FR/EN/ISO en chaîne ISO `AAAA-MM-JJ` sans jamais inventer."""
    val = _clean_text(raw_date)
    if not val:
        return None
    m_iso = re.search(r"(\d{4}-\d{2}-\d{2})", val)
    if m_iso:
        try:
            datetime.strptime(m_iso.group(1), "%Y-%m-%d")
            return m_iso.group(1)
        except ValueError:
            pass
    norm = _strip_accents(val.lower()).replace(",", " ")
    m_txt = re.search(r"(\d{1,2})\s+([a-z]+)\s+(\d{4})", norm)
    if m_txt:
        day, month_name, year = int(m_txt.group(1)), m_txt.group(2), int(m_txt.group(3))
        months = [m for k, m in MONTHS_FR_EN.items() if k.startswith(month_name[:4])]
        if months:
            try:
                return date(year, months[0], day).isoformat()
            except ValueError:
                pass
    return val


_NON_CLAUSE_SPLIT_RE = re.compile(r"[.;\n!?]+")
_SAFE_SANS_IDIOM_RE = re.compile(r"\bsans[\s-]+(?:fil|serveur|contact|doute|papiers|frais|oublier)\b", re.I)
_ALLOW_POSITIVE_NEG_RE = re.compile(r"\b(?:pas|non|not)\s+seulement\b|\bnot\s+only\b|\bsans\s+oublier\b")
_NEG_PREFIX_RE = re.compile(
    r"(?:"
    r"(?:aucun(?:e)?\s+(?:connaissance|experience|maitrise|notion|pratique|besoin|prerequis|requis\w*)"
    r"|pas\s+(?:de\s+connaissance|de\s+maitrise|besoin|d['\s]?experience|necessaire|requis\w*)"
    r"|non\s+(?:requis\w*|exige\w*|necessaire)"
    r"|n['’]?exige\s+pas(?:\s+(?:de|la|d['’]))?(?:\s+\w+){0,2}"
    r"|ne\s+(?:demande|requiert|necessite)\s+pas(?:\s+(?:de|la|d['’]))?"
    r"|sans\s+(?:connaissance|experience|maitrise|notion|pratique|avoir\s+besoin)?"
    r"|\bno\s+(?:knowledge|experience|need|background|skill\w*|prior)"
    r"|\bnot\s+(?:required|needed|necessary|mandatory)"
    r"|\bwithout\s+(?:any\s+)?(?:knowledge|experience)?)"
    r"(?:\s+(?:de|des|du|d['’]?|en|avec|sur|dans|in|of|with|on))?"
    r"\s*[:\-–]?\s*"
    r"(?:[\w.+#/-]{1,22}\s*(?:,|/|ou|ni|or|nor)(?:\s+(?:de|des|du|d['’]?|en|avec|sur|in|of|with))?\s*){0,4}"
    r")$"
)
_NEG_SUFFIX_RE = re.compile(
    r"^\s*(?:n['’]?est\s+pas\s+(?:requis\w*|exige\w*|necessaire)|(?:is\s+)?not\s+(?:required|needed|necessary|mandatory))\b"
)


def _is_negated_skill_match(text: str, start: int, end: int) -> bool:
    """Retourne True si l'occurrence `[start:end]` est niée dans sa proposition locale."""
    clause_start = 0
    for sep_pos in (text.rfind(".", 0, start), text.rfind(";", 0, start), text.rfind("\n", 0, start), text.rfind("!", 0, start), text.rfind("?", 0, start)):
        if sep_pos >= clause_start:
            clause_start = sep_pos + 1
    raw_pre = text[max(clause_start, start - 75) : start]
    masked_pre = _SAFE_SANS_IDIOM_RE.sub(" ", raw_pre)
    norm_pre = _strip_accents(masked_pre.lower())
    if norm_pre and not _ALLOW_POSITIVE_NEG_RE.search(norm_pre) and _NEG_PREFIX_RE.search(norm_pre):
        return True

    raw_post = text[end : min(len(text), end + 45)]
    for sep in (".", ";", "\n", "!", "?"):
        idx = raw_post.find(sep)
        if idx >= 0:
            raw_post = raw_post[:idx]
    norm_post = _strip_accents(raw_post.lower())
    if norm_post and _NEG_SUFFIX_RE.search(norm_post):
        return True
    return False


def extract_tech_skills(*texts: Optional[str]) -> list[str]:
    """Détecte les compétences TI présentes dans les textes fournis sans faux positifs ni négations."""
    combined = " ".join(t for t in texts if t)
    if not combined:
        return []
    found: list[str] = []
    for label, pattern in TECH_PATTERNS:
        if label in found:
            continue
        for match in pattern.finditer(combined):
            if not _is_negated_skill_match(combined, match.start(), match.end()):
                found.append(label)
                break
    return sorted(found)


def detect_stage_status(title: Optional[str], description: Optional[str], student_filter: bool = False) -> str:
    """
    Classifie si l'offre est un stage sans faux positifs (inspiré de `equipe/dan/livrable3/competences.py`) :
    - Exclut les mentions d'encadrement (« superviser des stagiaires ») et les clauses génériques
      (« permanent, fixed-term, or internship », « temps plein ou stage »).
    - Ne marque jamais un poste explicitement Senior/Lead/Architect/Manager en stage sur la seule
      foi d'un mot isolé dans la description.
    """
    t_norm = _strip_accents((title or "").lower()).replace("’", "'")
    title_is_stage = bool(re.search(r"\b(?:stages?|stagiaires?|interns?|internships?|co-?op|alternance|ate)\b", t_norm))
    if title_is_stage:
        return "confirmed_stage"

    title_is_senior = bool(
        re.search(
            r"\b(?:senior|sr|principal\w*|lead|chef\w*|directeur\w*|directrice\w*|director|head|architecte\w*|architect|gestionnaire|manager)\b",
            t_norm,
        )
    )
    if title_is_senior and not student_filter:
        return "not_indicated"

    desc_norm = _strip_accents((description or "").lower()).replace("’", "'")
    cleaned = re.sub(
        r"\b(?:superviser|encadrer|former|accompagner|diriger)\s+(?:des|les|un|une|nos)?\s*(?:stagiaires?|etudiants?)\b",
        " ",
        desc_norm,
    )
    cleaned = re.sub(
        r"\b(?:permanent|permanente|fixed[\s-]?term|full[\s-]?time|temps\s+plein|temporaire)\b[^.\n]{0,45}\b(?:or|ou|,)\s*(?:internship|intern|stage)s?\b",
        " ",
        cleaned,
    )

    if re.search(r"\bstage\s*:\s*ce\s+poste\s+est\s+un\s+stage\b|\b(?:offre|poste)\s+de\s+stage\b", cleaned):
        return "confirmed_stage"
    if re.search(
        r"\b(?:internship|intern|co-?op|work[\s-]?term)\s+(?:position|role|program|opportunity|placement)\b"
        r"|\bstudents?\s+(?:intern|position|role|placement)\b"
        r"|\b(?:stage|stagiaire)\s+(?:en|de|du|d'|remunere|ete|hiver|automne|informatique|developpement)\b",
        cleaned,
    ):
        return "confirmed_stage"
    if student_filter or re.search(
        r"\b(?:currently\s+enrolled|enrolled\s+(?:in|at)|must\s+be\s+(?:a\s+)?student|student\s+status"
        r"|(?:doit\s+)?etre\s+(?:inscrit|inscrite|etudiant|etudiante)|emploi\s+etudiant|etudiant\(e\)|student\s+job)\b",
        cleaned,
    ):
        return "possible_stage"
    return "not_indicated"


def classify_cnp_2021(
    title: Optional[str],
    description: Optional[str] = None,
    cnp_title: Optional[str] = None,
    competences: Optional[list[str]] = None,
    source: str = "",
) -> Optional[tuple[str, str]]:
    """
    Classifie une offre dans l'un des 14 codes CNP 2021 TI et retourne `(code_cnp, cnp_title_officiel)`.
    Retourne `None` si l'offre est hors TI (0 faux positif).
    """
    primary_norm = _normalize_for_match(title or cnp_title or "")
    secondary_norm = _normalize_for_match(cnp_title or "") if (title and cnp_title and title != cnp_title) else ""
    t_norm = f"{primary_norm} {secondary_norm}".strip()
    d_norm = _normalize_for_match((description or "")[:3000])

    if not t_norm:
        return None
    if NON_TI_TITLE_EXCLUSIONS.search(t_norm):
        return None

    def _match_cnp_on_title(cand_norm: str) -> Optional[tuple[str, str]]:
        if not cand_norm:
            return None
        if re.search(
            r"\b(?:cybersecurit\w*|cyber\s*securit\w*|securite\s+informatique|securite\s+des\s+technologies|"
            r"securite\s+des\s+ti|securite\s+de\s+l\s+information|devsecops|pentest\w*|infosec)\b",
            cand_norm,
        ):
            return "21220", CNP_2021_TI_DICT["21220"]

        if re.search(
            r"\b(?:data\s+scientist\w*|scientifique\w*\s+de\s+donnees|specialiste\w*\s+des\s+donnees|"
            r"data\s+engineer\w*|ingenieur\w*\s+de\s+donnees|data\s+analyst\w*|analyste\w*\s+de\s+donnees|"
            r"analyste\w*\s+des\s+operations.*donnees|intelligence\s+artificielle|artificial\s+intelligence|"
            r"\bia\b|\bai\b|machine\s+learning|intelligence\s+d\s+affaires|business\s+intelligence|\bbi\b|"
            r"valorisation\s+des\s+donnees|obiee)\b",
            cand_norm,
        ):
            return "21211", CNP_2021_TI_DICT["21211"]

        if re.search(
            r"\b(?:bases?\s+de\s+donnees|databases?|\bdba\b|administrateur\w*\s+de\s+donnees|"
            r"gestion\s+des\s+donnees|donnees\s+maitres)\b",
            cand_norm,
        ):
            return "21223", CNP_2021_TI_DICT["21223"]

        if re.search(
            r"\b(?:assurance\s+qualite|assurance\s+de\s+la\s+qualite|quality\s+assurance|\bqa\b|"
            r"testeur\w*|testeuse\w*|tester\w*|sdet|evaluateur\w*\s+de\s+systemes|analyste\s+qualite)\b",
            cand_norm,
        ):
            return "22222", CNP_2021_TI_DICT["22222"]

        if re.search(
            r"\b(?:soutien\s+aux\s+utilisateurs|soutien\s+technique|support\s+technique|technical\s+support|"
            r"soutien\s+informatique|support\s+informatique|help\s*desk|service\s+desk|bureau\s+de\s+depannage|"
            r"desktop\s+support|technicien\w*\s+en\s+informatique|technicien\w*\s+informatique|"
            r"technicien\w*\s+ti|soutien\s+ti|support\s+applicatif|soutien\s+des\s+applications|"
            r"support\s+dynamics|end\s+user\s+computing|point\s+of\s+service|\bpos\b)\b",
            cand_norm,
        ):
            return "22221", CNP_2021_TI_DICT["22221"]

        if re.search(
            r"\b(?:reseaux?|network\w*|administrateur\w*(?:\s+\w+){0,2}\s+(?:de\s+|des\s+)?systemes?|"
            r"system\s+administrator|sysadmin|infrastructure\s+informatique|"
            r"infrastructure\s+ti|centre\s+de\s+donnees|data\s+center|telecommunications)\b",
            cand_norm,
        ):
            return "22220", CNP_2021_TI_DICT["22220"]

        if re.search(
            r"\b(?:directeur\w*\s+ti|directeur\w*\s+technique\s+cloud|directeur\w*\s+des\s+operations\s+(?:informatiques|et\s+du\s+numerique)|"
            r"gestionnaire\w*\s+des\s+operations\s+.*numerique\w*|directeur\w*\s+de\s+l\s+ingenierie\s+logicielle|director\s+of\s+it|software\s+engineering\s+director|"
            r"head\s+of\s+engineering|chef\w*\s+d\s+equipe\s+ti|chef\w*\s+d\s+equipe\s+systemes|gestionnaire\s+ti|responsable\s+ti|"
            r"gestionnaire.*gouvernance\s+ti|it\s+manager|chef\s+de\s+projet.*ti|gestionnaire\s+de\s+projet.*ti|"
            r"gestionnaire\s+du\s+programme\s+technique|technical\s+program\s+manager|gestionnaire\s+du\s+web|"
            r"delivery\s+lead)\b",
            cand_norm,
        ):
            return "20012", CNP_2021_TI_DICT["20012"]

        if re.search(
            r"\b(?:concepteur\w*\s+web|conceptrice\w*\s+web|web\s+designer|ui\s+ux|ux\s+ui|"
            r"product\s+service\s+designer|designer\s+de\s+service|accessibility\s+specialist|"
            r"accessibilite\s+web|medias\s+numeriques|digital\s+media)\b",
            cand_norm,
        ):
            return "21233", CNP_2021_TI_DICT["21233"]

        if re.search(
            r"\b(?:developpeur\w*\s+web|developpeuse\w*\s+web|web\s+developer|programmeur\w*\s+web|"
            r"front\s*end|full\s*stack|react|angular|vue\s*js|node\s*js|php|wordpress|drupal)\b",
            cand_norm,
        ):
            return "21234", CNP_2021_TI_DICT["21234"]

        if re.search(
            r"\b(?:ingenieur\w*\s+logiciel|software\s+engineer\w*|architecte\w*\s+logiciel\w*|"
            r"architecte\w*\s+organique\s+en\s+logiciels|architecte\w*\s+d\s+applications|"
            r"architecte\w*\s+de\s+solutions|architecture\s+de\s+solution|architecte\w*\s+d\s+infrastructure|"
            r"architecte\w*\s+infrastructure|devops|processus\s+de\s+developpement\s+et\s+d\s+exploitation|"
            r"site\s+reliability|\bsre\b|infonuagique|cloud|microprocesseur\w*|ordinateur\s+quantique|"
            r"deploiement\s+d\s+applications|solutions\s+engineer)\b",
            cand_norm,
        ):
            return "21231", CNP_2021_TI_DICT["21231"]

        if re.search(
            r"\b(?:developpeur\w*\s+de\s+logiciels?|developpeuse\w*\s+de\s+logiciels?|"
            r"developpeur\w*\s+logiciel\w*|software\s+developer\w*|developpeur\w*|developpeuse\w*|"
            r"developer\w*|programmeur\w*|programmeuse\w*|programmer\w*|analyste\s+programmeur\w*|"
            r"analyste\s+programmeuse\w*|back\s*end|python|java|net\b|c#|c\+\+|rails|servicenow|netsuite)\b",
            cand_norm,
        ):
            return "21232", CNP_2021_TI_DICT["21232"]

        if re.search(
            r"\b(?:developpeur\w*\s+de\s+systemes|programmeur\w*\s+de\s+systemes|"
            r"integration\s+des\s+systemes|integration\s+de\s+donnees|systemes\s+embarques|embedded\s+systems)\b",
            cand_norm,
        ):
            return "21230", CNP_2021_TI_DICT["21230"]

        if re.search(
            r"\b(?:analyste\w*\s+d\s+affaires?|analyste\w*\s+d\s+affaies|business\s+analyst|"
            r"analyste\w*\s+fonctionnel\w*|systemes\s+d\s+affaires|architecte\w*\s+de\s+systemes\s+commerciaux|"
            r"\bsap\b|\berp\b|dynamics|\bd365\b|salesforce|product\s+owner|product\s+manager|"
            r"chef\s+de\s+produit|transformation\s+d\s+entreprise|implantation\s+de\s+processus|\becm\b)\b",
            cand_norm,
        ):
            return "21221", CNP_2021_TI_DICT["21221"]

        if re.search(
            r"\b(?:analyste\w*(?:\s+en)?\s+informatique|analyste\w*\s+en\s+technologie|analyste\w*\s+ti|"
            r"analyste\w*\s+de\s+systemes|architecte\w*\s+de\s+systemes|specialiste\w*(?:\s+en)?\s+informatique|"
            r"specialiste\w*\s+en\s+configuration\s+informatique|stagiaire\w*(?:\s+en)?\s+informatique|stagiaire\s+ti|"
            r"conseiller\w*\s+en\s+informatique|consultant\w*\s+en\s+informatique|documentation\s+technique|"
            r"redacteur\w*\s+technique|redactrice\w*\s+technique|auditeur\w*\s+ti|gouvernance\s+ti)\b",
            cand_norm,
        ):
            return "21222", CNP_2021_TI_DICT["21222"]
        return None

    res_primary = _match_cnp_on_title(primary_norm)
    if res_primary is not None:
        return res_primary

    # L'intitulé réel ne contient aucun signal TI : on refuse les intitulés clairement hors TI
    # (vidéo, graphisme, e-commerce, CAO...) au lieu de se rabattre sur l'appellation CNP générique.
    if SOFT_NON_TI_TITLE_EXCLUSIONS.search(primary_norm):
        return None

    res_secondary = _match_cnp_on_title(secondary_norm)
    if res_secondary is not None and (competences or extract_tech_skills(title, description)):
        return res_secondary

    if re.search(
        r"\b(?:baccalaureat\s+en\s+informatique|dec\s+en\s+informatique|developpement\s+logiciel|"
        r"software\s+development|infrastructure\s+informatique|systemes\s+informatiques|"
        r"technologies\s+de\s+l\s+information|projets\s+technologiques)\b",
        d_norm,
    ):
        if re.search(r"\b(?:gestion\w*\s+des?\s+(?:projets?|operations)|responsable\s+de\s+projets?|programme)\b", t_norm):
            return "20012", CNP_2021_TI_DICT["20012"]
        return "21222", CNP_2021_TI_DICT["21222"]

    # Plus aucun code « 21222 » forcé par défaut : sans signal TI, l'offre est rejetée.
    return None


def is_ti_coherent_title(title: Optional[str], description: Optional[str] = None) -> bool:
    """
    Vérifie qu'un intitulé employeur est compatible avec un code CNP TI officiel (Guichet-Emplois) :
    rejette les intitulés hors TI (vidéo, graphisme...) et exige un signal TI (titre ou technologie).
    """
    t_norm = _normalize_for_match(title)
    if not t_norm:
        return True
    if NON_TI_TITLE_EXCLUSIONS.search(t_norm):
        return False
    probe = classify_cnp_2021(title, None, None, None)
    if probe is not None:
        return True
    if SOFT_NON_TI_TITLE_EXCLUSIONS.search(t_norm):
        return False
    return bool(extract_tech_skills(title, description))


def detect_ti_domain(
    title: Optional[str],
    description: Optional[str] = None,
    code_cnp: Optional[str] = None,
    competences: Optional[list[str]] = None,
) -> str:
    """Identifie le sous-domaine TI principal de l'offre parmi les 6 domaines canoniques."""
    t_norm = _normalize_for_match(title)
    d_norm = _normalize_for_match((description or "")[:1200])
    skills_set = {s.lower() for s in (competences or [])}

    if code_cnp == "21220" or re.search(
        r"\b(?:cybersecurit\w*|cyber\s*securit\w*|securite\s+informatique|securite\s+des\s+ti|devsecops|pentest\w*|infosec)\b",
        t_norm,
    ):
        return "cybersecurite"

    if code_cnp in ("21211", "21223") or re.search(
        r"\b(?:data|donnees|intelligence\s+artificielle|\bia\b|\bai\b|machine\s+learning|\bbi\b|business\s+intelligence|intelligence\s+d\s+affaires|database|\bdba\b|obiee|tableau|power\s+bi)\b",
        t_norm,
    ):
        return "data_ia"

    if re.search(
        r"\b(?:devops|infonuagique|cloud|site\s+reliability|\bsre\b|kubernetes|openshift|deploiement)\b",
        t_norm,
    ):
        return "devops_cloud"

    if code_cnp == "21233" or (
        re.search(
            r"\b(?:front\s*end|concepteur\w*\s+web|web\s+designer|ui\s+ux|ux\s+ui|react|angular|vue|integrateur\s+web|accessibilite|medias\s+numeriques|digital\s+media)\b",
            t_norm,
        )
        and not re.search(r"\b(?:full\s*stack|back\s*end|postgresql|python|java|c#)\b", t_norm)
    ):
        return "tech_frontend"

    if code_cnp in ("22220", "22221") or re.search(
        r"\b(?:soutien|support|help\s*desk|service\s+desk|depannage|technicien\w*|reseaux?|network\w*|administrateur\w*\s+systeme\w*|administrateur\w*\s+des\s+systemes|system\s+administrator|sysadmin|infrastructure|\bpos\b)\b",
        t_norm,
    ):
        return "tech_support"

    if code_cnp == "21234" and any(s in skills_set for s in ("react", "angular", "vue.js")) and "python" not in skills_set and "java" not in skills_set and "c#" not in skills_set:
        return "tech_frontend"

    if any(s in skills_set for s in ("kubernetes", "aws", "azure", "gcp")) and "ci/cd" in skills_set and re.search(r"\b(?:infrastructure|architecte|cloud|devops)\b", f"{t_norm} {d_norm}"):
        return "devops_cloud"

    if "ia / machine learning" in skills_set and re.search(r"\b(?:data|donnees|ia|ai|machine\s+learning)\b", d_norm):
        return "data_ia"

    return "tech_backend"


_MISSION_NOISE_SUBSTRINGS: tuple[str, ...] = (
    "semaines de vacances",
    "assurance collective",
    "régime de retraite",
    "programme d'accès à l'égalité",
    "équité en matière d'emploi",
    "numéro du permis cnesst",
    "veuillez envoyer votre cv",
    "horaire flexible",
    "options de conditions d'emploi",
    "à propos",
    "a propos",
    "qui sommes-nous",
    "qui sommes nous",
    "informations de base",
    "lieu de travail",
    "milieu de travail",
    "description du poste",
    "ta vie chez",
    "ta vie de stagiaire",
    "ancien.ne.s stagiaires",
    "anciens stagiaires",
    "plus grand réseau de collèges",
    "statut de l'emploi",
    "date d'affichage",
    "vous êtes à la recherche",
    "vous etes a la recherche",
    "tu es à la recherche",
    "tu recherches des défis",
    "établie au canada",
    "etablie au canada",
    "fondée en ",
    "fondee en ",
    "about ",
)
_MISSION_METADATA_PREFIX_RE = re.compile(
    r"^(?:[ée]tudes|scolarit[ée]|salaire|r[ée]mun[ée]ration|lieu|langues?|exp[ée]rience|statut|horaire|dur[ée]e|date)\s*:",
    re.I,
)


def _is_noisy_mission(text: str) -> bool:
    low = (text or "").strip().lower()
    if _MISSION_METADATA_PREFIX_RE.match(low):
        return True
    return any(noise in low for noise in _MISSION_NOISE_SUBSTRINGS)


def extract_key_missions(description: Optional[str], rdfa_tasks: Optional[list[str]] = None) -> list[str]:
    """Extrait la liste des responsabilités / tâches clés (`missions_cles`) d'une offre."""
    missions: list[str] = []
    seen: set[str] = set()

    def _add_mission(candidate: str) -> None:
        cleaned = re.sub(r"^[\s\-•*·▪‣\d.)]+", "", candidate).strip().rstrip(";")
        cleaned = re.sub(r"\s+", " ", cleaned)
        if len(cleaned) < 18 or len(cleaned) > 220:
            return
        if _is_noisy_mission(cleaned):
            return
        key = _normalize_for_match(cleaned)
        if key and key not in seen:
            seen.add(key)
            missions.append(cleaned)

    for task in rdfa_tasks or []:
        _add_mission(task)
        if len(missions) >= 6:
            return missions

    if not description:
        return missions

    m_ge_tasks = re.search(
        r"T[âa]ches\s*:\s*(.+?)(?:Syst[èe]mes de gestion|Domaine d'exp[ée]rience|Options de conditions|Exp[ée]rience\s*:|Renseignements|$)",
        description,
        re.I,
    )
    if m_ge_tasks:
        for sent in re.split(r"(?<=\.)\s+", m_ge_tasks.group(1)):
            _add_mission(sent)
            if len(missions) >= 6:
                return missions

    resp_section = description
    m_sec = re.search(
        r"(?:Principales\s+responsabilit[ée]s|Responsabilit[ée]s\s+principales|Responsabilit[ée]s\s+sp[ée]cifiques|"
        r"T[âa]ches\s+et\s+responsabilit[ée]s|Vos\s+responsabilit[ée]s|Ce\s+que\s+vous\s+ferez|"
        r"Votre\s+quotidien|Mandat|En\s+tant\s+que\s+[^,:\n]{3,60},\s*(?:tu|vous)|"
        r"Les\s+t[âa]ches\s+typiques|VOTRE\s+R[ÔO]LE|Key\s+Responsibilities)\s*:?\s*(.+)",
        description,
        re.I,
    )
    if m_sec:
        resp_section = m_sec.group(1)[:2500]
        resp_section = re.split(
            r"\b(?:Qualifications\s+et\s+exp[ée]rience|Exigences|Profil\s+recherch[ée]|Ce\s+que\s+vous\s+apportez|"
            r"Formation\s+et\s+exp[ée]rience|Required\s+Qualifications|Scolarit[ée])\b",
            resp_section,
            maxsplit=1,
            flags=re.I,
        )[0]

    for chunk in re.split(r"(?:•|\s+-\s+|;\s+|\.\s+)", resp_section):
        _add_mission(chunk)
        if len(missions) >= 6:
            break

    return missions


def extract_education_level(existing_edu: Optional[str], description: Optional[str]) -> Optional[str]:
    """Détermine le niveau d'études mentionné dans l'offre sans jamais inventer de donnée."""
    if existing_edu and existing_edu.strip():
        return existing_edu.strip()
    if not description:
        return None

    m_ge = re.search(r"[ÉE]tudes\s*:\s*([^\.]+)", description)
    if m_ge:
        val = m_ge.group(1).strip()
        if val and "aucun" not in val.lower():
            return val

    norm = _strip_accents(description.lower())
    if re.search(r"\b(?:dec|collegial|aec|cegep)\b", norm):
        if re.search(r"\b(?:baccalaureat|bachelor|universitaire)\b", norm):
            return "Collégial (DEC) ou Baccalauréat"
        return "Collégial (DEC / AEC)"
    if re.search(r"\b(?:doctorat|phd)\b", norm):
        return "Universitaire (Doctorat / PhD)"
    if re.search(r"\b(?:maitrise|master)\b", norm):
        return "Universitaire (Maîtrise / Master)"
    if re.search(r"\b(?:baccalaureat|bachelor|computer\s+science|genie\s+informatique|genie\s+logiciel)\b", norm):
        return "Universitaire (Baccalauréat)"
    if re.search(r"\b(?:dep|diplome\s+d\s*etudes\s+professionnelles)\b", norm):
        return "Professionnel (DEP)"
    if re.search(r"\b(?:diplome\s+en\s+informatique|diplome\s+postsecondaire)\b", norm):
        return "Diplôme postsecondaire en informatique (DEC ou Baccalauréat)"
    return None


_WORD_TO_DIGIT: dict[str, str] = {
    "un": "1",
    "une": "1",
    "one": "1",
    "deux": "2",
    "two": "2",
    "trois": "3",
    "three": "3",
    "quatre": "4",
    "four": "4",
    "cinq": "5",
    "five": "5",
    "six": "6",
    "sept": "7",
    "seven": "7",
    "huit": "8",
    "eight": "8",
    "neuf": "9",
    "nine": "9",
    "dix": "10",
    "ten": "10",
}
_WORD_NUM_RE = re.compile(
    r"\b(" + "|".join(_WORD_TO_DIGIT.keys()) + r")(?:\s*\(\s*\d{1,2}\s*\))?(?=\s+(?:a\s+|to\s+)?(?:ans?|annees?|years?|mois|months?)\b)"
)


def _normalize_exp_numbers(norm_text: str) -> str:
    """Convertit les nombres écrits en lettres (« trois ans », « deux (2) ans ») en chiffres arabes."""
    out = _WORD_NUM_RE.sub(lambda m: _WORD_TO_DIGIT[m.group(1)], norm_text)
    # Gère aussi « un a trois ans » -> « 1 a 3 ans » quand le premier nombre précède « a/to »
    out = re.sub(
        r"\b(" + "|".join(_WORD_TO_DIGIT.keys()) + r")\s+(a|to)\s+(\d{1,2})\s+(ans?|annees?|years?)\b",
        lambda m: f"{_WORD_TO_DIGIT[m.group(1)]} {m.group(2)} {m.group(3)} {m.group(4)}",
        out,
    )
    return out


def _is_valid_exp_summary(val: Optional[str]) -> bool:
    """Vérifie qu'une chaîne `experience_requise` exprime réellement une durée ou exigence d'expérience."""
    if not val:
        return False
    low = _strip_accents(val.strip().lower())
    if low.startswith("experience et specialisation"):
        return False
    return bool(re.search(r"(?:\b\d{1,2}\b|\b(?:aucun\w*|atout|stage|ans?|annees?|mois|years?|months?)\b)", low))


def parse_min_experience_years(
    exp_text: Optional[str],
    description: Optional[str] = None,
    est_stage: bool = False,
) -> Optional[float]:
    """
    Extrait le nombre minimal d'années d'expérience exigées (`float`) sans faux positifs
    (ignore l'âge d'admissibilité 15-30 ans, l'ancienneté de l'entreprise « depuis 40 ans » et les vacances).
    Retourne `0.0` si aucune expérience n'est requise (`Aucune`, `Stage`, `Expérience un atout`), ou `None` si non précisé.
    """
    if est_stage:
        return 0.0

    for candidate in (exp_text, description):
        if not candidate or not _is_valid_exp_summary(candidate if candidate is exp_text else "1 an"):
            continue
        norm = _normalize_exp_numbers(_strip_accents(candidate.lower()))
        # Masque les faux positifs fréquents (historique entreprise, âge programme jeunesse, vacances)
        norm = re.sub(r"(?:depuis\s+(?:plus\s+de\s+)?|plus\s+de\s+|fonde\w*\s+il\s+y\s+a\s+)\d{2,3}\s+ans", " ", norm)
        norm = re.sub(r"avoir\s+entre\s+\d{1,2}\s+et\s+\d{1,2}\s+ans", " ", norm)
        norm = re.sub(r"vacances?\s+apres\s+\d{1,2}\s+ans?", " ", norm)

        if candidate is exp_text:
            if any(k in norm for k in ("aucune", "aucun", "experience un atout", "un atout", "sans experience")):
                return 0.0
            m_less = re.search(r"moins\s+de\s+1\s*an|(\d{1,2})\s*mois\s+a\s+moins\s+de\s+(\d{1,2})\s*(?:mois|an)", norm)
            if m_less:
                m1 = int(m_less.group(1)) if m_less.group(1) else 6
                return round(min(0.9, m1 / 12.0), 2)
            m_months_only = re.search(r"\b(\d{1,2})\s*(?:mois|months?)\b", norm)
            if m_months_only and not re.search(r"\b\d{1,2}\s*(?:ans?|annees?|years?)\b", norm):
                return round(int(m_months_only.group(1)) / 12.0, 2)
            m_yr = re.search(r"\b(\d{1,2})\s*(?:a|-|–|to|\+)?\s*(?:\d{1,2}\s*)?(?:ans?|annees?|years?)\b", norm)
            if m_yr:
                val = int(m_yr.group(1))
                if val <= 20:
                    return float(val)

        # Recherche contextualisée dans une description complète
        patterns = (
            r"(?:minimum\s+(?:de\s+|of\s+)?|au\s+moins\s+|at\s+least\s+|cumuler\s+|posseder\s+(?:au\s+moins\s+|un\s+minimum\s+de\s+)?)(\d{1,2})\s*\+?\s*(?:ans?|annees?|years?)\s+(?:d['’\s]*experience|dans\s+un\s+role|pertinent|en\s+)",
            r"experience\s+(?:minimale|requise|confirmee|pertinente)?\s*(?:de|:|\()\s*(\d{1,2})\s*(?:a|-|–|to|\+)?\s*(?:\d{1,2})?\s*(?:ans?|annees?|years?)",
            r"\b(\d{1,2})\s*(?:a|-|–|to)\s*\d{1,2}\s*(?:ans?|annees?|years?)\s+(?:d['’\s]*(?:experience|\w+\s+experience)|of\s+(?:\w+\s+)?experience|dans\s+un\s+(?:environnement|role))",
            r"\b(\d{1,2})\s*\+?\s*(?:ans?|annees?|years?)\s+(?:et\s+plus\s+|ou\s+plus\s+)?(?:d['’\s]*experience|of\s+(?:\w+\s+)?experience|dans\s+un\s+role\s+de)",
        )
        for pat in patterns:
            m = re.search(pat, norm)
            if m:
                yrs = int(m.group(1))
                if 0 < yrs <= 20:
                    return float(yrs)
        m_m = re.search(r"\b(\d{1,2})\s*mois\s+d['’\s]*experience", norm)
        if m_m:
            return round(int(m_m.group(1)) / 12.0, 2)

    return None


def extract_experience_and_seniority(
    title: Optional[str],
    description: Optional[str],
    est_stage: bool = False,
    existing_exp: Optional[str] = None,
    default_seniority: str = "Intermédiaire",
) -> tuple[Optional[str], str]:
    """
    Extrait `(experience_requise, niveau_seniorite)`.
    `niveau_seniorite` vaut pour les offres : `Étudiant / Stage`, `Junior / DEC`, `Intermédiaire`, `Senior`
    (ou `default_seniority` pour un CV sans signal explicite).
    """
    exp_str: Optional[str] = existing_exp.strip() if (existing_exp and _is_valid_exp_summary(existing_exp)) else None
    if exp_str and len(exp_str) > 65:
        exp_str = re.split(r"(?:;|Comp[ée]tences\s+techniques|\n)", exp_str, maxsplit=1)[0].strip()[:65]
    desc = description or ""

    if desc:
        m_ge_exp = re.search(r"Exp[ée]rience\s*:\s*([^\.\n;]+)", desc)
        if m_ge_exp:
            ge_candidate = m_ge_exp.group(1).strip()
            if _is_valid_exp_summary(ge_candidate) and (not exp_str or not re.search(r"\d", exp_str)):
                exp_str = ge_candidate

    if not exp_str and desc:
        norm_d = _normalize_exp_numbers(_strip_accents(desc.lower()))
        norm_d = re.sub(r"(?:depuis\s+(?:plus\s+de\s+)?|plus\s+de\s+)\d{2,3}\s+ans", " ", norm_d)
        norm_d = re.sub(r"avoir\s+entre\s+\d{1,2}\s+et\s+\d{1,2}\s+ans", " ", norm_d)
        norm_d = re.sub(r"vacances?\s+apres\s+\d{1,2}\s+ans?", " ", norm_d)

        m_range = re.search(
            r"(?:experience\s+(?:de\s+)?|\b)(\d{1,2})\s*(?:a|-|–|to)\s*(\d{1,2})\s*(?:ans?|annees?|years?)(?:\s+(?:d['’\s]*experience|of\s+(?:\w+\s+)?experience|dans\s+un))?",
            norm_d,
        )
        if m_range and ("experience" in m_range.group(0) or "experience" in norm_d[max(0, m_range.start() - 35) : m_range.end() + 35]):
            y1, y2 = int(m_range.group(1)), int(m_range.group(2))
            if 0 < y1 <= 20 and y1 <= y2 <= 25:
                exp_str = f"{y1} à {y2} ans"
        if not exp_str:
            m_min = re.search(
                r"(?:minimum\s+(?:de\s+|of\s+)?|au\s+moins\s+|at\s+least\s+|posseder\s+un\s+minimum\s+de\s+|experience\s+confirmee\s*\(\s*)(\d{1,2})\s*\)?\s*\+?\s*(?:ans?|annees?|years?)",
                norm_d,
            )
            if m_min and int(m_min.group(1)) <= 20:
                exp_str = f"{int(m_min.group(1))} ans minimum"
            else:
                m_yrs = re.search(
                    r"\b(\d{1,2})\s*\+?\s*(?:ans?|annees?|years?)\s+(?:ou\s+plus\s+|et\s+plus\s+)?(?:d['’\s]*experience|of\s+(?:\w+\s+)?experience|dans\s+un\s+role\s+de)",
                    norm_d,
                )
                if m_yrs and int(m_yrs.group(1)) <= 20:
                    exp_str = f"{int(m_yrs.group(1))} ans"
                else:
                    m_months = re.search(r"\b(\d{1,2})\s*mois\s+d['’\s]*experience", norm_d)
                    if m_months:
                        exp_str = f"{int(m_months.group(1))} mois"

    if not exp_str and est_stage:
        exp_str = "Aucune (Stage)"

    t_norm = _normalize_for_match(title)
    title_is_stage = bool(re.search(r"\b(?:stage|stagiaire|intern|internship|co\s*op|etudiant\w*)\b", t_norm))
    title_is_senior = bool(
        re.search(
            r"\b(?:senior|sr|principal\w*|lead|chef\w*|directeur\w*|directrice\w*|director|head|architecte\w*|architect|gestionnaire|manager)\b",
            t_norm,
        )
    )
    if title_is_stage or (est_stage and not title_is_senior):
        return exp_str, "Étudiant / Stage"

    min_yrs = parse_min_experience_years(exp_str, description=None, est_stage=False)

    if title_is_senior or (min_yrs is not None and min_yrs >= 5.0):
        return exp_str, "Senior"

    if min_yrs is not None:
        if min_yrs >= 2.0:
            return exp_str, "Intermédiaire"
        return exp_str, "Junior / DEC"

    if re.search(r"\b(?:niveau\s+3|level\s+3|tier\s+3|n3)\b", t_norm):
        return exp_str, "Senior"

    if re.search(r"\b(?:junior|jr|debutant\w*|entry\s+level|niveau\s+1|level\s+1|tier\s+1|n1)\b", t_norm):
        return exp_str, "Junior / DEC"

    if re.search(r"\b(?:intermediaire|intermediate|int|niveau\s+2|level\s+2|tier\s+2|n2)\b", t_norm):
        return exp_str, "Intermédiaire"

    if re.search(r"\b(?:technicien\w*|agent\w*\s+de\s+soutien|soutien\s+technique|help\s*desk|desktop\s+support|bureau\s+de\s+depannage)\b", t_norm):
        return exp_str, "Junior / DEC"

    return exp_str, default_seniority


def _parse_number_token(token: str, has_k: bool = False) -> Optional[float]:
    cleaned = token.replace(" ", "").replace("\u00a0", "").replace("\u202f", "")
    if not cleaned:
        return None
    dec = re.search(r"[.,](\d{1,2})$", cleaned)
    try:
        if dec:
            whole = re.sub(r"[.,]", "", cleaned[: dec.start()]) or "0"
            val = float(f"{whole}.{dec.group(1)}")
        else:
            val = float(re.sub(r"[.,]", "", cleaned))
        return round(val * 1000.0 if has_k else val, 2)
    except ValueError:
        return None


def parse_salary_details(
    salaire_str: Optional[str],
    description: Optional[str] = None,
    title: Optional[str] = None,
) -> tuple[Optional[str], Optional[float], Optional[float], Optional[str]]:
    """Extrait `(salaire_texte, salaire_min, salaire_max, unite_salaire)` sans conversion implicite."""
    raw_sal = _clean_text(salaire_str)

    if not raw_sal and (description or title):
        search_space = f"{title or ''} {description or ''}"
        m_desc_sal = (
            re.search(
                r"Salaire\s*:\s*Entre\s+([\d\s,.]+)\s*\$\s*et\s*([\d\s,.]+)\s*\$\s*(?:/\s*(heure|an|ann[ée]e)|de\s+l[’']heure|par\s+ann[ée]e)",
                search_space,
                re.I,
            )
            or re.search(
                r"salaire[^.:\n]{0,45}peut\s+varier\s+entre\s+([\d\s,.]+)\s*\$\s*et\s*([\d\s,.]+)\s*\$\s*(de\s+l[’']heure|/\s*h|par\s+ann[ée]e)",
                search_space,
                re.I,
            )
            or re.search(
                r"Salaire\s*:\s*(\d{2,3}\s*000)\s*\$\s*[\?à\-–]\s*(\d{2,3}\s*000)\s*\$",
                search_space,
                re.I,
            )
            or re.search(
                r"\b(\d{2,3})\s*k\s*\$\s*à\s*(\d{2,3})\s*k\s*\$",
                search_space,
                re.I,
            )
            or re.search(
                r"[–\-]\s*(\d{2}(?:[,.]\d{1,2})?)\s*\$\s*/\s*h\b",
                search_space,
                re.I,
            )
        )
        if m_desc_sal:
            raw_sal = m_desc_sal.group(0).strip(" –-:")

    if not raw_sal:
        return None, None, None, None

    sal_part = re.split(r"/\s*\d+\s*heures", raw_sal, flags=re.I)[0]
    norm_s = _strip_accents(sal_part.lower())

    unit: Optional[str] = None
    if re.search(r"\b(?:heure|hour|hourly|hr)\b|/\s*h(?:eure)?\b", norm_s):
        unit = "heure"
    elif re.search(r"\b(?:jour|day|daily)\b", norm_s):
        unit = "jour"
    elif re.search(r"\b(?:semaine|week|weekly)\b", norm_s):
        unit = "semaine"
    elif re.search(r"\b(?:mois|month|monthly)\b", norm_s):
        unit = "mois"
    elif re.search(r"\b(?:annee|annuel|annuelle|an|year|yearly|annual)\b", norm_s):
        unit = "année"

    amount_re = re.compile(
        r"(?P<num>\d{1,3}(?:[ \u00a0\u202f,.]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)\s*(?P<k>[kK])?"
    )
    amounts: list[float] = []
    for m in amount_re.finditer(sal_part):
        val = _parse_number_token(m.group("num"), bool(m.group("k")))
        if val is not None and val > 0:
            amounts.append(val)
        if len(amounts) >= 2:
            break

    if not amounts:
        return raw_sal, None, None, unit

    min_v = amounts[0]
    max_v = amounts[1] if len(amounts) > 1 else amounts[0]
    if max_v < min_v:
        min_v, max_v = max_v, min_v

    if unit is None and min_v >= 25000:
        unit = "année"

    return raw_sal, min_v, max_v, unit


@lru_cache(maxsize=1)
def _load_quebec_regions_index() -> dict[str, str]:
    """Charge l'index des municipalités et arrondissements du Québec vers les 17 régions administratives."""
    index = dict(QUEBEC_CITY_TO_REGION_FALLBACK)
    candidate_csvs = [
        Path(__file__).parent / "regions_quebec.csv",
    ]
    for csv_path in candidate_csvs:
        if csv_path.is_file():
            try:
                with csv_path.open(encoding="utf-8-sig", newline="") as f:
                    for row in csv.DictReader(f, delimiter=";"):
                        nom = _normalize_for_match(row.get("nom"))
                        reg = re.sub(r"\s*\(\d+\)\s*$", "", row.get("region") or "").strip()
                        if nom and reg and nom not in index:
                            index[nom] = reg
                break
            except OSError:
                continue
    return index


def resolve_quebec_location(
    lieu: Optional[str],
    province: Optional[str] = "QC",
    description: Optional[str] = None,
    code_postal: Optional[str] = None,
) -> tuple[Optional[str], str, Optional[str], Optional[str]]:
    """Extrait `(ville, province_normalisee, region_administrative, code_postal)`."""
    raw_loc = (lieu or "").strip()
    prov = (province or "QC").strip()
    if prov.lower() in ("quebec", "québec", "qc"):
        prov = "QC"

    m_prov = re.search(r"(?:\(([A-Z]{2})\)|,\s*([A-Z]{2})\b)", raw_loc)
    if m_prov:
        detected_p = m_prov.group(1) or m_prov.group(2)
        if detected_p in {"QC", "ON", "BC", "AB", "MB", "SK", "NS", "NB", "NL", "PE", "YT", "NT", "NU"}:
            prov = detected_p

    city: Optional[str] = None
    if raw_loc and not any(
        k in _strip_accents(raw_loc.lower())
        for k in (
            "teletravail",
            "differentes regions",
            "lieu de travail indetermine",
            "amerique du nord",
            "worldwide",
            "non specifie",
        )
    ):
        cleaned_city = re.sub(r"\s*\([^)]*\)", "", raw_loc)
        cleaned_city = re.sub(r",\s*[A-Za-z]{2,}\s*$", "", cleaned_city)
        cleaned_city = re.sub(r"\b(?:City|Hybride|Télétravail|Sur\s+place|Sur\s+la\s+route)\b", "", cleaned_city, flags=re.I).strip(" ,-")
        if cleaned_city and cleaned_city.lower() not in ("canada", "qc", "quebec", "ontario"):
            city = cleaned_city
        elif cleaned_city.lower() in ("quebec", "québec") and ("city" in raw_loc.lower() or "(qc)" in raw_loc.lower() or ", qc" in raw_loc.lower()):
            city = "Québec"

    region_admin: Optional[str] = None
    if prov == "QC" and city:
        idx = _load_quebec_regions_index()
        city_key = _normalize_for_match(city)
        region_admin = idx.get(city_key)
        if not region_admin:
            city_key_short = re.sub(r"^ville\s+de\s+", "", city_key)
            region_admin = idx.get(city_key_short)

    postal = code_postal.strip().upper() if code_postal and code_postal.strip() else None
    if not postal and description:
        m_pc = POSTAL_CODE_RE.search(description)
        if m_pc:
            postal = f"{m_pc.group(1).upper()} {m_pc.group(2).upper()}"

    return city, prov, region_admin, postal


def extract_candidate_location(cv_text: str) -> tuple[Optional[str], Optional[str]]:
    """
    Extrait `(ville_detectee, region_administrative)` depuis l'en-tête ou les coordonnées d'un CV,
    sans confondre « au Québec » (province) ni la ville d'une université citée plus bas avec le domicile.
    Retourne `(None, None)` si aucune municipalité n'est détectée.
    """
    if not cv_text:
        return None, None
    idx = _load_quebec_regions_index()
    lines = [ln.strip() for ln in cv_text.splitlines() if ln.strip()]

    # Priorité aux lignes d'en-tête (avant la première section) et aux mentions explicites « Ville / Lieu / Adresse : »
    candidate_lines: list[str] = []
    reached_section = False
    section_hdr_re = re.compile(
        r"^(?:#{1,4}\s*)?(?:formation|education|etudes|experiences?|competences?|projets?|realisations?|objectif|profil|sommaire|resume|langues?|interets?|certifications?)\b"
    )
    for i, ln in enumerate(lines):
        low = _strip_accents(ln.lower()).lstrip("#*-• ").strip()
        is_explicit_loc = bool(re.match(r"^(?:ville|lieu|adresse|localisation|domicile|region)\s*:", low))
        if section_hdr_re.match(low) and len(low) <= 48 and not is_explicit_loc:
            reached_section = True
        has_contact_or_prov_sep = any(c in low for c in ("@", "555-", "(418)", "(514)", "(819)", "(450)", "|")) or bool(
            re.search(r"(?:[—–]\s*[a-zà-ÿ'\-\s]{2,25}\s*\(\s*qc\s*\)|,\s*qc\b|\(\s*qc\s*\))", ln, re.I)
        )
        is_school_only = any(s in low for s in ("universite", "polytechnique", "uqam", "cegep", "college")) and not has_contact_or_prov_sep
        if is_explicit_loc or (not reached_section and i < 10 and not is_school_only):
            candidate_lines.append(ln)

    for ln in candidate_lines:
        # Cas explicite « Québec (QC) », « Québec, QC », « Ville de Québec », « à Québec »
        if re.search(r"\b(?:qu[ée]bec\s*(?:\(\s*qc\s*\)|,\s*qc\b)|ville\s+de\s+qu[ée]bec|[àa]\s+qu[ée]bec)\b", ln, re.I):
            return "Québec", "Capitale-Nationale"

        segments = re.split(r"\s*[|•—–;]\s*", ln)
        for seg in segments:
            seg_clean = re.sub(r"^(?:ville|lieu|adresse|localisation|domicile)\s*:\s*", "", seg.strip(), flags=re.I)
            city, _, reg, _ = resolve_quebec_location(seg_clean, province="QC")
            if city and reg:
                return city, reg

            # Recherche d'une ville connue entourée de séparateurs dans une phrase d'en-tête (« Étudiant à Lévis — ... »)
            m_at = re.search(r"\b(?:[àa]|bas[ée]e?\s+[àa])\s+([A-ZÀ-Ÿ][A-Za-zÀ-ÿ'\-\s]{2,28}?)(?=\s*(?:[,\(|—–\-]|pour|en\b|$))", seg_clean)
            if m_at:
                cand_c = m_at.group(1).strip()
                ckey = _normalize_for_match(cand_c)
                if ckey == "quebec":
                    return "Québec", "Capitale-Nationale"
                if ckey in idx:
                    return cand_c, idx[ckey]

    return None, None


def compute_dec_relevance_score(offer: JobBankOffer) -> int:
    """Calcule le score de pertinence (`0` à `100`) d'une offre TI pour un étudiant au DEC."""
    score = 0

    if offer.statut_stage == "confirmed_stage":
        score += 35
    elif offer.statut_stage == "possible_stage":
        score += 28
    elif offer.niveau_seniorite == "Étudiant / Stage":
        score += 32
    elif offer.niveau_seniorite == "Junior / DEC":
        score += 26
    elif offer.niveau_seniorite == "Intermédiaire":
        score += 16
    else:
        score += 6

    edu_norm = _strip_accents((offer.niveau_etudes or "").lower())
    if any(k in edu_norm for k in ("collegial", "dec", "aec", "cegep", "dep")):
        score += 20
    elif not edu_norm or "diplome postsecondaire" in edu_norm:
        score += 14
    elif "baccalaureat" in edu_norm:
        score += 8
    else:
        score += 2

    num_skills = len(offer.competences_cles or [])
    if num_skills >= 1:
        score += min(25, 5 + num_skills * 4)

    if offer.region_administrative in ("Capitale-Nationale", "Chaudière-Appalaches") or offer.modalite in ("Télétravail", "Hybride"):
        score += 12
    elif offer.province in ("QC", "QC/CA"):
        score += 9
    else:
        score += 5

    if offer.description and len(offer.description) > 100:
        score += 3
    if offer.missions_cles:
        score += 3
    if offer.salaire_min is not None:
        score += 2

    return max(0, min(100, score))


def clean_guichet_partner_boilerplate(
    description: Optional[str],
    current_emp_title: Optional[str] = None,
    current_date_fin: Optional[str] = None,
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Nettoie le texte d'interface Guichet-Emplois sur les fiches partenaires."""
    if not description:
        return None, current_emp_title, current_date_fin

    emp_title = current_emp_title
    date_fin = current_date_fin
    cleaned = re.sub(r"</span\s*$", "", description).strip()

    if not emp_title:
        m_app = re.search(
            r"Appellation affich[ée]e sur [^-]+-\s*(.+?)\s+Publi[ée]e le \d{1,2}\s+\w+\s+\d{4}",
            cleaned,
        )
        if m_app:
            emp_title = _clean_text(m_app.group(1))
        else:
            m_po = re.match(r"^Poste offert\s*:?\s*([^\(\n]{4,95})", cleaned)
            if m_po:
                emp_title = _clean_text(m_po.group(1))

    if not date_fin:
        m_exp = re.search(r"Publi[ée]e jusqu[’']au\s+(\d{4}-\d{2}-\d{2})", cleaned)
        if m_exp:
            date_fin = m_exp.group(1)

    if "Ajouter aux favoris Vos favoris" in cleaned:
        m_info = re.search(
            r"Renseignements sur l[’']emploi\s+(.+?)(?:\s+Voir l[’']offre d[’']emploi compl[èe]te|\s+Publi[ée]e jusqu[’']au|\s+Avis important)",
            cleaned,
        )
        parts = []
        if emp_title:
            parts.append(f"Intitulé employeur : {emp_title}.")
        if m_info:
            parts.append(f"Caractéristiques de l'offre : {m_info.group(1).strip()}.")
        if parts:
            cleaned = " ".join(parts)

    return _clean_text(cleaned), emp_title, date_fin


def enrich_offer_metadata(
    offer: JobBankOffer,
    rdfa_tasks: Optional[list[str]] = None,
    student_filter: bool = False,
) -> JobBankOffer:
    """Applique l'ensemble des enrichissements métier sur une offre `JobBankOffer`."""
    offer.url = normalize_job_url(offer.url)
    if offer.url_partenaire:
        offer.url_partenaire = normalize_job_url(offer.url_partenaire)

    offer.titre = _clean_text(offer.titre)
    offer.titre_employeur = _clean_text(offer.titre_employeur)
    offer.entreprise = _clean_text(offer.entreprise)
    offer.lieu = _clean_text(offer.lieu)
    if offer.description:
        offer.description = _clean_text(offer.description)

    if offer.source == "guichet-emplois" and offer.description:
        offer.description, offer.titre_employeur, offer.date_fin = clean_guichet_partner_boilerplate(
            offer.description,
            offer.titre_employeur,
            offer.date_fin,
        )

    detected_skills = extract_tech_skills(
        offer.titre,
        offer.titre_employeur,
        offer.cnp_title,
        offer.description,
        " ".join(offer.competences_cles or []),
    )
    offer.competences_cles = detected_skills

    stage_st = detect_stage_status(offer.titre_employeur or offer.titre, offer.description, student_filter=student_filter)
    if stage_st == "not_indicated" and (offer.type_poste or "").strip().lower() in ("stage", "intern", "internship"):
        stage_st = "confirmed_stage"
    offer.stage_status = stage_st
    if offer.est_stage and (not offer.type_poste or offer.type_poste in ("Temps plein", "FULL_TIME")):
        offer.type_poste = "Stage"

    if offer.origine_cnp == "officiel" and offer.code_cnp in CNP_2021_TI_DICT:
        if not is_ti_coherent_title(offer.titre_employeur or offer.titre, offer.description):
            offer.code_cnp = None
            offer.origine_cnp = None
    cnp_res = classify_cnp_2021(
        title=offer.titre_employeur or offer.titre,
        description=offer.description,
        cnp_title=offer.cnp_title or offer.titre,
        competences=offer.competences_cles,
        source=offer.source,
    )
    if cnp_res:
        if offer.origine_cnp != "officiel":
            offer.code_cnp = cnp_res[0]
            # Origine traçable : intitulé vs description (aucun code forcé par défaut)
            if _normalize_for_match(offer.titre_employeur or offer.titre) and classify_cnp_2021(
                offer.titre_employeur or offer.titre, None, offer.cnp_title, offer.competences_cles, source=offer.source
            ):
                offer.origine_cnp = "titre"
            else:
                offer.origine_cnp = "description"
        if not offer.cnp_title:
            offer.cnp_title = cnp_res[1]
    elif offer.origine_cnp != "officiel":
        offer.code_cnp = None
        offer.origine_cnp = None

    offer.description_complete = has_full_description(offer.description)

    offer.domaine_ti = detect_ti_domain(
        title=offer.titre_employeur or offer.titre,
        description=offer.description,
        code_cnp=offer.code_cnp,
        competences=offer.competences_cles,
    )

    has_noisy_missions = any(_is_noisy_mission(m) for m in (offer.missions_cles or []))
    if not offer.missions_cles or rdfa_tasks or (offer.description and has_noisy_missions):
        extracted_missions = extract_key_missions(offer.description, rdfa_tasks=rdfa_tasks)
        if extracted_missions:
            offer.missions_cles = extracted_missions
        elif has_noisy_missions:
            offer.missions_cles = [m for m in (offer.missions_cles or []) if not _is_noisy_mission(m)]

    offer.niveau_etudes = extract_education_level(offer.niveau_etudes, offer.description)
    offer.experience_requise, offer.niveau_seniorite = extract_experience_and_seniority(
        title=offer.titre_employeur or offer.titre,
        description=offer.description,
        est_stage=offer.est_stage,
        existing_exp=offer.experience_requise,
    )

    sal_txt, sal_min, sal_max, sal_unit = parse_salary_details(
        offer.salaire,
        description=offer.description,
        title=offer.titre_employeur or offer.titre,
    )
    if offer.salaire is None and sal_txt:
        offer.salaire = sal_txt
    if offer.salaire_min is None and sal_min is not None:
        offer.salaire_min = sal_min
    if offer.salaire_max is None and sal_max is not None:
        offer.salaire_max = sal_max
    if not offer.unite_salaire and sal_unit:
        offer.unite_salaire = sal_unit

    ville, prov_norm, reg_admin, postal = resolve_quebec_location(
        lieu=offer.lieu,
        province=offer.province,
        description=offer.description,
        code_postal=offer.code_postal,
    )
    offer.ville = offer.ville or ville
    if offer.province in ("Quebec", "Québec", ""):
        offer.province = prov_norm
    offer.region_administrative = offer.region_administrative or reg_admin
    offer.code_postal = offer.code_postal or postal

    if offer.modalite and _strip_accents(offer.modalite.lower()) in ("a distance", "teletravail", "remote"):
        offer.modalite = "Télétravail"
    elif not offer.modalite and offer.description:
        low_d = _strip_accents(offer.description.lower())
        if "hybride" in low_d or "hybrid" in low_d:
            offer.modalite = "Hybride"
        elif "teletravail" in low_d or "100% remote" in low_d:
            offer.modalite = "Télétravail"
        elif "sur place" in low_d or "presentiel" in low_d:
            offer.modalite = "Sur place"

    offer.content_hash = compute_content_hash(
        url=offer.url,
        title=offer.titre_employeur or offer.titre,
        company=offer.entreprise,
        summary=offer.description,
    )
    offer.score_pertinence_dec = compute_dec_relevance_score(offer)
    return offer

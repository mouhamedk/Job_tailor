# Fiche de Présentation du Projet — JobTailor

**Auteur :** Mamadou (`mouhamedk`)  
**Cours :** `420-SV2-OQ` — Collège O'Sullivan de Québec  
**Dépôt GitHub :** `https://github.com/mouhamedk/Job_tailor`  
**Date :** 16 décembre 2026

---

## 1. Problématique & Objectif du Projet

Pour un étudiant ou un diplômé en informatique au Québec, la recherche d'un stage ou d'un emploi TI se heurte à trois obstacles concrets : la dispersion des offres sur de multiples portails, la présence de bruit (annonces expirées, doublons multi-sites, résumés partenaires incomplets, postes hors cible) et le risque de candidater sur des postes inadaptés au niveau réel d'expérience ou éloignés géographiquement.

**JobTailor** répond à ce besoin par une chaîne logicielle Python **100 % déterministe (sans LLM ni API payante, 0 $)** qui :
1. **Collecte de manière éthique et traçable** des offres TI québécoises et canadiennes sur **5 plateformes complémentaires**.
2. **Assainit, normalise et fusionne** les annonces selon les **14 codes CNP 2021 TI** et les **17 régions administratives du Québec**, **sans jamais inventer de compétences**.
3. **Analyse le CV réel du candidat** (`.pdf`, `.docx`, `.md`, `.txt`, `.json`), **filtre strictement les offres cohérentes** avec son statut (stage/emploi), ses années d'expérience, son diplôme et sa zone géographique, puis génère un **plan d'adaptation du CV (méthode STAR)** et une **lettre personnalisée (*Vous / Moi / Nous*)** avec traçabilité complète des faits utilisés.

---

## 2. Architecture Modulaire & Flux de Données

```mermaid
flowchart LR
    A["5 Sources Web / API (collecteurs/)"] --> B["Gardien HTTP & Cache 24h (cache_http.py)"]
    B --> C["Enrichissement CNP & Régions (enrichissement.py)"]
    C --> D["Fusion inter-sites & Historique (pipeline.py)"]
    D --> E["Base Unifiée JSON / CSV & Format Commun 18 champs (data/)"]
    E --> F["Interface Web & Assistant CV / Lettre (vue_web.py + assistant_et_interface.py)"]
```

| Module / Dossier | Responsabilité technique |
| --- | --- |
| [`poc_guichet_cnp_v2.py`](poc_guichet_cnp_v2.py) | Point d'entrée CLI unifié (`--collecte-complete`, `--consolider-data`, `--filtrer`, `--cv`, `--lettre`, `--format-commun`, `--html`, `--nouveautes`, `--nettoyer-cache`, `--purger`, `--verifier`, `--web`). |
| [`vue_web.py`](vue_web.py) | Serveur Web local (`http://127.0.0.1:8000`, bibliothèque standard Python) organisé en 5 onglets orientés candidat : *Explorer*, *Ma sélection*, *Assistant CV & Lettre*, *Nouveautés & Marché*, *Diagnostic & Collecte*. |
| [`modele.py`](modele.py) | Modèle de données canonique `JobBankOffer` (44 champs typés incluant `origine_cnp`, `description_complete`, `doublons`, `nouvelle`, `content_hash`). |
| [`cache_http.py`](cache_http.py) | Vérification `/robots.txt` *fail-closed*, respect des délais (`Crawl-delay`), coupe-circuit immédiat sur `401/403/429`, cache disque atomique 24 h et nettoyage ciblé. |
| [`collecteurs/`](collecteurs/__init__.py) | 5 collecteurs dédiés (`guichet_emplois.py`, `jobboom.py`, `talent.py`, `jobillico.py`, `remotive.py`) + parseur partagé JSON-LD `JobPosting` et contrôle de fraîcheur (`commun.py`). |
| [`enrichissement.py`](enrichissement.py) | Réparation d'encodage, classification sur les 14 codes CNP 2021 TI, extraction vérifiée des technologies (avec exclusion des négations), salaires, années d'expérience et 17 régions via [`regions_quebec.csv`](regions_quebec.csv). |
| [`pipeline.py`](pipeline.py) | Orchestration multi-sources, déduplication et fusion sans perte, suivi des nouveautés/disparues (`historique-collectes.csv`), écritures atomiques et suite d'audit `--verifier` (21 règles). |
| [`assistant_et_interface.py`](assistant_et_interface.py) | Extraction bornée `.pdf` / `.docx` / `.md` / `.txt` / `.json`, filtrage strict d'éligibilité profil/zone, Score d'adéquation (`/100`), plan CV STAR, lettre *Vous / Moi / Nous*, export Format Commun (`JobOffer` 18 champs) et portail HTML autonome. |
| [`test_poc_guichet_cnp_v2.py`](test_poc_guichet_cnp_v2.py) | Suite de **50 tests unitaires 100 % hors ligne** appuyée sur `fixtures/` et `cv_exemples_test/`, exécutable via [`tester_tout.ps1`](tester_tout.ps1). |

---

## 3. Collecte Multi-Sources & Respect Éthique des Plateformes

| Plateforme | Offres unifiées (16 déc.) | Méthode d'extraction | Politique de politesse appliquée |
| --- | :-: | --- | --- |
| **1. Guichet-Emplois Canada** | **66** | Recherche par les **14 codes CNP TI** (`fn21`, `fprov=QC`), priorité aux annonces déposées directement sur le portail (`fsrc=16`) + 1 page ouverte aux partenaires ; extraction RDFa/DOM et code officiel `aa_jobbank_job_noccode`. | `robots.txt` vérifié · **`Crawl-delay: 5.0 s`** respecté · cache 24 h |
| **2. Jobboom Québec** | **71** | Pagination de la catégorie *Technologies et médias numériques* (`_i10lfr?sortBy=date`) jusqu'à épuisement des nouvelles cartes + extraction JSON-LD `JobPosting`. | `robots.txt` vérifié · délai `1.5–2.0 s` · cache 24 h |
| **3. Talent.com Canada** | **71** | 8 requêtes TI ciblées couvrant les familles CNP TI (Québec & Montréal) + extraction JSON-LD `@graph` et coordonnées GPS (`latitude`, `longitude`). | `robots.txt` vérifié · délai `1.5–2.0 s` · cache 24 h |
| **4. Jobillico Québec** | **36** | 6 requêtes TI ciblées (Québec & Montréal) + extraction JSON-LD `JobPosting`. | `robots.txt` vérifié · délai `1.5–2.0 s` · cache 24 h |
| **5. Remotive (API)** | **4** | API REST publique JSON (`software-dev` et `data`), filtrée sur les postes télétravail ouverts au **Canada**. | **Plafond strict ≤ 2 requêtes / passe** (sous la limite officielle de 4/jour) · cache 24 h |
| **Total unifié (`data/offres_unifiees.json`)** | **248** | **243 / 248 (98,0 %)** descriptions complètes (`5` résumés partenaires signalés) · **210 / 248** avec technos détectées (`38` gardent `[]`) · **8 fusions inter-sources** (`doublons`) | **0 offre pré-2026** · **0 offre expirée au 2026-12-16** |

> **Garde-fous réseau (`cache_http.py` & `pipeline.py`) :** En cas d'erreur de lecture de `/robots.txt` (hors `404`), l'accès est refusé par défaut (*fail-closed*). Si une plateforme retourne `401`, `403` ou `429`, un coupe-circuit arrête immédiatement la collecte de cette source **sans aucun retry**, et ses offres précédentes ne sont pas faussement comptabilisées comme « disparues » dans l'historique.

---

## 4. Assainissement, Fusion Sans Perte & Interopérabilité

1. **Filtrage métier TI & fraîcheur temporelle :**
   - Exclusion explicite des intitulés hors cible praticien TI (vente, montage vidéo, design graphique, comptabilité, enseignement…) et rattachement vérifié à l'un des **14 codes CNP 2021 TI** (aucun code attribué par défaut).
   - Rejet automatique de toute offre publiée avant **2026** ou dont la date limite (`date_fin`) est antérieure à la date locale du jour (**0 offre expirée**).
2. **Zéro compétence inventée & compréhension du contexte :**
   - Aucune compétence générique n'est injectée à partir du code CNP : une offre ne citant aucun outil précis conserve `competences_cles = []`.
   - L'extracteur ignore les technologies précédées d'une négation en français ou en anglais (*« aucune connaissance de Docker ni de Kubernetes »*).
   - Les fiches partenaires Guichet-Emplois dépourvues de texte complet sont identifiées par `description_complete = False` (badge `Résumé partenaire`).
3. **Règle de fusion inter-sources (`doublons`) :**
   - **Même site, identifiants distincts → conservation des deux annonces** (préserve les recrutements multi-succursales d'un même employeur).
   - **Sites différents → fusion sans perte** uniquement lorsque l'URL partenaire concorde ou que `Entreprise + Titre + Ville` concordent : la fiche la plus complète est conservée, seuls ses champs vides sont comblés, et l'identifiant absorbé est tracé dans `doublons` (*« Aussi publié sur : … »*).
4. **Compatibilité Format Commun :**
   - L'option `--format-commun` génère `data/offres_format_commun.json`, validé automatiquement sur les **18 champs et types exacts** du modèle `JobOffer` de la classe.

---

## 5. Aide à la Candidature : Cohérence Profil/Offre & Zéro Hallucination

L'onglet **3. Assistant CV & Lettre** procède en **trois étapes transparentes** :

1. **Extraction multi-format du profil candidat :**
   - Lecture des fichiers `.pdf` (via `pypdf`, bornée à 30 pages / 10 Mo, avec réparation des mots coupés en fin de ligne dans les mises en page multi-colonnes), `.docx` (lecture XML en flux `<= 5 Mo` contre les *zip-bombs*), `.md`, `.txt` et `.json`.
   - Détection du **domicile** en en-tête du CV (ville → région administrative QC), du **plus haut diplôme**, des **années d'expérience TI**, de la **recherche de stage**, des **compétences techniques** et des **phrases de preuves concrètes** (projets et réalisations).
2. **Filtrage strict d'éligibilité & Diagnostic du moteur :**
   - Écarte automatiquement les offres incohérentes selon **5 verrous** : adéquation *Stage vs Emploi*, années minimales d'expérience exigées (y compris écrites en lettres dans l'annonce), niveau d'études requis, **zone géographique** (région du candidat + régions voisines de navettage + Télétravail) et technologies partagées.
   - Affiche un **panneau de diagnostic** indiquant la durée d'analyse en mémoire, le nombre d'offres écartées par catégorie et les seules offres compatibles retenues, notées par un **Score d'adéquation ouvert (`/100`)** (`52 pts` technos + `13 pts` preuves de projets + `15 pts` domaine TI + `20 pts` séniorité, avec plafond anti-remplissage à `48/100` en l'absence de réalisations concrètes).
3. **Génération déterministe des livrables (0 invention) :**
   - **Plan d'adaptation du CV (`.md`) :** compétences vérifiées à mettre en avant, *Gap Analysis* honnête (compétences absentes signalées sans jamais les ajouter au CV) et pistes de reformulation **STAR** reliant les missions réelles de l'offre aux preuves du CV.
   - **Lettre personnalisée ou révisée *Vous / Moi / Nous* (`.txt`) :** assemblage structuré accompagné de la **liste de traçabilité** de chaque fait du CV utilisé (les informations absentes du CV restent explicitement marquées `[À préciser]`).

---

## 6. Sécurité, Vérification Automatisée & Regard Critique

### Sécurité & Tests reproductibles
- **Durcissement Web (`vue_web.py`) :** validation de l'en-tête `Host` (loopback local), vérification `Origin` / `Referer`, exigence `Content-Type: application/json`, jeton anti-CSRF (`X-CSRF-Token`), insertion DOM exclusivement via `textContent` (zéro injection XSS), verrou `409 Conflict` empêchant toute purge ou consolidation pendant une collecte active, et exclusion des CV personnels dans [`.gitignore`](.gitignore) (confidentialité Loi 25 / RGPD).
- **Suite de validation en une commande (`.\tester_tout.ps1`) :**
  - **50 / 50 tests unitaires hors ligne** (`python -m unittest discover -s . -p "test_*.py"`).
  - **21 / 21 contrôles d'intégrité** (`python poc_guichet_cnp_v2.py --verifier`).

### Limites connues & Pistes d'évolution
1. **Couverture par mots-clés sur Talent.com et Jobillico :** contrairement à Guichet-Emplois (codes CNP provinciaux) et Jobboom (catégorie TI provinciale), ces deux moteurs exigent un couple `(mot-clé, ville)`. Le ciblage de Québec et Montréal en 1re page évite toute surcharge serveur, mais ne capte pas certaines municipalités périphériques sur ces deux sources.
2. **Conformité `robots.txt` vs CGU commerciales :** le respect technique de `robots.txt` et des délais est appliqué sur les 5 sites, mais l'interrogation automatisée de portails privés demeure encadrée par leurs conditions d'utilisation en dehors d'un contexte académique.
3. **PDF natifs uniquement (sans OCR) :** `pypdf` extrait la couche texte des PDF numériques mais ne lit pas les CV numérisés sous forme d'image.
4. **Sobriété rédactionnelle sans LLM :** l'approche par gabarits garantit une fiabilité factuelle totale (0 hallucination), au prix d'un style rédactionnel plus sobre qu'une reformulation humaine.

---

## 7. Crédits & Réutilisations de l'atelier `jobs-insights`

Ce projet s'inscrit dans la continuité des travaux collectifs du cours **420-SV2-OQ** :
- **Grégory** : contrat du format commun `JobOffer` à 18 champs (`--format-commun`) et convention CSV `utf-8-sig`.
- **Kandet** : ciblage des 14 codes CNP 2021 TI + paramètre `fsrc=16`, suivi `historique-collectes.csv`, lecture `.docx` et référentiel [`regions_quebec.csv`](regions_quebec.csv) (MAMH / Données Québec, licence CC-BY 4.0).
- **Dan** : règle de fusion inter-sources sans perte (`doublons`) et prévention des faux positifs sur la détection de stages.
- **Hugo** : extraction en cascade RDFa / DOM sur les fiches détaillées Guichet-Emplois.
- **Elvira** : extraction JSON-LD sur Jobboom (`_i10lfr`), filtre de fraîcheur 2026 et principes du portail HTML statique sans faille XSS.

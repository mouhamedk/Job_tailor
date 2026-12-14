# Note technique — JobTailor (Collecte TI & Assistant de candidature)

**Auteur :** Mamadou (`mouhamedk`)  
**Date de mise à jour :** 14 décembre 2026  
**Code, données et tests :** [`poc_guichet_cnp_v2.py`](poc_guichet_cnp_v2.py) · [`modele.py`](modele.py) · [`cache_http.py`](cache_http.py) · [`enrichissement.py`](enrichissement.py) · [`collecteurs/`](collecteurs/__init__.py) · [`pipeline.py`](pipeline.py) · [`assistant_et_interface.py`](assistant_et_interface.py) · [`vue_web.py`](vue_web.py) · [`test_poc_guichet_cnp_v2.py`](test_poc_guichet_cnp_v2.py) · [`README.md`](README.md) · [`VALIDATION.md`](VALIDATION.md)

---

## 1. Résultats mesurés sur la collecte du 14 décembre 2026

| Source | Retenues | Descriptions complètes | Respect `robots.txt` & délai |
| --- | :-: | :-: | --- |
| **Talent.com Canada** | **75** | 75 / 75 (100 %) | `robots.txt` autorisé · délai HTTP `2.0 s` |
| **Jobboom Québec** | **69** | 69 / 69 (100 %) | `robots.txt` autorisé · délai HTTP `2.0 s` |
| **Guichet-Emplois Canada** | **65** | 62 / 65 (direct `fsrc=16` + 3 résumés partenaires) | `robots.txt` autorisé · `Crawl-delay: 5.0 s` |
| **Jobillico Québec** | **36** | 36 / 36 (100 %) | `robots.txt` autorisé · délai HTTP `2.0 s` |
| **Remotive API** | **4** | 4 / 4 (100 %) | `robots.txt` autorisé · **2 req HTTP** (plafond 4/j) |
| **Total unifié (`data/offres_unifiees.json`)** | **249** | **246 / 249 (98,8 %)** | 7 doublons inter-sources fusionnés · 0 doublon résiduel |

---

## 2. Assainissement & évolutions critiques réalisées (J-2 avant présentation)

1. **Suppression totale de l'invention de compétences (`CNP_DEFAULT_SKILLS`) et du forçage `21222` :**
   - `216 / 249` offres ont des technologies explicitement extraites du texte ; `33 / 249` restent honnêtement avec `competences_cles = []`.
   - Les annonces hors-TI détournées (ex. montage vidéo, design graphique, e-commerce, CAO) sont rejetées via `SOFT_NON_TI_TITLE_EXCLUSIONS` et `is_ti_coherent_title`.
   - Priorité aux employeurs directs Guichet-Emplois (`fsrc=16`) + regroupement des rediffusions partenaires multi-villes répétées : les campagnes multi-villes Workada sont passées de `218 / 225` (30 nov.) à **1** seule offre TI vérifiée.
2. **Intégrité temporelle & encodage :**
   - `is_recent_and_valid_offer` rejette par défaut toute annonce pré-2026 ou dont `date_fin < aujourd'hui` (`0` offre expirée au `2026-12-14`).
   - `_clean_text` répare les apostrophes/puces cassées (`?`, `\ufffd`) : **0 artefact critique restant**.
3. **Aide concrète à la candidature (Critère 5) & support `.pdf` :**
   - Ajout de `pypdf` dans [`requirements.txt`](requirements.txt) (support `.pdf`, `.docx`, `.txt`, `.md`, `.json`).
   - Génération d'un **plan d'adaptation du CV** (`build_tailored_cv_plan`) et d'une **lettre personnalisée / révisée** *Vous / Moi / Nous* (`generate_tailored_cover_letter`), avec traçabilité stricte des faits du CV et export **Copier / Télécharger**.
4. **Refonte Application Web (`vue_web.py`) & correctifs Portail HTML :**
   - Ouverture sur `1. Explorer les offres`, ajout de `2. Ma sélection (favoris)`, pagination, filtres `modalité`/`salaire min`, tri `dec` effectif, filtre `doublons` exact, recherche insensible aux accents, bouton *Préparer ma candidature*, gestion d'erreurs HTTP/UI, logs thread-safe.
   - Portail statique (`data/portail_ti_jobtailor.html`) : matching CV par vraies expressions régulières `TECH_PATTERNS` et export CSV sur la sélection filtrée.

---

## 3. Vérification & tests

- **`python -m unittest discover -s . -p "test_*.py"` :** **35/35 tests OK** (`~1,5 s`).
- **`python poc_guichet_cnp_v2.py --verifier` :** **21/21 PASS** sur les `249` offres.
- **`.\tester_tout.ps1` :** **5/5 étapes validées**.

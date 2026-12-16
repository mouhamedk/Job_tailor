# Note technique — JobTailor (Collecte TI & Assistant de candidature)

**Auteur :** Mamadou (`mouhamedk`)  
**Date de mise à jour :** 16 décembre 2026  
**Code, données et tests :** [`poc_guichet_cnp_v2.py`](poc_guichet_cnp_v2.py) · [`modele.py`](modele.py) · [`cache_http.py`](cache_http.py) · [`enrichissement.py`](enrichissement.py) · [`collecteurs/`](collecteurs/__init__.py) · [`pipeline.py`](pipeline.py) · [`assistant_et_interface.py`](assistant_et_interface.py) · [`vue_web.py`](vue_web.py) · [`test_poc_guichet_cnp_v2.py`](test_poc_guichet_cnp_v2.py) · [`README.md`](README.md) · [`VALIDATION.md`](VALIDATION.md)

---

## 1. Résultats mesurés sur la collecte du 16 décembre 2026

| Source | Retenues | Descriptions complètes | Respect `robots.txt` & délai |
| --- | :-: | :-: | --- |
| **Jobboom Québec** | **71** | 71 / 71 (100 %) | `robots.txt` strict · délai HTTP `1.5–2.0 s` |
| **Talent.com Canada** | **71** | 71 / 71 (100 %) | `robots.txt` strict · délai HTTP `1.5–2.0 s` |
| **Guichet-Emplois Canada** | **66** | 61 / 66 (direct `fsrc=16` + 5 résumés partenaires) | `robots.txt` strict · `Crawl-delay: 5.0 s` |
| **Jobillico Québec** | **36** | 36 / 36 (100 %) | `robots.txt` strict · délai HTTP `1.5–2.0 s` |
| **Remotive API** | **4** | 4 / 4 (100 %) | `robots.txt` strict · **2 req HTTP** (plafond 4/j) |
| **Total unifié (`data/offres_unifiees.json`)** | **248** | **243 / 248 (98,0 %)** | 8 doublons inter-sources fusionnés · 0 doublon résiduel |

---

## 2. Assainissement & évolutions critiques réalisées

1. **Suppression totale de l'invention de compétences (`CNP_DEFAULT_SKILLS`) et du forçage `21222` :**
   - `210 / 248` offres ont des technologies explicitement extraites du texte (en ignorant les négations) ; `38 / 248` restent honnêtement avec `competences_cles = []`.
   - Les annonces hors-TI détournées (ex. enseignement/formateur, montage vidéo, design graphique, e-commerce, CAO) sont rejetées via `NON_TI_TITLE_EXCLUSIONS`, `SOFT_NON_TI_TITLE_EXCLUSIONS` et `is_ti_coherent_title`.
   - Priorité aux employeurs directs Guichet-Emplois (`fsrc=16`) + regroupement des rediffusions partenaires multi-villes répétées : les campagnes multi-villes Workada sont passées de `218 / 225` (30 nov.) à **1** seule offre TI vérifiée.
2. **Intégrité temporelle & encodage :**
   - `is_recent_and_valid_offer` rejette par défaut toute annonce pré-2026 ou dont `date_fin < aujourd'hui` (`0` offre expirée au `2026-12-15`).
   - `_clean_text` répare les apostrophes/puces cassées (`?`, `\ufffd`) : **0 artefact critique restant**.
3. **Aide concrète à la candidature (Critère 5) & support `.pdf` :**
   - Ajout de `pypdf` dans [`requirements.txt`](requirements.txt) (support `.pdf`, `.docx`, `.txt`, `.md`, `.json`).
   - Génération d'un **plan d'adaptation du CV** (`build_tailored_cv_plan`) et d'une **lettre personnalisée / révisée** *Vous / Moi / Nous* (`generate_tailored_cover_letter`), avec traçabilité stricte des faits du CV et export **Copier / Télécharger**.
4. **Durcissement sécurité, éthique HTTP & honnêteté (15 déc. 2026) :**
   - Serveur Web `vue_web.py` : vérification `Host` loopback, `Origin`/`Referer`, `Content-Type: application/json`, jeton `X-CSRF-Token`, et verrou `409 Conflict` bloquant `--purger` / `--consolider-data` / `--nettoyer-cache` pendant une collecte active ; bornes `.docx` (lecture en flux `<= 5 Mo` décompressés) et `.pdf` (`<= 30 pages`).
   - Collecte HTTP & historique : arrêt immédiat sans retry sur `401/403/429`, `robots.txt` fail-closed (sauf `404`), exclusion des sources en erreur des offres `disparues`, séparation `--consolider-data` / historique CSV, blocage du chaînage de fusion et conservation des pages hors-TI valides dans `--nettoyer-cache`.
   - Honnêteté CV / Scoring / Lettre : suppression des valeurs inventées par défaut (`Collégial DEC` / `Intermédiaire` / compétences génériques), filtrage strict de cohérence profil/offre (années d'expérience exigées y compris écrites en lettres, diplôme, stage vs emploi, détection de la ville/région du CV), pénalisation du remplissage de mots-clés sans projets et renommage UI vers **Score d'adéquation (mots-clés & profil)**.

---

## 3. Vérification & tests

- **`python -m unittest discover -s . -p "test_*.py"` :** **50/50 tests OK**.
- **`python poc_guichet_cnp_v2.py --verifier` :** **21/21 PASS** sur les `248` offres.
- **`.\tester_tout.ps1` :** **5/5 étapes validées**.

# Plan Directeur — JobTailor (`420-SV2-OQ` — Mamadou)

> **Rôle de ce fichier (`plan.md`) :** Suivi d'architecture et feuille de route par lots du projet **JobTailor** (`https://github.com/mouhamedk/Job_tailor`).

---

## 1. Architecture actuelle des 5 sources & pipeline

Le collecteur (`poc_guichet_cnp_v2.py --collecte-complete`) interroge 5 plateformes en vérifiant systématiquement `robots.txt` et les délais d'attente (`5.0 s` sur Guichet-Emplois, `2.0 s` sur les autres sources, cache disque 24 h) :

| # | Source | Mode d'accès | Offres TI 2026 retenues (16 déc. 2026) |
| :-: | --- | --- | :-: |
| **1** | **Guichet-Emplois Canada** | Pages directes `fsrc=16` + 1 page partenaire + fiches RDFa/`aa_jobbank_job_noccode` | **66** |
| **2** | **Jobboom Québec** | Pages catégorie TI `_i10lfr` + JSON-LD `JobPosting` | **71** |
| **3** | **Talent.com Canada** | Multi-requêtes TI QC + JSON-LD `@graph` + GPS | **71** |
| **4** | **Jobillico Québec** | Multi-requêtes TI QC + JSON-LD `JobPosting` | **36** |
| **5** | **Remotive** | API REST JSON (≤ 2 requêtes / passe + cache 24 h) | **4** |

- **Total consolidé et dédupliqué (`data/offres_unifiees.json` & `.csv`) :** **248 offres TI 2026 uniques** (**243/248 descriptions complètes**, **210/248 avec technos détectées**, **0 compétence inventée**, **0 offre expirée au 2026-12-16**, **8 fusions inter-sources**).

---

## 2. Feuille de route par Lots

- **Lot 1 — Cadrage & analyse de l'existant (`jobs-insights`)** *(✅ Terminé)* : Analyse des travaux de la classe (Grégory, Kandet, Dan, Elvira, Hugo) et structuration modulaire.
- **Lot 2 & 3 — Collecte 5 sources, cache 24 h & pagination** *(✅ Terminé)* : 14 codes CNP TI, cascade RDFa/DOM/JSON-LD, cache disque local 24 h.
- **Lot 4 & 5 — Filtrage hors ligne, Portail HTML & Format Commun (`JobOffer` 18 champs)** *(✅ Terminé)* : Exports Excel `utf-8-sig`, portail autonome, format pivot 18 champs.
- **Lot 6 — Nouveautés/disparues, fusion sans perte & nettoyage cache** *(✅ Terminé)* : `historique-collectes.csv`, `--nouveautes`, `--nettoyer-cache`, `--verifier`, découpage modulaire.
- **Lot 7 — Travail de session final (14 décembre 2026) :** *(✅ Terminé)*
  - [x] **Assainissement des données :** suppression de `CNP_DEFAULT_SKILLS` et du forçage `21222`, filtrage du bruit hors-TI/Workada multi-villes, distinction `description_complete`, rejet par défaut des offres expirées (`date_fin`), réparation des artefacts d'encodage, `regions_quebec.csv` autonome.
  - [x] **Respect des sources :** `check_robots_permission()` avec cache de session, `Crawl-delay: 5.0 s` Guichet-Emplois, plafond Remotive `<= 2 req/passe`.
  - [x] **Aide à la candidature (Critère 5) & `.pdf` :** `pypdf`, `build_tailored_cv_plan` et `generate_tailored_cover_letter` avec traçabilité 0 invention + export Copier/Télécharger.
  - [x] **Refonte Application Web (`vue_web.py`) & Portail HTML :** onglets orientés candidat (`Explorer`, `Ma sélection`, `Assistant CV & Lettre`, `Nouveautés & Marché`, `Diagnostic`), pagination, favoris, fix tri `dec` / `doublons` / accents / extraction JS / export CSV filtré.
  - [x] **Validation, Crédits, Confidentialité & Diapositives :** **35 tests unitaires OK**, **21/21 `--verifier` PASS**, collecte fraîche du 14 déc. 2026, `.gitignore` PII, `README.md`, `VALIDATION.md` et `PRESENTATION_DIAPOS.md`.
- **Lot 8 — Durcissement Audit critique (15 décembre 2026) :** *(✅ Terminé)*
  - [x] Sécurité `vue_web.py` (`Host`, `Origin`/`Referer`, `Content-Type: application/json`, `X-CSRF-Token`, verrou `409 Conflict`, lecture `.docx`/`.pdf` bornée).
  - [x] Éthique HTTP & résilience (`401/403/429` sans retry + coupe-circuit par source, `robots.txt` fail-closed sauf `404`, écritures atomiques, sources en échec exclues des `disparues`).
  - [x] Intégrité déduplication, cache & historique (`--consolider-data` séparé de l'historique CSV, zéro chaînage inter-sources, `--nettoyer-cache` conservant les pages rejetées valides + compteur `corrompues`).
  - [x] Honnêteté CV / Scoring / Lettre & cohérence profil/zone (aucun diplôme `DEC` ou niveau `Intermédiaire` par défaut, zéro cliché, négations ignorées, filtrage strict par années d'expérience / diplôme / stage / ville détectée dans le CV, diagnostic transparent en mémoire, **50 tests unitaires OK**).

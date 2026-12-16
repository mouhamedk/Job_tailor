# JobTailor — Explorateur d'offres TI (Québec / Canada) & Assistant de candidature

**Auteur :** Mamadou (`mouhamedk`)  
**Dépôt :** `https://github.com/mouhamedk/Job_tailor`  
**Date de mise à jour :** 16 décembre 2026

**JobTailor** est une application Python complète (CLI + interface Web locale + portail HTML autonome) qui collecte de manière respectueuse des offres d'emploi et de stage en TI sur **5 plateformes québécoises et canadiennes**, vérifie et assainit les données **sans jamais inventer de compétences**, classe les offres selon le CV du candidat (`.pdf`, `.docx`, `.txt`, `.md`, `.json`), et génère un **plan d'adaptation du CV** ainsi qu'une **lettre de motivation personnalisée** (*Vous / Moi / Nous*) prête à copier ou télécharger.

---

## 1. Architecture & modules principaux

| Fichier / dossier | Rôle |
| --- | --- |
| [`vue_web.py`](vue_web.py) | **Application Web candidate** (`http://127.0.0.1:8000`) durcie (`Host` local, `Origin`, `Content-Type: application/json`, jeton `X-CSRF-Token`, verrou anti-race `409`) : explorateur paginé, filtres, favoris, assistant CV/Lettre et onglet Diagnostic. |
| [`poc_guichet_cnp_v2.py`](poc_guichet_cnp_v2.py) | Point d'entrée CLI unifié (`--web`, `--collecte-complete`, `--consolider-data`, `--filtrer`, `--cv`, `--lettre`, `--exporter-candidature`, `--nouveautes`, `--verifier`, `--nettoyer-cache`, `--purger`). |
| [`modele.py`](modele.py) | Schéma canonique `JobBankOffer` (44 champs avec traçabilité `origine_cnp`, `description_complete`, `doublons`, `nouvelle`). |
| [`cache_http.py`](cache_http.py) | Cache disque 24 h atomique (`cache/`), arrêt immédiat sans retry sur `401/403/429` (`AccessBlockedError`), retries limités (`Timeout`/`5xx`), `robots.txt` strict (fail-closed sauf `404`) et `--nettoyer-cache`. |
| [`collecteurs/`](collecteurs/__init__.py) | 5 collecteurs spécialisés (`guichet_emplois.py`, `jobboom.py`, `talent.py`, `jobillico.py`, `remotive.py`) + utilitaires partagés (`commun.py`). |
| [`enrichissement.py`](enrichissement.py) | Nettoyage d'encodage, classification des **14 codes CNP 2021 TI** (sans code forcé par défaut), détection vérifiée des technos TI en ignorant les négations (« aucune connaissance de… », 0 compétence inventée), salaires, séniorité et **17 régions du Québec** via [`regions_quebec.csv`](regions_quebec.csv). |
| [`pipeline.py`](pipeline.py) | Orchestration avec coupe-circuit par source sur `401/403/429`, fusion inter-sources sans chaînage ni fusion intra-site, historique séparé de `--consolider-data`, écritures atomiques et contrôles `--verifier`. |
| [`assistant_et_interface.py`](assistant_et_interface.py) | Lecture bornée `.pdf` (max 30 pages) / `.docx` (anti zip-bomb en flux) / `.txt` / `.md` / `.json`, détection de la ville/région et des années d'expérience du CV, filtrage strict d'éligibilité (expérience, diplôme, stage/emploi, zone géographique), **Score d'adéquation** (`/100`), plan CV sans invention, lettre *Vous / Moi / Nous*, format commun (`JobOffer`) et portail HTML statique. |
| [`test_poc_guichet_cnp_v2.py`](test_poc_guichet_cnp_v2.py) | **50 tests unitaires 100 % hors ligne** (`unittest` + fixtures HTML + tests sécurité Web/HTTP/cohérence profil/anti-hallucination). |

---

## 2. Jeu de données vérifié (collecté le 16 décembre 2026)

| Source | Offres retenues | Mode de collecte & conformité |
| --- | :-: | --- |
| **Jobboom Québec** | **71** | Catégorie TI `_i10lfr` + JSON-LD `JobPosting` (`robots.txt` strict, délai `1.5–2.0 s`) |
| **Talent.com Canada** | **71** | JSON-LD `ItemList` + fiches détaillées + coordonnées GPS (`robots.txt` strict, délai `1.5–2.0 s`) |
| **Guichet-Emplois Canada** | **66** | Recherche CNP TI (`fsrc=16` direct priorisé + page générale), `span.aa_jobbank_job_noccode` (`robots.txt` strict, `Crawl-delay: 5.0 s` appliqué) |
| **Jobillico Québec** | **36** | Requêtes TI Québec + JSON-LD `JobPosting` (`robots.txt` strict, délai `1.5–2.0 s`) |
| **Remotive API** | **4** | API publique télétravail Canada, plafond strict **≤ 2 requêtes par passe** + cache 24 h |
| **Total unifié (`data/offres_unifiees.json`)** | **248** | Après **8 fusions inter-sources** (`doublons`), **0 offre pré-2026**, **0 offre expirée au 2026-12-16** |

Indicateurs de qualité mesurés par `--verifier` (**21/21 PASS**) :
- **243 / 248 (98,0 %)** disposent d'une description complète (les `5` restantes sont clairement signalées comme `Résumé partenaire`).
- **210 / 248** mentionnent explicitement des compétences techniques ; les **38** restantes gardent `competences_cles = []` (**aucune compétence devinée par défaut**).
- **0** artefact critique d'encodage (`?` ou `\ufffd`), **0** identifiant ou URL en double, **248 / 248** conformes au format commun `JobOffer` (18 champs).

---

## 3. Installation et utilisation

```powershell
# 1. Installer les dépendances (requests, beautifulsoup4, pypdf)
pip install -r requirements.txt

# 2. Lancer l'application Web JobTailor (recommandé — onglet Explorer par défaut)
python poc_guichet_cnp_v2.py --web
# ou : python vue_web.py --port 8000

# 3. Ouvrir simplement le portail statique autonome dans un navigateur
# -> data/portail_ti_jobtailor.html
```

### Commandes CLI principales

```powershell
# Analyser un CV (.pdf, .docx, .txt, .md, .json), obtenir le Top 5 (Score d'adéquation) + plan CV + lettre personnalisée
python poc_guichet_cnp_v2.py --cv cv_etudiant_dec_exemple.txt --top 5

# Auditer et réviser une lettre existante pour une offre précise et exporter les livrables
python poc_guichet_cnp_v2.py --cv cv_etudiant_dec_exemple.txt --lettre lettre_motivation_exemple.txt --id-offre jb-3701552 --exporter-candidature sortie_candidature

# Filtrer hors ligne (stages, région, techno, modalité, salaire)
python poc_guichet_cnp_v2.py --filtrer --stages --top 5
python poc_guichet_cnp_v2.py --filtrer --region Capitale-Nationale --techno Python --top 5

# Collecte live respectueuse des 5 sources + format commun + portail HTML + vérification
python poc_guichet_cnp_v2.py --collecte-complete --html --format-commun --nouveautes --verifier

# Remise à zéro (purge) avec ou sans conservation de l'historique
python poc_guichet_cnp_v2.py --purger --garder-historique
python poc_guichet_cnp_v2.py --purger
```

### Suite de tests en une commande

```powershell
# Mode rapide (~3 s, 100 % hors ligne) : 50 tests unitaires + consolidation + --verifier + filtres + CV/lettre
.\tester_tout.ps1

# Mode complet (purge totale + collecte live respectueuse sans cache + vérification)
.\tester_tout.ps1 -Complet
```

*(Si PowerShell bloque l'exécution : `powershell -ExecutionPolicy Bypass -File .\tester_tout.ps1`.)*

---

## 4. Crédits & contributions réutilisées (`jobs-insights`)

Ce projet prolonge l'atelier collectif **`jobs-insights`** du cours **420-SV2-OQ** (Collège O'Sullivan de Québec). Les briques suivantes ont été adaptées et intégrées en autonomie dans `JobTailor` :
- **Grégory** (`gregory/livrable3/models.py`, bilan) : schéma pivot `JobOffer` à 18 champs (`--format-commun`), organisation `data/offres_*.json` et export CSV compatible Excel (`utf-8-sig`).
- **Kandet** (`kandet/03-amelioration-preuve-de-concept/`) : approche des 14 codes CNP 2021 TI, paramètre `fsrc=16` sur Guichet-Emplois, suivi d'historique/nouveautés, lecture multi-format (`.docx`) et table de référence des 17 régions administratives (`regions_quebec.csv`, issue des données ouvertes du **MAMH / Données Québec**, licence CC-BY 4.0).
- **Dan** (`dan/livrable3/`) : règle de fusion inter-sources sans perte (`doublons`, comblement des champs vides uniquement) et prévention des faux positifs sur les stages.
- **Hugo** (`hugo/02..07-*`) : stratégie d'extraction en cascade RDFa / DOM sur les fiches Guichet-Emplois.
- **Elvira** (`elvira/03-*`) : extraction JSON-LD sur Jobboom (`_i10lfr`), filtre de fraîcheur 2026 et principes du portail HTML interactif sans serveur (`textContent` XSS-safe).

---

## 5. Documentation complémentaire

- [`FICHE_PRESENTATION.md`](FICHE_PRESENTATION.md) : synthèse technique et fonctionnelle du projet (architecture, collecte éthique, fusion, moteur CV/Lettre et limites).
- [`VALIDATION.md`](VALIDATION.md) : validation critique avant/après, protocole cas réel et limites connues.
- [`PRESENTATION_DIAPOS.md`](PRESENTATION_DIAPOS.md) : plan structuré des 6 parties pour la présentation du 16 décembre 2026.
- [`note.md`](note.md) & [`plan.md`](plan.md) : synthèse technique et journal d'évolution par lots.

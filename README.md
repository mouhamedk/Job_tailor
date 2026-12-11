# Guide d'exécution et documentation des scripts — Livrable 3 Final (Mamadou)

Ce dossier contient la réalisation complète du **Livrable 3** (*Reprendre et améliorer une preuve de concept*) pour le projet **`jobs-insights`**. Notre système est découpé en petits modules spécialisés ([`modele.py`](modele.py), [`cache_http.py`](cache_http.py), [`enrichissement.py`](enrichissement.py), [`collecteurs/`](collecteurs/__init__.py), [`pipeline.py`](pipeline.py), [`assistant_et_interface.py`](assistant_et_interface.py), [`vue_web.py`](vue_web.py), orchestrés par [`poc_guichet_cnp_v2.py`](poc_guichet_cnp_v2.py)). Il collecte, filtre (14 codes CNP 2021 TI + fraîcheur 2026) et enrichit **de manière 100 % autonome** les offres et leurs fiches individuelles sur **5 sources complémentaires** au Québec et au Canada (**385 offres TI 2026 réelles uniques, 100 % avec description complète et compétences clés** sous [`data/`](data/)).

> 🧭 **Pour comprendre facilement comment tout fonctionne de bout en bout :** lis [`FONCTIONNEMENT.md`](FONCTIONNEMENT.md).

Il intègre également :
- **Piste 3 (Exploration, Vue Web & Format commun)** : Filtrage multicritère instantané hors ligne en CLI (`--filtrer`), suivi des nouveautés/disparues (`--nouveautes`, `data/historique-collectes.csv`), **Vue Web interactive complète** (`--web` / `python vue_web.py` pour tout tester sur navigateur), **Portail Web autonome** ([`data/portail_ti_jobtailor.html`](data/portail_ti_jobtailor.html) via `--html`) et export au **Format Commun de la classe** ([`data/offres_format_commun.json`](data/offres_format_commun.json) via `--format-commun`, validé contre les 18 champs du modèle `JobOffer` de Grégory).
- **Piste 4 (Assistant de candidature `JobTailor_V3`)** : Comparaison d'un CV étudiant (`.txt`, `.md`, `.docx`, `.json`) avec les 385 offres TI par **Score ATS (`/100`)** (`--cv`) et audit de **lettre de motivation** selon la méthode *Vous / Moi / Nous* (`--lettre`).

---

## 1. Vue d'ensemble des 5 sources collectées par notre système (`data/`)

| # | Source | Fichier JSON par source | Offres TI 2026 retenues | Fiches avec description | Offres avec `competences_cles` | Hors-TI ou pré-2026 rejetées |
| :-: | --- | --- | :-: | :-: | :-: | :-: |
| **1** | **Guichet-Emplois Canada** | [`data/offres_guichet_emplois.json`](data/offres_guichet_emplois.json) | **225** | **225 / 225 (100 %)** | **225 / 225 (100 %)** | 0 (filtre `fn21`) |
| **2** | **Jobboom Québec** | [`data/offres_jobboom.json`](data/offres_jobboom.json) | **85** | **85 / 85 (100 %)** | **85 / 85 (100 %)** | 41 (25 hors-TI + 16 pré-2026) |
| **3** | **Talent.com Canada** | [`data/offres_talent.json`](data/offres_talent.json) | **37** | **37 / 37 (100 %)** | **37 / 37 (100 %)** | 77 |
| **4** | **Jobillico Québec** | [`data/offres_jobillico.json`](data/offres_jobillico.json) | **36** | **36 / 36 (100 %)** | **36 / 36 (100 %)** | 21 |
| **5** | **Remotive** | [`data/offres_remotive.json`](data/offres_remotive.json) | **5** | **5 / 5 (100 %)** | **5 / 5 (100 %)** | 40 |
| **Total** | **Jeu global unifié** | **[`data/offres_unifiees.json`](data/offres_unifiees.json)** | **385** | **385 / 385 (100 %)** | **385 / 385 (100 %)** | **179** |

### Fichiers consolidés, interfaces et statistiques sous `data/`
- **[`data/offres_unifiees.json`](data/offres_unifiees.json)** : **385 offres TI 2026 uniques** (100 % collectées par notre propre script) après déduplication intra-source (15 fusions) et inter-sources (3 fusions sans perte entre plateformes, avec champs `doublons` et `nouvelle`).
- **[`data/offres_unifiees.csv`](data/offres_unifiees.csv)** : Export tabulaire encodé en `utf-8-sig` (avec BOM UTF-8 et séparateur `;`) s'ouvrant directement dans Microsoft Excel sous Windows.
- **[`data/historique-collectes.csv`](data/historique-collectes.csv)** : Journal CSV (`utf-8-sig`, `;`) ajoutant une ligne par collecte (date, total, nouvelles, disparues, répartition par source).
- **[`data/offres_format_commun.json`](data/offres_format_commun.json)** : Les **385 offres TI** converties et validées contre le **schéma pivot de 18 champs (`JobOffer`)** défini par Grégory (`equipe/gregory/livrable3/models.py`).
- **[`data/portail_ti_jobtailor.html`](data/portail_ti_jobtailor.html)** : Portail Web interactif autonome (zéro serveur, protection XSS `textContent`) embarquant les 385 offres avec filtres par source, code CNP 2021, sous-domaine TI, région administrative du Québec, technologie, séniorité, comparateur de CV en direct (chargement .txt/.md/.json/.docx ou texte collé) et vérificateur de lettre de motivation.
- **[`data/rapport_collecte.json`](data/rapport_collecte.json)** : Rapport statistique complet (compteurs par source, doublons fusionnés, répartition sur les **14 codes CNP 2021 TI**, les **6 sous-domaines TI**, les **17 régions administratives du Québec**, les **4 niveaux de séniorité** et le **top 30 des technologies**).
- **[`echantillon_v2.json`](echantillon_v2.json)** : Échantillon léger vérifié de **22 offres multi-sources** au schéma complet de 36 champs.

---

## 2. Schéma de données enrichi (`JobBankOffer` — 36 champs)

Chaque offre intègre l'ADN de `JobTailor_V3` et les meilleures briques de la classe (Grégory, Kandet, Hugo, Elvira) :
- **Classification CNP 2021 TI & Domaine :** `code_cnp` (14 codes TI), `cnp_title`, `domaine_ti` (`tech_backend`, `tech_frontend`, `tech_support`, `devops_cloud`, `data_ia`, `cybersecurite`).
- **Intitulés & Missions :** `titre`, `titre_employeur` (`.source-title-inner`), `missions_cles` (`list[str]`), `competences_cles` (`list[str]` — 48 technologies/outils TI + repli par code CNP `JobTailor_V3`), `description`.
- **Études, Expérience & Séniorité :** `niveau_etudes`, `experience_requise`, `niveau_seniorite` (`Étudiant / Stage`, `Junior / DEC`, `Intermédiaire`, `Senior`), `est_stage`, `statut_stage`, `score_pertinence_dec` (`0-100`).
- **Salaire structuré :** `salaire` (texte brut), `salaire_min` (`float`), `salaire_max` (`float`), `unite_salaire` (`heure`, `année`, `mois`, `semaine`, `jour`).
- **Géographie (17 régions QC & GPS) :** `lieu`, `ville`, `region_administrative` (17 régions du Québec), `code_postal`, `province`, `pays`, `latitude`, `longitude` (49 offres géolocalisées).
- **Traçabilité, Fraîcheur 2026 & Intégrité HTTP :** `id`, `source_id`, `source`, `source_partenaire`, `url` (nettoyée sans `;jsessionid` ni `utm_*`), `url_partenaire` (`a#externalJobLink`), `http_status` (`200`), `content_hash` (`SHA-256` 16 hex), `date_publication` (filtrée >= 2026 via `is_recent_and_valid_offer`), `date_fin`, `date_extraction`.

---

## 3. Commandes d'utilisation et de test (Collecte, Filtrage, Portail Web, CV & Lettre)

```powershell
# Installation des dépendances
pip install -r requirements.txt

# 1. Collecte autonome complète sur les 5 sources (lit toutes les pages et toutes les fiches individuelles)
python poc_guichet_cnp_v2.py --collecte-complete

# 2. Consolider hors ligne + générer le Portail Web HTML + exporter au Format Commun de la classe
python poc_guichet_cnp_v2.py --consolider-data --html --format-commun

# 3. Filtrage multicritère instantané hors ligne (ville, région, domaine, CNP, techno, séniorité, stages, salaire)
python poc_guichet_cnp_v2.py --filtrer --region Capitale-Nationale --techno Python
python poc_guichet_cnp_v2.py --filtrer --stages
python poc_guichet_cnp_v2.py --filtrer --domaine cybersecurite --salaire-min 30 --unite-salaire heure

# 4. Piste 4 (JobTailor) — Comparer un CV (.txt, .md, .docx, .json) aux 372 offres TI par Score ATS (/100)
python poc_guichet_cnp_v2.py --cv cv_etudiant_dec_exemple.txt --top 5

# 5. Piste 4 (JobTailor) — Auditer une lettre de motivation selon la méthode Vous / Moi / Nous
python poc_guichet_cnp_v2.py --cv cv_etudiant_dec_exemple.txt --lettre lettre_motivation_exemple.txt --top 3
python poc_guichet_cnp_v2.py --lettre lettre_motivation_exemple.txt --id-offre ge-50711091

# 6. Lancer la Vue Web interactive complète (banc de test navigateur sur http://127.0.0.1:8000)
python poc_guichet_cnp_v2.py --web
# ou directement : python vue_web.py --port 8000

# 7. Exécuter les 28 tests unitaires 100 % hors ligne
python -m unittest discover -s . -p "test_*.py" -v
```

---

## 4. Tester en UNE commande (sans `Invoke-Item`, sans serveur)

Les chiffres changent légèrement à chaque collecte live (les sites publient et retirent des offres chaque jour : ex. 365 le 25 nov., 385 le 30 nov.). Le contrôle `--verifier` valide **19 règles** (> 350 offres, 5 sources, 100 % TI, 100 % 2026, 0 doublon, format commun `JobOffer` à 18 champs, historique CSV) et non un nombre figé.

```powershell
# Mode RAPIDE (~10 s, sans Internet) : 28 tests + consolidation + nouveautés + nettoyage cache + vérification + filtres + CV + lettre
.\tester_tout.ps1

# Mode COMPLET (~5-10 min) : PURGE totale (data/ + cache/) puis recollecte live sur les 5 sites + tout verifier
.\tester_tout.ps1 -Complet
```

Si PowerShell refuse d'exécuter le script : `powershell -ExecutionPolicy Bypass -File .\tester_tout.ps1`.

Options CLI associées :
- `--nouveautes` : affiche dans le terminal les offres nouvelles et disparues depuis la collecte précédente.
- `--nettoyer-cache` : supprime de `cache/` les pages d'offres disparues et les pages expirées (> 24 h), puis affiche les pages et Mo libérés.
- `--purger` : supprime **tous** les anciens résultats (`data/*.json`, `.csv`, `.html`, `historique-collectes.csv`) **et** le cache `cache/` avant de continuer.
- `--garder-historique` : utilisé avec `--purger`, conserve `data/historique-collectes.csv`.
- `--verifier` : contrôle automatique `[PASS]/[FAIL]` des résultats générés (19 contrôles, code de sortie 1 si échec).
- `--sans-cache` : ignore le cache 24 h et re-télécharge toutes les pages.

```powershell
# Equivalent manuel du mode complet
python poc_guichet_cnp_v2.py --purger --collecte-complete --sans-cache --html --format-commun --verifier
```

# Support de présentation — JobTailor (16 décembre 2026)

Plan structuré selon les **6 parties obligatoires** (§10.1) et basé exclusivement sur les mesures vérifiées du dépôt au **15 décembre 2026**.

---

## Diapo 1 — Problématique & Objectif candidat (Partie 1)
- **Constat :** Pour un étudiant en fin de DEC informatique au Québec, les offres TI sont dispersées sur plusieurs portails, encombrées par des annonces expirées, des rediffusions multi-sites ou des postes hors-TI mal classés, et adapter un CV + une lettre par offre demande beaucoup de temps.
- **Objectif de JobTailor :** Centraliser des offres TI québécoises/canadiennes **fraîches et vérifiées**, les filtrer selon le profil recherché, calculer une adéquation CV transparente **sans jamais inventer de compétences**, et produire un dossier de candidature exploitable (plan CV + lettre *Vous / Moi / Nous*).

## Diapo 2 — Architecture & Collecte multi-sources respectueuse (Partie 2)
- **5 sources complémentaires (`242` offres TI 2026 uniques le 15 déc. 2026) :**
  - Guichet-Emplois Canada (`61`, recherche CNP TI + priorité directe `fsrc=16` + code officiel `aa_jobbank_job_noccode`)
  - Talent.com Canada (`72`, JSON-LD + géolocalisation GPS)
  - Jobboom Québec (`69`, catégorie TI `_i10lfr` + JSON-LD)
  - Jobillico Québec (`36`, JSON-LD `JobPosting`)
  - Remotive API (`4`, télétravail Canada)
- **Respect des plateformes :**
  - Vérification `robots.txt` avec cache de session (`check_robots_permission`).
  - `Crawl-delay: 5.0 s` respecté sur Guichet-Emplois (`2.0 s` sur les autres sites), cache disque local **24 h** (`--nettoyer-cache`).
  - Remotive plafonné à **≤ 2 requêtes/passe** (sous la limite de 4/jour).
- **Architecture modulaire Python (~7 000 lignes) + crédits `jobs-insights` :** apports de Grégory (format commun 18 champs), Kandet (14 CNP TI, `fsrc=16`, historique, régions MAMH), Dan (règle de fusion `doublons`), Hugo (cascade RDFa/DOM) et Elvira (JSON-LD Jobboom, fraîcheur 2026, portail XSS-safe).

## Diapo 3 — Assainissement des données & Zéro invention (Partie 3)
- **Audit critique & durcissement (jusqu'au 15 déc. 2026) :**
  - **Zéro compétence inventée :** suppression de `CNP_DEFAULT_SKILLS`, du forçage `21222` et filtrage des mentions niées (`32 / 242` offres sans outil nommé gardent honnêtement `[]`).
  - **Élimination du bruit Workada / hors-TI :** passage de `218 / 225` annonces Workada à **`1 / 242`** (poste TI vérifié) et rejet des postes d'enseignement hors cible praticien TI.
  - **Qualité mesurée :** `239 / 242` vraies descriptions (**98,8 %**), `0` offre expirée au 15 déc., `0` artefact critique d'encodage, `7` doublons inter-sources fusionnés sans perte (`doublons`), export **Format Commun `JobOffer` (18 champs)**.

## Diapo 4 — Expérience Web JobTailor & Aide à la candidature (Partie 4)
- **Interface Web orientée candidat (`vue_web.py` / `127.0.0.1:8000`) :**
  1. **Explorer les offres** (page d'ouverture, pagination, recherche insensible aux accents, modalité, salaire min, tri `dec`/`date`/`salaire`, badge *Description complète vs Résumé partenaire*, bouton ★ Favori).
  2. **Ma sélection** (offres favorites sauvegardées + export CSV Excel `utf-8-sig`).
  3. **Assistant CV & Lettre** : import **`.pdf`, `.docx`, `.txt`, `.md`, `.json`**, détection de la ville/région et des années d'expérience, filtrage strict d'éligibilité (expérience, diplôme, stage/emploi, zone géographique), **Score d'adéquation** (`/100`) avec diagnostic complet, **Plan CV adapté (`.md`)** et **Lettre personnalisée / révisée *Vous / Moi / Nous* (`.txt`)** avec traçabilité 0 invention et boutons **Copier / Télécharger**.
  4. **Nouveautés & Marché** + **5. Diagnostic & Collecte** (`--verifier`, `unittest`, maintenance).

## Diapo 5 — Démonstration en direct (Partie 5 — 3 à 4 minutes)
1. Lancer `python vue_web.py` → montrer **1. Explorer les offres** (filtrer *Capitale-Nationale*, *Stages* ou *Python*).
2. Mettre une offre en favori (`★`) et cliquer sur **Préparer ma candidature**.
3. Dans **3. Assistant CV & Lettre**, charger un CV (ex. `.pdf` ou exemple), afficher le classement + Score d'adéquation + raisons, générer le **Plan CV adapté** + la **Lettre personnalisée** et montrer la section de traçabilité (*0 compétence ni diplôme inventé*).
4. Terminer sur **5. Diagnostic & Collecte** : montrer `--verifier` (**21/21 PASS**) et les **50/50 tests unitaires** (`OK`).

## Diapo 6 — Bilan, Tests & Perspectives (Partie 6)
- **Qualité logicielle :** **50/50** tests unitaires hors ligne, validation automatique **21/21 PASS**, durcissement Web (`Host`/`Origin`/`X-CSRF-Token`/verrou `409`), protection XSS (`textContent`), bornage HTTP/ZIP/PDF (30 pages max), arrêt strict `401/403/429` sans retry et `robots.txt` *fail-closed*.
- **Limites identifiées avec lucidité :** portée `robots.txt` vs CGU des portails commerciaux, faible volume saisonnier de stages purs en décembre (`3 / 242` → cibler aussi les `27` postes *Junior / DEC*), dépendance des PDF natifs (sans OCR) et matching déterministe sans LLM.
- **Évolutions possibles :** module LLM optionnel contrôlé (strictement contraint aux faits du CV), OCR pour PDF scannés, alertes planifiées hebdomadaires sur `--nouveautes`.

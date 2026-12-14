# Validation critique & Essai sur cas réels — JobTailor

**Date :** 14 décembre 2026  
**Version vérifiée :** Collecte live du 14 décembre 2026 (`249` offres TI 2026 uniques, `35/35` tests unitaires OK, `21/21` contrôles `--verifier` PASS)

---

## 1. Bilan comparatif Avant / Après assainissement

À la suite de l'audit critique mené sur l'export initial issu du Livrable 3 (30 novembre 2026), plusieurs failles majeures ont été corrigées dans le pipeline :

| Indicateur mesuré | État 30 nov. 2026 (L3 brut) | État 14 déc. 2026 (JobTailor assaini) | Cause de l'amélioration |
| --- | :-: | :-: | --- |
| **Annonces Workada multi-villes** | `218 / 225` sur Guichet-Emplois | **`1 / 249`** (poste TI vérifié) | Priorité `fsrc=16` + rejet intitulés vidéo/design/e-commerce/CAO + regroupement multi-villes |
| **Compétences inventées par défaut** | `177 / 385` (`CNP_DEFAULT_SKILLS`) | **`0 / 249`** (`33` annonces restent à `[]`) | Suppression de `CNP_DEFAULT_SKILLS` et du forçage CNP `21222` |
| **Vraies descriptions vs résumés** | `164 / 385` vraies descriptions | **`246 / 249` (98,8 %)** | Traçage `description_complete` + collecte directe `fsrc=16` |
| **Offres expirées (`date_fin < aujourd'hui`)** | `249 / 385` (au 14 déc.) | **`0 / 249`** | `reference_date` par défaut = date du jour dans `is_recent_and_valid_offer` |
| **Artefacts d'encodage (`?`, `\ufffd`)** | Présents dans descriptions/puces | **`0 / 249`** | `repair_broken_punctuation` dans `_clean_text` + contrôle dans `--verifier` |
| **Respect `robots.txt` & délais** | Non activé en collecte complète (`0.35 s`) | **5 / 5 sources** (`5.0 s` GE, `≤ 2 req` Remotive) | `check_robots_permission` avec cache de session + journal `respect_sources` |

---

## 2. Vérification fonctionnelle observée sur le jeu réel (14 déc. 2026)

### 2.1. Recherche de stages et d'emplois TI ciblés
Lors de l'exécution de `.\tester_tout.ps1` sur la collecte du 14 décembre 2026 :
- **Filtre `--stages` (`3` stages confirmés détectés) :**
  1. `[jb-3701552]` *Stage en soutien informatique* — **Canam** (Saint-Gédéon-de-Beauce) — Pertinence DEC `98/100`
  2. `[tc-649103024587672653]` *Stagiaire en informatique* — **CHU de Québec - Université Laval** (`25,45 $/h`)
  3. `[tc-648832462440306363]` *Technicien ou technicienne en informatique* — **CHU de Québec - Université Laval** (`25,45 $/h`, stage détecté dans l'annonce)
- **Filtre `--region Capitale-Nationale --techno Python` :** **7** offres correspondantes (Efficience TI, Canam, FOP Experts Conseils, InnovMetric, CGI, CEPN à Wendake).

### 2.2. Matching ATS, plan d'adaptation CV & lettre personnalisée (profil de référence)
Test exécuté avec le profil de référence anonymisé ([`cv_etudiant_dec_exemple.txt`](cv_etudiant_dec_exemple.txt) + [`lettre_motivation_exemple.txt`](lettre_motivation_exemple.txt)) sur `[jb-3701552]` (*Stage en soutien informatique — Canam*) :
- **Score ATS :** `88/100`
- **Compétences vérifiées mises en avant (présentes dans le CV ET l'offre) :** `Agile / Scrum`, `Linux`, `Réseaux (TCP/IP, VLAN, VPN)`, `Soutien TI / Helpdesk`, `Windows Server`
- **Écarts identifiés honnêtement (absents du CV, jamais ajoutés) :** `Cybersécurité (SIEM / SOC)`, `Mobile (iOS / Android)`, `VMware`
- **Pistes STAR & lettre révisée :** la lettre générée intègre l'employeur (*Canam*), le lieu (*Saint-Gédéon-de-Beauce*), des missions réelles extraites de l'offre, uniquement des faits issus du CV (`Conception et développement d'APIs REST avec Python (FastAPI) et PostgreSQL`, `Français`, `Anglais`) et exclut explicitement les 3 technos non maîtrisées.

### 2.3. Protocole pour l'essai avec ton CV réel (hors Git)
Pour préserver la confidentialité (Loi 25 / RGPD), [`.gitignore`](.gitignore) bloque `*.pdf`, `*.docx`, `mon_cv*`, `ma_lettre*` et `candidature_*/`. Pour valider avec tes propres documents avant la démonstration :

```powershell
# 1. Déposer ton CV personnel (ex. mon_cv.pdf) localement sans le commiter
python poc_guichet_cnp_v2.py --cv mon_cv.pdf --top 5 --exporter-candidature sortie_privee

# 2. Ou importer mon_cv.pdf directement dans l'onglet « 3. Assistant CV & Lettre » de vue_web.py
python vue_web.py
```

---

## 3. Regard critique : limites observées et pistes d'amélioration

1. **Rareté saisonnière des stages en décembre (`3 / 249`) :** la collecte du 14 décembre confirme que la majorité des annonces actives en fin d'automne sont des postes *Intermédiaire* (`124`) ou *Senior* (`97`). Pour un étudiant au DEC, il est pertinent d'élargir le filtre aux **25 postes `Junior / DEC`** en complément des stages.
2. **Résumés partenaires (`3 / 249`) :** certaines fiches agrégées via Guichet-Emplois ne fournissent pas le texte intégral sur la page Guichet-Emplois. L'interface signale désormais honnêtement `Résumé partenaire` au lieu de prétendre qu'il s'agit d'une description complète.
3. **Moteur 100 % déterministe (sans LLM) :** l'extraction par expressions régulières (`49` technologies TI) et la rédaction structurée par gabarits garantissent **zéro hallucination** et un fonctionnement hors ligne gratuit, mais ne capturent pas les compétences formulées avec des synonymes très inhabituels et produisent un style de lettre plus standardisé qu'un modèle génératif.
4. **Limites de l'extracteur PDF (`pypdf`) :** les CV exportés depuis Word/LibreOffice/LaTeX sont lus fidèlement, mais un PDF scanné en image sans couche texte nécessiterait un moteur OCR (ex. Tesseract).
5. **Temps de collecte complète sans cache (`~20 min`) :** le respect strict de `Crawl-delay: 5.0 s` imposé par le `robots.txt` de Guichet-Emplois ralentit la collecte à froid, d'où l'importance du cache disque 24 h qui ramène les réexécutions et filtres à quelques secondes.

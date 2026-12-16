# Validation critique & Essai sur cas réels — JobTailor

**Date :** 15 décembre 2026  
**Version vérifiée :** Jeu consolidé le 15 décembre 2026 (`242` offres TI 2026 uniques, `50/50` tests unitaires hors ligne OK, `21/21` contrôles `--verifier` PASS)

---

## 1. Bilan comparatif Avant / Après assainissement

À la suite de l'audit critique mené sur l'export initial issu du Livrable 3 (30 novembre 2026), plusieurs failles majeures ont été corrigées dans le pipeline :

| Indicateur mesuré | État 30 nov. 2026 (L3 brut) | État 15 déc. 2026 (JobTailor assaini) | Cause de l'amélioration |
| --- | :-: | :-: | --- |
| **Annonces Workada multi-villes** | `218 / 225` sur Guichet-Emplois | **`1 / 242`** (poste TI vérifié) | Priorité `fsrc=16` + rejet intitulés vidéo/design/e-commerce/CAO/enseignement + regroupement multi-villes |
| **Compétences inventées par défaut** | `177 / 385` (`CNP_DEFAULT_SKILLS`) | **`0 / 242`** (`32` annonces restent à `[]`) | Suppression de `CNP_DEFAULT_SKILLS`, du forçage `21222` et filtrage des négations |
| **Vraies descriptions vs résumés** | `164 / 385` vraies descriptions | **`239 / 242` (98,8 %)** | Traçage `description_complete` + collecte directe `fsrc=16` |
| **Offres expirées (`date_fin < aujourd'hui`)** | `249 / 385` (au 14 déc.) | **`0 / 242`** | `reference_date` par défaut = date du jour dans `is_recent_and_valid_offer` |
| **Artefacts d'encodage (`?`, `\ufffd`)** | Présents dans descriptions/puces | **`0 / 242`** | `repair_broken_punctuation` dans `_clean_text` + contrôle dans `--verifier` |
| **Respect `robots.txt` & délais** | Non activé en collecte complète (`0.35 s`) | **5 / 5 sources** (`5.0 s` GE, `≤ 2 req` Remotive) | `check_robots_permission` *fail-closed* (sauf `404`) + arrêt strict `401/403/429` |

---

## 2. Vérification fonctionnelle observée sur le jeu réel (14 déc. 2026)

### 2.1. Recherche de stages et d'emplois TI ciblés
Lors de l'exécution de `.\tester_tout.ps1` sur le jeu consolidé le 15 décembre 2026 :
- **Filtre `--stages` (`3` stages confirmés détectés) :**
  1. `[jb-3701552]` *Stage en soutien informatique* — **Canam** (Saint-Gédéon-de-Beauce) — Pertinence DEC `98/100`
  2. `[tc-649103024587672653]` *Stagiaire en informatique* — **CHU de Québec - Université Laval** (`25,45 $/h`)
  3. `[tc-648832462440306363]` *Technicien ou technicienne en informatique* — **CHU de Québec - Université Laval** (`25,45 $/h`, stage détecté dans l'annonce)
- **Filtre `--region Capitale-Nationale --techno Python` :** **7** offres correspondantes (Efficience TI, Canam, FOP Experts Conseils, InnovMetric, CGI, CEPN à Wendake).

### 2.2. Matching CV / Offre, plan d'adaptation & lettre personnalisée (profil de référence)
Test exécuté avec le profil de référence anonymisé ([`cv_etudiant_dec_exemple.txt`](cv_etudiant_dec_exemple.txt) + [`lettre_motivation_exemple.txt`](lettre_motivation_exemple.txt)) sur `[jb-3701552]` (*Stage en soutien informatique — Canam*) :
- **Score d'adéquation (mots-clés & profil) :** score déterministe transparent (`/100`) prenant en compte couverture technique, domaine, séniorité et présence de preuves d'expérience/projets (un CV vide ou une simple liste de mots-clés sans projets est plafonné/pénalisé).
- **Compétences vérifiées mises en avant (présentes dans le CV ET l'offre) :** `Agile / Scrum`, `Linux`, `Réseaux (TCP/IP, VLAN, VPN)`, `Soutien TI / Helpdesk`, `Windows Server`
- **Écarts identifiés honnêtement (absents du CV, jamais ajoutés) :** `Cybersécurité (SIEM / SOC)`, `Mobile (iOS / Android)`, `VMware`
- **Zéro invention de profil :** si un CV ne mentionne pas de diplôme ou de niveau, `niveau_etudes` et `niveau_seniorite` restent honnêtement à `"Non précisé dans le CV"`, et la lettre laisse des repères `[À préciser]` / `[À compléter]` sans jamais insérer de phrases clichés ni inventer de spécialités.

### 2.3. Protocole pour l'essai avec ton CV réel (hors Git)
Pour préserver la confidentialité (Loi 25 / RGPD), [`.gitignore`](.gitignore) exclut `mon_cv*`, `ma_lettre*`, `*cv_personnel*`, `*lettre_personnelle*`, `candidature_*/` et `sortie_*/`. Pour valider avec tes propres documents avant la démonstration :

```powershell
# 1. Déposer ton CV personnel (ex. mon_cv.pdf) localement sans le commiter
python poc_guichet_cnp_v2.py --cv mon_cv.pdf --top 5 --exporter-candidature sortie_privee

# 2. Ou importer mon_cv.pdf directement dans l'onglet « 3. Assistant CV & Lettre » de vue_web.py
python vue_web.py
```

---

## 3. Regard critique : limites observées et pistes d'amélioration

1. **Rareté saisonnière des stages en décembre (`3 / 242`) :** la consolidation du 15 décembre confirme que la majorité des annonces actives en fin d'automne sont des postes *Senior* (`113`) ou *Intermédiaire* (`99`). Pour un étudiant au DEC, il est pertinent d'élargir le filtre aux **27 postes `Junior / DEC`** en complément des stages.
2. **Résumés partenaires (`3 / 242`) :** certaines fiches agrégées via Guichet-Emplois ne fournissent pas le texte intégral sur la page Guichet-Emplois. L'interface signale désormais honnêtement `Résumé partenaire` au lieu de prétendre qu'il s'agit d'une description complète.
3. **Moteur 100 % déterministe (sans LLM) :** l'extraction par expressions régulières (ignorant les négations explicites comme « aucune connaissance de Python ») et la rédaction par gabarits garantissent **zéro hallucination**, un coût nul et un fonctionnement hors ligne, mais le **Score d'adéquation** ne simule pas un ATS propriétaire d'entreprise et les formulations restent volontairement sobres.
4. **Limites de l'extracteur PDF/DOCX (`pypdf`) :** les PDF scannés en image sans couche texte nécessiteraient un OCR (ex. Tesseract) ; par sécurité anti-DoS, l'application borne l'extraction à 10 Mo / 30 pages (`.pdf`) et 5 Mo XML lus en flux (`.docx`).
5. **Portée technique `robots.txt` vs CGU/ToS :** le collecteur respecte techniquement `robots.txt` en mode strict (*fail-closed* sur erreur/`403`/`5xx`), applique les délais (`5.0 s` sur Guichet-Emplois) et s'arrête immédiatement sur `401/403/429` (`AccessBlockedError`, zéro retry). Toutefois, seuls l'API publique Remotive et Guichet-Emplois (secteur public) offrent un cadre explicitement balisé ; l'extraction automatisée sur des portails commerciaux (Jobboom, Talent.com, Jobillico) reste soumise à leurs conditions d'utilisation (CGU) dans un cadre pédagogique.
6. **Temps de collecte complète sans cache (~20 min) & nettoyage ciblé :** le cache disque 24 h accélère les exécutions suivantes, et `--nettoyer-cache` ne supprime désormais que les pages expirées (> 24 h), explicitement disparues ou corrompues (sans jeter les pages hors-TI valides pendant 24 h).

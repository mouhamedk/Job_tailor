# Comment fonctionne le projet ? (Vue simple de bout en bout)

Ce document explique **comment tout le système fonctionne sans rentrer dans les détails du code** : d'où viennent les offres, comment elles sont nettoyées, stockées, vérifiées et affichées dans le terminal ou sur le navigateur.

---

## 1. Le parcours d'une offre d'emploi (du site Web jusqu'à ton écran)

```text
  5 SITES WEB (Internet)
  ├── 1. Guichet-Emplois (14 codes CNP TI)
  ├── 2. Jobboom (catégorie TI)
  ├── 3. Talent.com (recherches TI + GPS)
  ├── 4. Jobillico (recherches TI)
  └── 5. Remotive (API télétravail Canada)
            │
            ▼
  [1] CACHE HTTP (cache_http.py)
      • Garde les pages téléchargées pendant 24 h dans cache/
      • Relance automatiquement en cas de ralentissement (429 / 5xx / timeout)
            │
            ▼
  [2] COLLECTEURS (collecteurs/)
      • Chaque site a son petit fichier qui lit la page HTML ou JSON
      • Transforme chaque annonce en un format unique : JobBankOffer (modele.py)
            │
            ▼
  [3] FILTRAGE & ENRICHISSEMENT (enrichissement.py)
      • Vérifie que c'est bien de l'informatique (14 codes CNP 2021 TI)
      • Vérifie que l'offre date de 2026 et n'est pas expirée
      • Extrait : technos (49), stage ou non, séniorité, salaire, missions, région QC (17)
            │
            ▼
  [4] DÉDUPLICATION, NOUVEAUTÉS & EXPORTS (pipeline.py)
      • Fusionne la même offre vue sur 2 sites différents (garde la plus complète + `doublons`)
      • Garde les deux si ce sont 2 postes distincts sur le même site
      • Compare avec l'ancien fichier data/offres_unifiees.json -> marque `nouvelle` + liste disparues
      • Écrit tout dans data/ (JSON, CSV Excel, Format Commun 18 champs, historique, rapport)
            │
            ▼
  [5] UTILISATION HORS LIGNE & NAVIGATEUR
      ├── Terminal CLI (poc_guichet_cnp_v2.py) : --filtrer, --cv, --lettre, --nouveautes, --verifier
      ├── Page HTML statique (assistant_et_interface.py) : data/portail_ti_jobtailor.html
      └── Vue Web interactive (vue_web.py / --web) : tout tester en direct dans le navigateur
```

---

## 2. Qui fait quoi dans le dossier ? (1 fichier = 1 rôle)

| Fichier / Dossier | Rôle en une phrase |
| :--- | :--- |
| [`modele.py`](modele.py) | Définit la fiche standard d'une offre (`JobBankOffer`) et les dossiers `data/` et `cache/`. |
| [`cache_http.py`](cache_http.py) | Télécharge les pages poliment, les garde 24 h dans `cache/`, et supprime les anciennes (`--nettoyer-cache`). |
| [`enrichissement.py`](enrichissement.py) | Nettoie le texte/URL et déduit : code CNP TI, domaine TI, compétences, stage, séniorité, salaire et région QC. |
| [`collecteurs/`](collecteurs/__init__.py) | Contient un petit fichier par site (`guichet_emplois.py`, `jobboom.py`, `talent.py`, `jobillico.py`, `remotive.py`). |
| [`pipeline.py`](pipeline.py) | Fusionne les doublons, repère les nouveautés/disparues, produit les fichiers `data/` et exécute `--verifier` et `--purger`. |
| [`assistant_et_interface.py`](assistant_et_interface.py) | Filtre les offres, calcule le Score ATS d'un CV (`--cv`), audite une lettre (`--lettre`), convertit au Format Commun (18 champs) et génère le portail HTML autonome. |
| [`vue_web.py`](vue_web.py) | Démarre un serveur Web local (`http://127.0.0.1:8000`) pour tout tester en un clic dans le navigateur. |
| [`poc_guichet_cnp_v2.py`](poc_guichet_cnp_v2.py) | Le chef d'orchestre en ligne de commande : reçoit tes options (`--collecte-complete`, `--verifier`, `--web`...) et appelle le bon module. |
| [`tester_tout.ps1`](tester_tout.ps1) | Script PowerShell qui lance toutes les vérifications en une seule commande. |

---

## 3. Ce qu'il faut comprendre des mécanismes clés

### A. Pourquoi on a deux « modes » (Collecte live vs Hors ligne) ?
- **Collecte live (`--collecte-complete` ou `.\tester_tout.ps1 -Complet`)** : va chercher les offres fraîches sur Internet, remplit `cache/` et écrit les 5 fichiers par source (`data/offres_guichet_emplois.json`, etc.) puis les fusionne.
- **Mode hors ligne (`--consolider-data`, `--filtrer`, `--cv`, `--verifier`, `.\tester_tout.ps1`)** : ne touche **pas** à Internet ! Il relit instantanément les fichiers déjà dans `data/`. C'est pour ça que ça prend ~10 secondes.

### B. Comment fonctionne le cache (`cache/` et `--nettoyer-cache`) ?
- Chaque page téléchargée est sauvegardée dans `cache/` pendant **24 heures**.
- Si tu relances une collecte dans la journée, le script lit le fichier local au lieu de réinterroger le site Web.
- `--nettoyer-cache` supprime deux choses devenues inutiles : les pages qui ont plus de 24 h **et** les fiches des offres qui ont disparu des résultats.
- `--sans-cache` force le téléchargement neuf depuis Internet sans lire `cache/`.

### C. Comment fonctionne la fusion des doublons ?
- **Même poste sur 2 sites différents** (ex. Jobboom + Jobillico, ou Guichet-Emplois + Talent.com) : le système garde l'offre la plus complète, complète uniquement ses champs vides avec l'autre, conserve le lien partenaire (`url_partenaire`) et note l'identifiant fusionné dans `doublons` (affiché comme *« Aussi publié sur : ... »*).
- **2 annonces différentes sur le même site** (numéros différents) : on garde les deux, car un employeur peut avoir deux postes ouverts au même endroit.

### D. Comment fonctionne le suivi des nouveautés (`--nouveautes` et `historique-collectes.csv`) ?
- Juste avant d'écraser `data/offres_unifiees.json`, le programme garde l'ancienne liste en mémoire.
- Il compare par `(source, source_id)` :
  - Une offre absente la fois précédente est marquée `nouvelle: true`.
  - Une offre présente avant mais absente maintenant passe dans la liste des **disparues** (titre, employeur, lien).
- Une nouvelle ligne est ajoutée à [`data/historique-collectes.csv`](data/historique-collectes.csv) (ouvrable dans Excel) pour suivre l'évolution jour après jour.
- `--purger` remet tout à zéro (y compris l'historique), sauf si tu ajoutes `--garder-historique`.

### E. Comment fonctionne le Format Commun (`JobOffer` — 18 champs) ?
- Pour que ton projet parle la même langue que celui de Grégory et des autres étudiants de la classe, [`data/offres_format_commun.json`](data/offres_format_commun.json) traduit tes 38 champs vers les **18 champs officiels** de [`equipe/gregory/livrable3/models.py`](../../gregory/livrable3/models.py) (sans jamais inventer une donnée manquante).
- `--verifier` vérifie automatiquement que **100 % des offres** respectent ce modèle Pydantic.

### F. Comment fonctionne l'assistant CV & Lettre (`--cv` et `--lettre`) ?
- **Zéro hallucination** : il ne invente aucune compétence.
- Pour le **CV** : il extrait tes technos réelles (`.txt`, `.md`, `.json`, `.docx`), regarde ton niveau (stage/junior) et calcule un Score ATS (`/100`) face à chaque offre en montrant ce que tu **maîtrises déjà** vs ce qu'il **manque**.
- Pour la **lettre** : il vérifie la structure *Vous / Moi / Nous*, si le nom de l'employeur et le titre du poste apparaissent, s'il reste des zones `[à remplir]` et quelles technos de l'offre manquent dans ton texte.

### G. Quelle différence entre `--html` et `--web` ?
- **`--html`** crée un fichier statique ([`data/portail_ti_jobtailor.html`](data/portail_ti_jobtailor.html)) : pratique pour l'envoyer par courriel ou l'ouvrir sans Python, mais il ne peut pas exécuter tes scripts Python.
- **`--web`** ([`vue_web.py`](vue_web.py)) lance un petit serveur Python local (`http://127.0.0.1:8000`) qui te permet de **tout tester en direct** depuis ton navigateur (lancer `--verifier`, lancer les 28 tests unitaires, tester `--cv`/`--lettre`, nettoyer le cache, purger ou relancer une collecte).

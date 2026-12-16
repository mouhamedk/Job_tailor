"""Tests unitaires 100 % hors ligne pour le collecteur multi-sources enrichi (Livrable 3 - Lot 4 Final)."""

import csv
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch
import zipfile

from assistant_et_interface import (
    audit_cover_letter,
    build_candidate_profile_from_text,
    build_tailored_cv_plan,
    convert_to_common_format_dict,
    export_common_format_json,
    filter_offers,
    format_filtered_offers_summary,
    generate_interactive_html_portal,
    generate_tailored_cover_letter,
    is_recent_and_valid_offer,
    match_cv_against_offers,
    read_cv_document,
    validate_common_format_records,
)
from poc_guichet_cnp_v2 import (
    CNP_2021_TI_DICT,
    CNP_CODES_TI,
    JobBankOffer,
    _cache_file_for_url,
    build_cnp_search_url,
    build_collection_report,
    build_jobboom_listing_url,
    classify_cnp_2021,
    clean_cache,
    collect_guichet_paginated_offers,
    collect_jobboom_paginated_urls,
    compute_content_hash,
    compute_dec_relevance_score,
    consolidate_data_directory,
    detect_stage_status,
    detect_ti_domain,
    enrich_offer_metadata,
    export_offers_to_csv,
    extract_education_level,
    extract_experience_and_seniority,
    extract_key_missions,
    extract_tech_skills,
    format_changes_report,
    get_cached_or_fetch,
    normalize_job_url,
    parse_iso_date,
    parse_job_detail_html,
    parse_jobboom_listing_html,
    parse_json_ld_job_posting,
    parse_remotive_job_item,
    parse_salary_details,
    parse_search_results_html,
    parse_talent_job_detail_html,
    purge_generated_outputs,
    resolve_quebec_location,
    split_recent_offers,
    unify_and_deduplicate_offers,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


class TestPocGuichetCnpV2(unittest.TestCase):
    def setUp(self) -> None:
        self.list_html = (FIXTURES_DIR / "liste_resultats_exemple.html").read_text(encoding="utf-8")
        self.detail_html = (FIXTURES_DIR / "fiche_offre_imbriquee.html").read_text(encoding="utf-8")

    def test_build_cnp_search_url_includes_14_cnp_and_corrects_fsrc_16(self) -> None:
        # En Lot 4, student_only=True n'ajoute plus fsrc=16 (qui filtre la source Guichet-Emplois directe et non les stages)
        url = build_cnp_search_url(province="QC", student_only=True, page=2)
        self.assertIn("fprov=QC", url)
        self.assertNotIn("fsrc=16", url)
        self.assertIn("page=2", url)
        self.assertEqual(len(CNP_CODES_TI), 14)
        for code in CNP_CODES_TI:
            self.assertIn(f"fn21={code}", url)

        # fsrc=16 n'est ajouté que si guichet_direct_only=True est demandé explicitement
        direct_url = build_cnp_search_url(province="QC", guichet_direct_only=True)
        self.assertIn("fsrc=16", direct_url)

    def test_parse_search_results_extracts_iso_date_clean_salary_and_partner(self) -> None:
        offers = parse_search_results_html(self.list_html)
        self.assertEqual(len(offers), 2)

        first = offers[0]
        self.assertEqual(first.id, "ge-50711091")
        self.assertEqual(first.source_id, "50711091")
        self.assertEqual(first.cnp_title, "agent/agente de soutien aux utilisateurs")
        self.assertEqual(first.code_cnp, "22221")
        self.assertEqual(first.domaine_ti, "tech_support")
        self.assertEqual(first.entreprise, "GolfIn - Saint-Georges")
        self.assertEqual(first.modalite, "Hybride")
        self.assertEqual(first.salaire, "22,50 $ de l'heure")
        self.assertEqual(first.salaire_min, 22.5)
        self.assertEqual(first.unite_salaire, "heure")
        self.assertEqual(first.date_publication, "2026-11-12")
        self.assertEqual(first.source_partenaire, "Jobillico")
        self.assertEqual(first.ville, "Saint-Georges")
        self.assertEqual(first.region_administrative, "Chaudière-Appalaches")

        second = offers[1]
        self.assertIsNone(second.salaire)
        self.assertEqual(second.date_publication, "2026-11-10")
        self.assertEqual(second.source_partenaire, "Guichet-Emplois")

    def test_parse_job_detail_handles_nested_divs_and_extracts_skills(self) -> None:
        offer = JobBankOffer(
            id="ge-50711091",
            source_id="50711091",
            url="https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/50711091",
            cnp_title="agent/agente de soutien aux utilisateurs",
            titre="agent/agente de soutien aux utilisateurs",
        )
        enriched = parse_job_detail_html(self.detail_html, offer)

        self.assertEqual(enriched.titre, "Stagiaire en soutien informatique et réseaux")
        self.assertEqual(enriched.code_cnp, "22221")
        self.assertEqual(enriched.domaine_ti, "tech_support")
        self.assertEqual(enriched.niveau_seniorite, "Étudiant / Stage")
        self.assertEqual(enriched.date_fin, "2026-12-15")
        self.assertEqual(enriched.type_poste, "Temporaire, Temps plein")
        self.assertEqual(enriched.niveau_etudes, "Études collégiales (DEC)")
        self.assertIsNotNone(enriched.description)
        self.assertIn("Responsabilités principales après le premier div imbriqué", enriched.description or "")
        self.assertIn("Linux", enriched.competences_cles)
        self.assertTrue(enriched.est_stage)
        self.assertEqual(enriched.statut_stage, "confirmed_stage")
        self.assertGreaterEqual(enriched.score_pertinence_dec, 75)

    def test_parse_job_detail_cleans_double_escaped_partner_html_and_brief_fallback(self) -> None:
        partner_html = """
        <main>
          <span property="title">architecte d'applications</span>
          <div class="source-title-inner">
            <span class="orig-title-label">Appellation affichée :</span> Stagiaire Python &amp; Docker
          </div>
          <a id="externalJobLink" href="https://www.jobillico.com/fr/offre-d-emploi/test/123456?utm_source=jobbank">Voir</a>
          <span class="hidden" property="description">
            &lt;p&gt;&lt;strong&gt;Poste offert :&lt;/strong&gt; Développement backend FastAPI et PostgreSQL&lt;/p&gt;
          </span>
        </main>
        """
        offer = JobBankOffer(id="ge-50726141", source_id="50726141", url="https://example.com")
        enriched = parse_job_detail_html(partner_html, offer)
        self.assertEqual(enriched.titre_employeur, "Stagiaire Python & Docker")
        self.assertEqual(enriched.url_partenaire, "https://www.jobillico.com/fr/offre-d-emploi/test/123456")
        self.assertEqual(enriched.description, "Poste offert : Développement backend FastAPI et PostgreSQL")
        self.assertEqual(enriched.statut_stage, "confirmed_stage")
        self.assertEqual(enriched.competences_cles, ["Docker", "FastAPI", "PostgreSQL", "Python"])
        self.assertEqual(enriched.code_cnp, "21232")
        self.assertEqual(enriched.domaine_ti, "tech_backend")

    def test_extract_tech_skills_ignores_french_false_positives(self) -> None:
        skills = extract_tech_skills("C'est une vue d'ensemble du projet en Python, C# et Vue.js.")
        self.assertEqual(skills, ["C#", "Python", "Vue.js"])
        self.assertNotIn("C", skills)

    def test_detect_stage_excludes_supervision_false_positive(self) -> None:
        status = detect_stage_status(
            "Développeur senior Python",
            "Vous serez amené à superviser des stagiaires et accompagner les juniors.",
        )
        self.assertEqual(status, "not_indicated")

    def test_parse_talent_and_jobboom_json_ld(self) -> None:
        talent_html = """
        <html><head><script type="application/ld+json">
        {"@context":"https://schema.org","@graph":[{
          "@type":"JobPosting",
          "title":"Stagiaire Développeur Python",
          "datePosted":"2026-11-15",
          "employmentType":"INTERN",
          "description":"<p>Maîtrise de Python, Docker et SQL.</p>",
          "hiringOrganization":{"name":"Tech Québec"},
          "jobLocation":{
            "address":{"addressLocality":"Québec","addressRegion":"QC","postalCode":"G1R 2J6"},
            "geo":{"latitude":46.8139,"longitude":-71.2080}
          }
        }]}
        </script></head></html>
        """
        tc_offer = parse_talent_job_detail_html(talent_html, "https://ca.talent.com/fr/view?id=999&utm_source=test")
        self.assertIsNotNone(tc_offer)
        assert tc_offer is not None
        self.assertEqual(tc_offer.id, "tc-999")
        self.assertEqual(tc_offer.url, "https://ca.talent.com/fr/view?id=999")
        self.assertEqual(tc_offer.code_cnp, "21232")
        self.assertEqual(tc_offer.cnp_title, CNP_2021_TI_DICT["21232"])
        self.assertEqual(tc_offer.ville, "Québec")
        self.assertEqual(tc_offer.region_administrative, "Capitale-Nationale")
        self.assertEqual(tc_offer.code_postal, "G1R 2J6")
        self.assertEqual(tc_offer.latitude, 46.8139)
        self.assertEqual(tc_offer.competences_cles, ["Docker", "Python", "SQL"])
        self.assertTrue(tc_offer.est_stage)

        jb_list_html = """
        <div class="job_item job_item_sponsorship" data-url="/fr/offre-emploi/sponsor_p111"></div>
        <div class="job_item" data-url="/fr/offre-emploi/dev-python_p222222"></div>
        """
        jb_urls = parse_jobboom_listing_html(jb_list_html)
        self.assertEqual(jb_urls, ["https://www.jobboom.com/fr/offre-emploi/dev-python_p222222"])

    def test_disk_cache_hit_skips_network_and_sleep(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_dir = Path(tmp_dir)
            target_url = "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/50711091"

            mock_session = MagicMock()
            mock_resp = MagicMock()
            mock_resp.text = "<html>Fiche mise en cache</html>"
            mock_session.get.return_value = mock_resp

            content_1, from_cache_1 = get_cached_or_fetch(
                mock_session,
                target_url,
                cache_dir=cache_dir,
                ttl_seconds=86400,
                delay=0.0,
                use_cache=True,
            )
            self.assertFalse(from_cache_1)
            self.assertEqual(content_1, "<html>Fiche mise en cache</html>")
            self.assertEqual(mock_session.get.call_count, 1)

            with patch("poc_guichet_cnp_v2.time.sleep") as mock_sleep:
                content_2, from_cache_2 = get_cached_or_fetch(
                    mock_session,
                    target_url,
                    cache_dir=cache_dir,
                    ttl_seconds=86400,
                    delay=5.0,
                    use_cache=True,
                )
                self.assertTrue(from_cache_2)
                self.assertEqual(content_2, "<html>Fiche mise en cache</html>")
                self.assertEqual(mock_session.get.call_count, 1)
                mock_sleep.assert_not_called()

    def test_disk_cache_expired_refetches_from_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_dir = Path(tmp_dir)
            target_url = "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/99999999"
            cache_file = _cache_file_for_url(target_url, cache_dir=cache_dir)

            expired_payload = {
                "url": target_url,
                "fetched_at": time.time() - (25 * 3600),
                "content": "<html>Ancienne version expirée</html>",
            }
            cache_file.write_text(json.dumps(expired_payload), encoding="utf-8")

            mock_session = MagicMock()
            mock_resp = MagicMock()
            mock_resp.text = "<html>Nouvelle version fraîche</html>"
            mock_session.get.return_value = mock_resp

            content, from_cache = get_cached_or_fetch(
                mock_session,
                target_url,
                cache_dir=cache_dir,
                ttl_seconds=86400,
                delay=0.0,
                use_cache=True,
            )
            self.assertFalse(from_cache)
            self.assertEqual(content, "<html>Nouvelle version fraîche</html>")
            self.assertEqual(mock_session.get.call_count, 1)

    def test_pagination_guichet_and_jobboom_multi_pages_deduplicates(self) -> None:
        self.assertIn("page=2", build_jobboom_listing_url(page=2))

        page2_html = """
        <article id="article-50711091">
          <span class="noctitle">agent/agente de soutien aux utilisateurs</span>
          <li class="business">GolfIn - Saint-Georges</li>
        </article>
        <article id="article-50999999">
          <span class="noctitle">développeur/développeuse Python</span>
          <li class="business">Québec Numérique</li>
        </article>
        """
        mock_ge_session = MagicMock()
        resp_p1 = MagicMock(text=self.list_html)
        resp_p2 = MagicMock(text=page2_html)
        mock_ge_session.get.side_effect = [resp_p1, resp_p2]

        ge_offers = collect_guichet_paginated_offers(mock_ge_session, pages=2, delay=0.0)
        self.assertEqual(mock_ge_session.get.call_count, 2)
        self.assertEqual([o.id for o in ge_offers], ["ge-50711091", "ge-50684844", "ge-50999999"])

        jb_p1 = """
        <div class="job_item job_item_sponsorship" data-url="/fr/offre-emploi/pub_p100"></div>
        <div class="job_item" data-url="/fr/offre-emploi/dev-a_p111111"></div>
        """
        jb_p2 = """
        <div class="job_item" data-url="/fr/offre-emploi/dev-a_p111111"></div>
        <div class="job_item" data-url="/fr/offre-emploi/dev-b_p222222"></div>
        """
        mock_jb_session = MagicMock()
        mock_jb_session.get.side_effect = [MagicMock(text=jb_p1), MagicMock(text=jb_p2)]

        jb_urls = collect_jobboom_paginated_urls(mock_jb_session, pages=2, delay=0.0)
        self.assertEqual(mock_jb_session.get.call_count, 2)
        self.assertEqual(
            jb_urls,
            [
                "https://www.jobboom.com/fr/offre-emploi/dev-a_p111111",
                "https://www.jobboom.com/fr/offre-emploi/dev-b_p222222",
            ],
        )

    # ==========================================================================
    # Nouveaux tests unitaires hors ligne du Lot 4
    # ==========================================================================
    def test_classify_cnp_2021_assigns_14_codes_and_rejects_non_ti_noise(self) -> None:
        # Vérification des classifications TI positives
        self.assertEqual(classify_cnp_2021("Développeur Full Stack React & Node.js"), ("21234", CNP_2021_TI_DICT["21234"]))
        self.assertEqual(classify_cnp_2021("Développeur logiciel Python Backend"), ("21232", CNP_2021_TI_DICT["21232"]))
        self.assertEqual(classify_cnp_2021("Analyste junior en cybersécurité"), ("21220", CNP_2021_TI_DICT["21220"]))
        self.assertEqual(classify_cnp_2021("Data Scientist / Spécialiste IA"), ("21211", CNP_2021_TI_DICT["21211"]))
        self.assertEqual(classify_cnp_2021("Administrateur de base de données PostgreSQL"), ("21223", CNP_2021_TI_DICT["21223"]))
        self.assertEqual(classify_cnp_2021("Technicien(ne) informatique - Soutien aux utilisateurs"), ("22221", CNP_2021_TI_DICT["22221"]))
        self.assertEqual(classify_cnp_2021("Administrateur(trice) systèmes et réseaux Linux"), ("22220", CNP_2021_TI_DICT["22220"]))
        self.assertEqual(classify_cnp_2021("Analyste en assurance qualité logicielle (QA)"), ("22222", CNP_2021_TI_DICT["22222"]))
        self.assertEqual(classify_cnp_2021("Chef.fe d'équipe TI"), ("20012", CNP_2021_TI_DICT["20012"]))
        self.assertEqual(classify_cnp_2021("Ingénieur DevOps et infonuagique"), ("21231", CNP_2021_TI_DICT["21231"]))
        self.assertEqual(classify_cnp_2021("Concepteur Web UI/UX"), ("21233", CNP_2021_TI_DICT["21233"]))
        self.assertEqual(classify_cnp_2021("Analyste fonctionnel SAP"), ("21221", CNP_2021_TI_DICT["21221"]))

        # Vérification du rejet strict des postes hors TI (0 faux positif)
        non_ti_titles = [
            "YouTube Creator",
            "Office Assistant",
            "Opérateur.trice à l'enneigement",
            "Programmeur CNC",
            "Audio Specialist",
            "Chef des ventes",
            "Charpentier-menuisier",
            "Commis d'épicerie",
            "Journalier au désassemblage de matériel informatique",
            "AI Trainer - Video Annotation",
            "Conseiller·ère en Recrutement TI et Développement Commercial",
        ]
        for noisy_title in non_ti_titles:
            self.assertIsNone(
                classify_cnp_2021(noisy_title, "Poste temps plein au Québec."),
                msg=f"Le poste hors TI '{noisy_title}' aurait dû être rejeté.",
            )

    def test_parsers_filter_out_non_ti_offers_on_jobboom_talent_and_remotive(self) -> None:
        non_ti_json_ld = """
        <html><head><script type="application/ld+json">
        {"@context":"https://schema.org","@type":"JobPosting",
         "title":"Chef des ventes / Office Assistant",
         "description":"Gestion des ventes et accueil des clients.",
         "hiringOrganization":{"name":"Commerce Inc"},
         "jobLocation":{"address":{"addressLocality":"Montréal","addressRegion":"QC"}}}
        </script></head></html>
        """
        self.assertIsNone(parse_json_ld_job_posting(non_ti_json_ld, "https://www.jobboom.com/fr/offre-emploi/x_p12345", "jobboom", "jb"))
        self.assertIsNone(parse_talent_job_detail_html(non_ti_json_ld, "https://ca.talent.com/fr/view?id=12345"))

        noisy_remotive_item = {
            "id": 999999,
            "url": "https://remotive.com/remote-jobs/other/youtube-creator-999999",
            "title": "YouTube Creator & Video Annotation",
            "company_name": "MediaCorp",
            "candidate_required_location": "Canada",
            "description": "<p>Create videos for social media channels.</p>",
            "tags": ["video", "youtube"],
        }
        self.assertIsNone(parse_remotive_job_item(noisy_remotive_item))

    def test_jobtailor_domain_missions_seniority_salary_and_17_quebec_regions(self) -> None:
        self.assertEqual(detect_ti_domain("Analyste en cybersécurité SOC", code_cnp="21220"), "cybersecurite")
        self.assertEqual(detect_ti_domain("Ingénieur DevOps Cloud Azure", code_cnp="21231"), "devops_cloud")
        self.assertEqual(detect_ti_domain("Data Scientist Python", code_cnp="21211"), "data_ia")
        self.assertEqual(detect_ti_domain("Développeur Frontend React", code_cnp="21234"), "tech_frontend")
        self.assertEqual(detect_ti_domain("Technicien informatique niveau 2", code_cnp="22221"), "tech_support")
        self.assertEqual(detect_ti_domain("Développeur Backend Python FastAPI", code_cnp="21232"), "tech_backend")

        desc = (
            "Études: Collégial (DEC) en informatique. "
            "Principales responsabilités : • Concevoir des APIs REST avec FastAPI et PostgreSQL; "
            "• Automatiser les tests unitaires et le déploiement Docker. "
            "Exigences : 1 à 2 ans d'expérience. Salaire : Entre 28,50 $ et 35,00 $/heure."
        )
        missions = extract_key_missions(desc)
        self.assertGreaterEqual(len(missions), 2)
        self.assertIn("FastAPI", missions[0])

        edu = extract_education_level(None, desc)
        self.assertIsNotNone(edu)
        exp_req, seniority = extract_experience_and_seniority("Développeur junior Python", desc, est_stage=False)
        self.assertEqual(exp_req, "1 à 2 ans")
        self.assertEqual(seniority, "Junior / DEC")

        sal_txt, sal_min, sal_max, sal_unit = parse_salary_details(None, description=desc)
        self.assertIsNotNone(sal_txt)
        self.assertEqual(sal_min, 28.5)
        self.assertEqual(sal_max, 35.0)
        self.assertEqual(sal_unit, "heure")

        ville, prov, region, postal = resolve_quebec_location("Lévis (QC)", "QC", "Bureau situé au G6V 0A1.")
        self.assertEqual(ville, "Lévis")
        self.assertEqual(prov, "QC")
        self.assertEqual(region, "Chaudière-Appalaches")
        self.assertEqual(postal, "G6V 0A1")

    def test_url_normalization_content_hash_and_dec_relevance_score(self) -> None:
        dirty_url = "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/50711091;jsessionid=ABC123XYZ?utm_source=google&fbclid=999"
        clean_u = normalize_job_url(dirty_url)
        self.assertEqual(clean_u, "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/50711091")

        h1 = compute_content_hash(dirty_url, "Stagiaire Python", "Tech QC", "Développement FastAPI")
        h2 = compute_content_hash(clean_u, "stagiaire python", "Tech QC", "Développement FastAPI")
        self.assertEqual(len(h1), 16)
        self.assertEqual(h1, h2)

        stage_dec = enrich_offer_metadata(
            JobBankOffer(
                id="ge-1",
                source_id="1",
                url=clean_u,
                titre="Stagiaire développeur Python",
                entreprise="Tech Québec",
                lieu="Québec (QC)",
                modalite="Hybride",
                niveau_etudes="Collégial (DEC)",
                salaire="24,00 $ de l'heure",
                competences_cles=["Docker", "FastAPI", "Git", "PostgreSQL", "Python", "SQL"],
                description="Principales responsabilités : • Développer des services backend Python et SQL.",
            )
        )
        senior_phd = enrich_offer_metadata(
            JobBankOffer(
                id="ge-2",
                source_id="2",
                url="https://example.com/2",
                titre="Architecte quantique principal",
                entreprise="Quantum Corp",
                lieu="Toronto, ON",
                province="ON",
                niveau_etudes="Universitaire (Doctorat)",
                description="Doctorat et 10 ans d'expérience requis.",
            )
        )
        self.assertGreater(stage_dec.score_pertinence_dec, senior_phd.score_pertinence_dec)
        self.assertGreaterEqual(stage_dec.score_pertinence_dec, 85)

    def test_deduplication_cross_source_merge_and_csv_utf8_sig_export(self) -> None:
        # Même offre vue sur Guichet-Emplois (avec salaire) et sur Talent.com (avec GPS et description longue)
        off_ge = enrich_offer_metadata(
            JobBankOffer(
                id="ge-50700001",
                source_id="50700001",
                url="https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/50700001",
                titre="développeur/développeuse de logiciels",
                titre_employeur="Développeur Full Stack Python",
                entreprise="Solutions Nordiques Inc.",
                lieu="Québec (QC)",
                source="guichet-emplois",
                source_partenaire="Talent.com",
                salaire="38,00 $ de l'heure",
                competences_cles=["Python"],
                description="Offre #987654321 courte.",
            )
        )
        off_tc = enrich_offer_metadata(
            JobBankOffer(
                id="tc-987654321",
                source_id="987654321",
                url="https://ca.talent.com/fr/view?id=987654321",
                titre="Développeur Full Stack Python",
                titre_employeur="Développeur Full Stack Python",
                entreprise="Solutions Nordiques",
                lieu="Québec City (QC)",
                source="talent-canada",
                latitude=46.8139,
                longitude=-71.2080,
                competences_cles=["Docker", "Python", "React", "SQL"],
                description="Description complète sur Talent.com : Principales responsabilités : • Développer avec Python, React, Docker et SQL.",
            )
        )

        unified, stats = unify_and_deduplicate_offers([off_ge, off_tc])
        self.assertEqual(len(unified), 1)
        self.assertEqual(stats["doublons_inter_fusionnes"], 1)
        merged = unified[0]
        self.assertEqual(merged.latitude, 46.8139)
        self.assertEqual(merged.salaire_min, 38.0)
        self.assertEqual(merged.competences_cles, ["Docker", "Python", "React", "SQL"])
        self.assertEqual(merged.url_partenaire, "https://ca.talent.com/fr/view?id=987654321")

        with tempfile.TemporaryDirectory() as tmp_dir:
            csv_path = Path(tmp_dir) / "offres_unifiees.csv"
            export_offers_to_csv(unified, csv_path)
            raw_bytes = csv_path.read_bytes()
            self.assertTrue(raw_bytes.startswith(b"\xef\xbb\xbf"), "Le CSV doit commencer par le BOM UTF-8 (utf-8-sig) pour Excel.")
            with csv_path.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f, delimiter=";"))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["code_cnp"], "21234")
            self.assertEqual(rows[0]["region_administrative"], "Capitale-Nationale")

            report = build_collection_report(
                {"guichet-emplois": {"brutes_lues": 1, "retenues_ti_cnp": 1, "rejetees_hors_ti": 0}},
                stats,
                unified,
            )
            self.assertEqual(report["total_offres_unifiees_ti"], 1)
            self.assertEqual(report["offres_avec_coordonnees_gps"], 1)

    def test_consolidate_data_directory_filters_noise_and_writes_unified_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            d_dir = Path(tmp_dir)
            (d_dir / "offres_guichet_emplois.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "ge-100",
                            "source_id": "100",
                            "url": "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/100;jsessionid=999",
                            "titre": "développeur/développeuse Python",
                            "entreprise": "Alpha TI Inc.",
                            "lieu": "Québec (QC)",
                            "salaire": "35,00 $ de l'heure",
                            "description": "Développement Python et SQL.",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (d_dir / "offres_jobboom.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "jb-200",
                            "source_id": "200",
                            "url": "https://www.jobboom.com/fr/offre-emploi/dev_p200",
                            "titre": "Chef des ventes",
                            "entreprise": "Ventes Inc.",
                            "lieu": "Montréal (QC)",
                            "description": "Prospection commerciale.",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            report = consolidate_data_directory(d_dir)
            self.assertEqual(report["total_offres_unifiees_ti"], 1)
            self.assertEqual(report["collecte_par_source"]["jobboom"]["rejetees_hors_ti"], 1)
            self.assertTrue((d_dir / "offres_unifiees.json").is_file())
            self.assertTrue((d_dir / "offres_unifiees.csv").is_file())
            self.assertTrue((d_dir / "rapport_collecte.json").is_file())

    def test_is_recent_and_valid_offer_rejects_old_2023_offers_and_expired_dates(self) -> None:
        old_offer = JobBankOffer(
            id="jb-2023",
            source_id="2023",
            url="https://www.jobboom.com/fr/offre-emploi/dev_p2023",
            titre="Développeur Python",
            date_publication="2023-06-29",
        )
        valid_offer = JobBankOffer(
            id="ge-2026",
            source_id="2026",
            url="https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/2026",
            titre="Développeur Python",
            date_publication="2026-11-12",
            date_fin="2026-12-15",
        )
        self.assertFalse(is_recent_and_valid_offer(old_offer, min_year=2026))
        self.assertTrue(is_recent_and_valid_offer(valid_offer, min_year=2026, reference_date="2026-11-22"))
        self.assertFalse(is_recent_and_valid_offer(valid_offer, min_year=2026, reference_date="2026-12-20"))

        expired_by_default = JobBankOffer(
            id="ge-exp",
            source_id="exp",
            url="https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/exp",
            titre="Développeur Python",
            date_publication="2026-01-10",
            date_fin="2026-02-01",
        )
        self.assertFalse(is_recent_and_valid_offer(expired_by_default, min_year=2026))

        kept, nb_old = split_recent_offers([old_offer, valid_offer, expired_by_default], reference_date="2026-11-22")
        self.assertEqual([o.id for o in kept], ["ge-2026"])
        self.assertEqual(nb_old, 2)

    def test_filter_offers_multicriteria_offline(self) -> None:
        o1 = enrich_offer_metadata(
            JobBankOffer(
                id="ge-1",
                source_id="1",
                url="https://example.com/1",
                titre="Stagiaire Développeur Python",
                entreprise="Tech Québec",
                lieu="Québec (QC)",
                source="guichet-emplois",
                date_publication="2026-11-12",
                salaire="26,00 $ de l'heure",
                est_stage=True,
                statut_stage="confirmed_stage",
                competences_cles=["Docker", "FastAPI", "Python", "SQL"],
            )
        )
        o2 = enrich_offer_metadata(
            JobBankOffer(
                id="jb-2",
                source_id="2",
                url="https://example.com/2",
                titre="Architecte Cloud Senior",
                entreprise="Cloud Montréal",
                lieu="Montréal (QC)",
                source="jobboom",
                date_publication="2026-11-10",
                salaire="120 000 $ par année",
                est_stage=False,
                statut_stage="not_indicated",
                competences_cles=["AWS", "Kubernetes", "Terraform"],
            )
        )
        self.assertEqual(len(filter_offers([o1, o2], region="Capitale-Nationale")), 1)
        self.assertEqual(len(filter_offers([o1, o2], techno="Python", stages_only=True)), 1)
        self.assertEqual(len(filter_offers([o1, o2], domaine="devops_cloud")), 1)
        self.assertEqual(len(filter_offers([o1, o2], salaire_min=25.0, unite_salaire="heure")), 1)
        self.assertEqual(len(filter_offers([o1, o2], salaire_min=30.0, unite_salaire="heure")), 0)

    def test_read_cv_document_docx_and_match_cv_against_offers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            docx_path = Path(tmp_dir) / "cv_test.docx"
            xml_content = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body>"
                "<w:p><w:r><w:t>Étudiant DEC en informatique à Québec — recherche de stage</w:t></w:r></w:p>"
                "<w:p><w:r><w:t>Compétences : Python, FastAPI, PostgreSQL, Docker, Git, Linux, SQL.</w:t></w:r></w:p>"
                "</w:body></w:document>"
            )
            with zipfile.ZipFile(docx_path, "w") as zf:
                zf.writestr("word/document.xml", xml_content)

            cv_text = read_cv_document(docx_path)
            self.assertIn("FastAPI", cv_text)

            target_offer = enrich_offer_metadata(
                JobBankOffer(
                    id="ge-101",
                    source_id="101",
                    url="https://example.com/101",
                    titre="Stagiaire Développeur Python Backend",
                    entreprise="Québec Numérique",
                    lieu="Québec (QC)",
                    date_publication="2026-11-15",
                    est_stage=True,
                    statut_stage="confirmed_stage",
                    competences_cles=["Docker", "FastAPI", "Git", "PostgreSQL", "Python", "SQL"],
                    description="Stage DEC en développement backend Python FastAPI et PostgreSQL.",
                )
            )
            unrelated_offer = enrich_offer_metadata(
                JobBankOffer(
                    id="jb-202",
                    source_id="202",
                    url="https://example.com/202",
                    titre="Architecte SAP Senior",
                    entreprise="ERP Corp",
                    lieu="Montréal (QC)",
                    date_publication="2026-11-15",
                    competences_cles=["Oracle", "SAP"],
                    description="10 ans d'expérience SAP requis.",
                )
            )

            profile, matches = match_cv_against_offers(cv_text, [unrelated_offer, target_offer], top_n=2)
            self.assertTrue(profile.cherche_stage)
            self.assertIn("Python", profile.competences)
            self.assertEqual(matches[0].offer.id, "ge-101")
            self.assertGreater(matches[0].score_ats, matches[1].score_ats)
            self.assertGreaterEqual(matches[0].score_ats, 80)

    def test_audit_cover_letter_detects_placeholders_and_missing_keywords(self) -> None:
        offer = enrich_offer_metadata(
            JobBankOffer(
                id="ge-500",
                source_id="500",
                url="https://example.com/500",
                titre="Stagiaire Développeur Python",
                entreprise="GolfIn Québec",
                lieu="Québec (QC)",
                competences_cles=["Docker", "FastAPI", "PostgreSQL", "Python"],
                missions_cles=["Concevoir des APIs REST performantes", "Automatiser les tests unitaires"],
            )
        )
        draft_letter = (
            "Madame, Monsieur, Je postule pour le poste de [nom du poste] au sein de votre équipe. "
            "Grâce à ma formation DEC, j'utilise Python et Git dans mes projets. "
            "Je serais ravi d'échanger en entrevue afin de contribuer ensemble."
        )
        audit = audit_cover_letter(draft_letter, offer, cv_text="Compétences : Python, Docker, FastAPI, Git")
        self.assertFalse(audit.mentionne_employeur)
        self.assertIn("[nom du poste]", audit.zones_a_remplir_oubliees)
        self.assertIn("Python", audit.technologies_citees)
        self.assertIn("Docker", audit.technologies_manquantes)
        self.assertTrue(any("GolfIn" in c for c in audit.conseils))
        self.assertTrue(any("Docker" in c for c in audit.conseils))

    def test_convert_to_common_format_and_generate_xss_safe_html_portal(self) -> None:
        xss_offer = enrich_offer_metadata(
            JobBankOffer(
                id="ge-777",
                source_id="777",
                url="https://example.com/777",
                titre="Développeur Python </script><script>alert(1)</script>",
                entreprise="SecuCorp",
                lieu="Québec (QC)",
                date_publication="2026-11-15",
                competences_cles=["Python", "SQL"],
            )
        )
        common_dict = convert_to_common_format_dict(xss_offer)
        self.assertEqual(common_dict["id"], "ge-777")
        self.assertIn("statut_stage", common_dict)
        self.assertIn("competences_cles", common_dict)

        with tempfile.TemporaryDirectory() as tmp_dir:
            common_path = Path(tmp_dir) / "offres_format_commun.json"
            html_path = Path(tmp_dir) / "portail_ti_jobtailor.html"
            export_common_format_json([xss_offer], common_path)
            generate_interactive_html_portal([xss_offer], html_path)

            self.assertTrue(common_path.is_file())
            html_text = html_path.read_text(encoding="utf-8")
            self.assertNotIn("</script><script>alert(1)", html_text)
            self.assertIn("<\\/script>", html_text)

    def test_nouveautes_disparues_historique_et_purge_garder_historique(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            d_dir = Path(tmp_dir) / "data"
            c_dir = Path(tmp_dir) / "cache"
            d_dir.mkdir(parents=True, exist_ok=True)
            c_dir.mkdir(parents=True, exist_ok=True)

            # Collecte 1 : offres ge-100 et jb-200
            (d_dir / "offres_guichet_emplois.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "ge-100",
                            "source_id": "100",
                            "url": "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/100",
                            "titre": "Développeur Python",
                            "entreprise": "Alpha TI",
                            "lieu": "Québec (QC)",
                            "date_publication": "2026-11-10",
                            "description": "Développement Python et SQL.",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (d_dir / "offres_jobboom.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "jb-200",
                            "source_id": "200",
                            "url": "https://www.jobboom.com/fr/offre-emploi/dev_p200",
                            "titre": "Analyste programmeur Java",
                            "entreprise": "Beta TI",
                            "lieu": "Montréal (QC)",
                            "date_publication": "2026-11-11",
                            "description": "Développement Java et Spring.",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            consolidate_data_directory(d_dir)

            # Collecte 2 : jb-200 disparaît, ge-100 reste, ge-300 apparaît
            (d_dir / "offres_jobboom.json").write_text("[]", encoding="utf-8")
            (d_dir / "offres_guichet_emplois.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "ge-100",
                            "source_id": "100",
                            "url": "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/100",
                            "titre": "Développeur Python",
                            "entreprise": "Alpha TI",
                            "lieu": "Québec (QC)",
                            "date_publication": "2026-11-10",
                            "description": "Développement Python et SQL.",
                        },
                        {
                            "id": "ge-300",
                            "source_id": "300",
                            "url": "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/300",
                            "titre": "Administrateur système Linux",
                            "entreprise": "Gamma TI",
                            "lieu": "Lévis (QC)",
                            "date_publication": "2026-11-20",
                            "description": "Administration Linux et Docker.",
                        },
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            rep2 = consolidate_data_directory(d_dir)

            unified = json.loads((d_dir / "offres_unifiees.json").read_text(encoding="utf-8"))
            by_id = {o["id"]: o for o in unified}
            self.assertFalse(by_id["ge-100"]["nouvelle"])
            self.assertTrue(by_id["ge-300"]["nouvelle"])
            self.assertEqual(rep2["changements_depuis_precedente"]["nb_nouvelles"], 1)
            self.assertEqual(rep2["changements_depuis_precedente"]["nb_disparues"], 1)
            self.assertEqual(rep2["changements_depuis_precedente"]["disparues"][0]["titre"], "Analyste programmeur Java")

            hist_path = d_dir / "historique-collectes.csv"
            self.assertTrue(hist_path.is_file())
            self.assertTrue(hist_path.read_bytes().startswith(b"\xef\xbb\xbf"))
            with hist_path.open(encoding="utf-8-sig", newline="") as f:
                hist_rows = list(csv.DictReader(f, delimiter=";"))
            self.assertEqual(len(hist_rows), 2)
            self.assertEqual(hist_rows[1]["nouvelles"], "1")
            self.assertEqual(hist_rows[1]["disparues"], "1")

            changes_txt = format_changes_report(d_dir)
            self.assertIn("ge-300", changes_txt)
            self.assertIn("Analyste programmeur Java", changes_txt)

            # --purger --garder-historique conserve historique-collectes.csv
            purge_generated_outputs(d_dir, c_dir, purge_cache=True, keep_history=True)
            self.assertTrue(hist_path.is_file())
            self.assertFalse((d_dir / "offres_unifiees.json").is_file())

            # --purger sans --garder-historique supprime tout
            purge_generated_outputs(d_dir, c_dir, purge_cache=True, keep_history=False)
            self.assertFalse(hist_path.is_file())

            # --purger avec un fichier verrouillé (PermissionError sous Windows, ex. Excel ouvert) ne plante pas
            locked_csv = d_dir / "offres_unifiees.csv"
            locked_csv.write_text("id;titre\n", encoding="utf-8-sig")
            with patch.object(Path, "unlink", side_effect=PermissionError("locked by Excel")):
                removed_locked = purge_generated_outputs(d_dir, c_dir, purge_cache=False, keep_history=True)
            self.assertEqual(removed_locked, [])

    def test_regle_fusion_offre_la_plus_complete_doublons_et_meme_site_distincts(self) -> None:
        # 1. Même poste sur deux sites différents : la 2e offre est plus complète -> elle devient principale
        courte_ge = enrich_offer_metadata(
            JobBankOffer(
                id="ge-111",
                source_id="111",
                url="https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/111",
                titre="Développeur React",
                entreprise="Studio Web Inc.",
                lieu="Québec (QC)",
                source="guichet-emplois",
                source_partenaire="Talent.com",
                description="Courte annonce.",
            )
        )
        riche_tc = enrich_offer_metadata(
            JobBankOffer(
                id="tc-222",
                source_id="222",
                url="https://ca.talent.com/fr/view?id=222",
                titre="Développeur React",
                entreprise="Studio Web",
                lieu="Québec City (QC)",
                source="talent-canada",
                salaire="40 $ / heure",
                modalite="Hybride",
                niveau_etudes="DEC en informatique",
                latitude=46.81,
                longitude=-71.21,
                competences_cles=["React", "TypeScript", "Docker"],
                description="Description détaillée du poste Développeur React avec TypeScript et Docker.",
            )
        )
        # 2. Deux annonces du MÊME site (jobboom) avec des numéros différents -> on garde les deux
        jb_1 = enrich_offer_metadata(
            JobBankOffer(
                id="jb-301",
                source_id="301",
                url="https://www.jobboom.com/fr/offre-emploi/dev_p301",
                titre="Technicien informatique",
                entreprise="Collège ABC",
                lieu="Montréal (QC)",
                source="jobboom",
                description="Poste 1 support technique.",
            )
        )
        jb_2 = enrich_offer_metadata(
            JobBankOffer(
                id="jb-302",
                source_id="302",
                url="https://www.jobboom.com/fr/offre-emploi/dev_p302",
                titre="Technicien informatique",
                entreprise="Collège ABC",
                lieu="Montréal (QC)",
                source="jobboom",
                description="Poste 2 support technique.",
            )
        )

        unified, stats = unify_and_deduplicate_offers([courte_ge, riche_tc, jb_1, jb_2])
        self.assertEqual(stats["doublons_inter_fusionnes"], 1)
        self.assertEqual(len(unified), 3)

        merged_react = next(o for o in unified if o.id == "tc-222")
        self.assertEqual(merged_react.doublons, ["ge-111"])
        self.assertEqual(merged_react.url_partenaire, "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/111")
        self.assertIn("Aussi publié sur : guichet-emplois, ge-111", format_filtered_offers_summary([merged_react]))

        jb_ids = {o.id for o in unified if o.source == "jobboom"}
        self.assertEqual(jb_ids, {"jb-301", "jb-302"})

    def test_compatibilite_format_commun_avec_modele_joboffer_gregory(self) -> None:
        offre = enrich_offer_metadata(
            JobBankOffer(
                id="ge-888",
                source_id="888",
                url="https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/888",
                titre="Stagiaire développeur Python",
                entreprise="Tech Québec",
                lieu="Québec (QC)",
                source="guichet-emplois",
                source_partenaire="",
                date_publication="2026-11-18T12:00:00Z",
                type_poste="",
                modalite="",
                salaire="",
                description="Stage Python et SQL.",
                competences_cles=["Python", "SQL"],
            )
        )
        common = convert_to_common_format_dict(offre)
        self.assertEqual(len(common), 18)
        self.assertIsNone(common["source_partenaire"])
        self.assertEqual(common["type_poste"], "Stage")
        self.assertIsNone(common["modalite"])
        self.assertIsNone(common["salaire"])
        self.assertEqual(common["date_publication"], "2026-11-18")
        self.assertTrue(common["est_stage"])
        self.assertEqual(common["statut_stage"], "confirmed_stage")

        offre_sans_type = JobBankOffer(
            id="jb-889",
            source_id="889",
            url="https://www.jobboom.com/fr/offre-emploi/dev_p889",
            titre="Développeur Python",
            entreprise="Tech Québec",
            lieu="Québec (QC)",
            source="jobboom",
            type_poste="",
            description="Poste Python.",
        )
        common_sans_type = convert_to_common_format_dict(offre_sans_type)
        self.assertIsNone(common_sans_type["type_poste"])

        ok, msg = validate_common_format_records([common, common_sans_type])
        self.assertTrue(ok, msg)

    def test_nettoyer_cache_supprime_disparues_et_expirees(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            d_dir = Path(tmp_dir) / "data"
            c_dir = Path(tmp_dir) / "cache"
            d_dir.mkdir(parents=True, exist_ok=True)
            c_dir.mkdir(parents=True, exist_ok=True)
            now = 1_700_000_000.0

            active_url = "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/100"
            gone_url = "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/200"
            expired_url = "https://www.jobboom.com/fr/offre-emploi/dev_p300"
            search_url = "https://www.guichetemplois.gc.ca/jobsearch/rechercheemplois?fn21=21232&page=1"

            (d_dir / "offres_unifiees.json").write_text(
                json.dumps([{"id": "ge-100", "source": "guichet-emplois", "source_id": "100", "url": active_url}]),
                encoding="utf-8",
            )
            (d_dir / "rapport_collecte.json").write_text(
                json.dumps({"changements_depuis_precedente": {"disparues": [{"url": gone_url}]}}),
                encoding="utf-8",
            )

            _cache_file_for_url(active_url, c_dir).write_text(
                json.dumps({"url": active_url, "fetched_at": now - 60, "content": "ok"}),
                encoding="utf-8",
            )
            _cache_file_for_url(gone_url, c_dir).write_text(
                json.dumps({"url": gone_url, "fetched_at": now - 60, "content": "gone"}),
                encoding="utf-8",
            )
            _cache_file_for_url(expired_url, c_dir).write_text(
                json.dumps({"url": expired_url, "fetched_at": now - 90000, "content": "old"}),
                encoding="utf-8",
            )
            _cache_file_for_url(search_url, c_dir).write_text(
                json.dumps({"url": search_url, "fetched_at": now - 60, "content": "search"}),
                encoding="utf-8",
            )

            stats = clean_cache(cache_dir=c_dir, data_dir=d_dir, ttl_seconds=86400, now=now)
            self.assertEqual(stats["pages_supprimees"], 2)
            self.assertEqual(stats["disparues"], 1)
            self.assertEqual(stats["expirees"], 1)
            self.assertGreater(stats["octets_liberes"], 0)
            self.assertTrue(_cache_file_for_url(active_url, c_dir).exists())
            self.assertTrue(_cache_file_for_url(search_url, c_dir).exists())
            self.assertFalse(_cache_file_for_url(gone_url, c_dir).exists())
            self.assertFalse(_cache_file_for_url(expired_url, c_dir).exists())

    def test_detect_stage_ignores_senior_title_and_internship_boilerplate(self) -> None:
        desc = (
            "Lead cloud infrastructure with Azure and Terraform. "
            "All positions—whether permanent, fixed-term, or internship—are subject to a criminal background check."
        )
        self.assertEqual(detect_stage_status("Senior Azure Cloud & DevOps Developer", desc), "not_indicated")
        off = enrich_offer_metadata(
            JobBankOffer(
                id="tc-999111",
                source_id="999111",
                url="https://ca.talent.com/fr/view?id=999111",
                titre="Senior Azure Cloud & DevOps Developer",
                entreprise="GIRO",
                lieu="Montréal (QC)",
                source="talent-canada",
                statut_stage="confirmed_stage",
                est_stage=True,
                description=desc,
            )
        )
        self.assertEqual(off.statut_stage, "not_indicated")
        self.assertFalse(off.est_stage)
        self.assertEqual(off.niveau_seniorite, "Senior")

    def test_get_cached_or_fetch_retries_transient_timeout_and_5xx(self) -> None:
        import requests

        with tempfile.TemporaryDirectory() as tmp_dir:
            c_dir = Path(tmp_dir)
            ok_resp = MagicMock(text="<html>ok</html>", status_code=200)
            ok_resp.raise_for_status = MagicMock()
            srv_err_resp = MagicMock(status_code=503, headers={})
            session = MagicMock()
            session.get.side_effect = [requests.Timeout("slow"), srv_err_resp, ok_resp]

            with patch("poc_guichet_cnp_v2.time.sleep"):
                html_out, from_cache = get_cached_or_fetch(
                    session,
                    "https://www.guichetemplois.gc.ca/jobsearch/rechercheemplois?fprov=QC",
                    cache_dir=c_dir,
                    use_cache=False,
                )
            self.assertFalse(from_cache)
            self.assertEqual(html_out, "<html>ok</html>")
            self.assertEqual(session.get.call_count, 3)

    def test_get_cached_or_fetch_stops_immediately_on_403_and_429(self) -> None:
        from cache_http import AccessBlockedError

        with tempfile.TemporaryDirectory() as tmp_dir:
            c_dir = Path(tmp_dir)
            for code in (401, 403, 429):
                blocked_resp = MagicMock(status_code=code, headers={"Retry-After": "120"})
                session = MagicMock()
                session.get.return_value = blocked_resp
                with patch("poc_guichet_cnp_v2.time.sleep"):
                    with self.assertRaises(AccessBlockedError) as ctx:
                        get_cached_or_fetch(
                            session,
                            f"https://example.com/blocked-{code}",
                            cache_dir=c_dir,
                            delay=0.0,
                            use_cache=False,
                            max_retries=3,
                        )
                self.assertEqual(ctx.exception.status_code, code)
                self.assertEqual(session.get.call_count, 1)

    def test_vue_web_endpoints_offline(self) -> None:
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        from vue_web import create_web_handler

        with tempfile.TemporaryDirectory() as tmp_dir:
            d_dir = Path(tmp_dir) / "data"
            c_dir = Path(tmp_dir) / "cache"
            d_dir.mkdir(parents=True, exist_ok=True)
            c_dir.mkdir(parents=True, exist_ok=True)

            (d_dir / "offres_guichet_emplois.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "ge-501",
                            "source_id": "501",
                            "url": "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/501",
                            "titre": "Stagiaire développeur Python",
                            "entreprise": "Tech Québec",
                            "lieu": "Québec (QC)",
                            "date_publication": "2026-11-20",
                            "description": "Stage en développement Python, FastAPI et SQL.",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            consolidate_data_directory(d_dir)

            handler = create_web_handler(data_dir=d_dir, cache_dir=c_dir, project_dir=Path(__file__).parent)
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{port}"
                html_page = urllib.request.urlopen(f"{base}/").read().decode("utf-8")
                self.assertIn("Jobs-Insights", html_page)
                import re as _re
                m_csrf = _re.search(r'<meta name="csrf-token" content="([^"]+)"', html_page)
                self.assertIsNotNone(m_csrf)
                csrf_token = m_csrf.group(1)

                ov = json.loads(urllib.request.urlopen(f"{base}/api/overview").read().decode("utf-8"))
                self.assertEqual(ov["offers_count"], 1)

                off_res = json.loads(urllib.request.urlopen(f"{base}/api/offers?q=Python").read().decode("utf-8"))
                self.assertEqual(off_res["total_matching"], 1)

                req_cv = urllib.request.Request(
                    f"{base}/api/cv-match",
                    data=json.dumps({"cv_text": "Étudiant DEC informatique Python FastAPI SQL", "top_n": 3}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf_token},
                    method="POST",
                )
                cv_res = json.loads(urllib.request.urlopen(req_cv).read().decode("utf-8"))
                self.assertEqual(len(cv_res["matches"]), 1)

                req_let = urllib.request.Request(
                    f"{base}/api/letter-audit",
                    data=json.dumps({"letter_text": "Madame, Monsieur, Tech Québec Python FastAPI.", "offer_id": "ge-501"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf_token},
                    method="POST",
                )
                let_res = json.loads(urllib.request.urlopen(req_let).read().decode("utf-8"))
                self.assertTrue(let_res["audit"]["mentionne_employeur"])

                req_cons = urllib.request.Request(
                    f"{base}/api/consolidate",
                    data=b"{}",
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf_token},
                    method="POST",
                )
                cons_res = json.loads(urllib.request.urlopen(req_cons).read().decode("utf-8"))
                self.assertTrue(cons_res["ok"])
            finally:
                server.shutdown()
                server.server_close()

    def test_cli_verifier_runs_after_format_commun_and_html(self) -> None:
        import poc_guichet_cnp_v2

        with tempfile.TemporaryDirectory() as tmp:
            d_dir = Path(tmp) / "data"
            d_dir.mkdir(parents=True, exist_ok=True)
            (d_dir / "offres_guichet_emplois.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "ge-901",
                            "source_id": "901",
                            "source": "guichet-emplois",
                            "url": "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/901",
                            "titre": "Développeur Python",
                            "entreprise": "Tech Québec",
                            "lieu": "Québec (QC)",
                            "date_publication": "2026-11-25",
                            "description": "Développement Python et SQL.",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            observed: dict[str, bool] = {}

            def _fake_verify(data_dir: Path):
                observed["common_exists"] = (data_dir / "offres_format_commun.json").is_file()
                observed["html_exists"] = (data_dir / "portail_ti_jobtailor.html").is_file()
                return [(True, "Format commun présent")], True

            with (
                patch.object(poc_guichet_cnp_v2, "DATA_DIR", d_dir),
                patch.object(poc_guichet_cnp_v2, "CACHE_DIR", Path(tmp) / "cache"),
                patch.object(poc_guichet_cnp_v2, "verify_generated_dataset", side_effect=_fake_verify),
                patch("sys.argv", ["poc_guichet_cnp_v2.py", "--consolider-data", "--format-commun", "--html", "--verifier"]),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    poc_guichet_cnp_v2.main()
                self.assertEqual(ctx.exception.code, 0)

            self.assertTrue(observed.get("common_exists"))
            self.assertTrue(observed.get("html_exists"))

    def test_zero_invented_skills_and_rejects_workada_video_noise(self) -> None:
        from enrichissement import is_ti_coherent_title

        # L'annonce Workada « Remote Video Specialist » ne doit ni passer en TI ni recevoir SQL/Windows Server
        self.assertIsNone(
            classify_cnp_2021(
                title="Remote Video Specialist (Premiere Pro, After Effects, Vidyard)",
                description="Intitulé employeur : Remote Video Specialist. Emplacement : Québec.",
                cnp_title="analyste en technologie de l'information",
                competences=[],
                source="guichet-emplois",
            )
        )
        self.assertFalse(is_ti_coherent_title("Remote Video Specialist (Premiere Pro, After Effects)"))

        # Une vraie offre TI sans techno explicite garde competences_cles == [] (aucune compétence inventée)
        ti_no_skills = enrich_offer_metadata(
            JobBankOffer(
                id="ge-701",
                source_id="701",
                url="https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/701",
                titre="Analyste en informatique",
                entreprise="Organisme public",
                lieu="Québec (QC)",
                source="guichet-emplois",
                date_publication="2026-12-10",
                description="DEC en informatique requis pour accompagner la gouvernance TI et documenter les processus métiers.",
            )
        )
        self.assertEqual(ti_no_skills.competences_cles, [])
        self.assertEqual(ti_no_skills.code_cnp, "21222")
        self.assertTrue(ti_no_skills.description_complete)

    def test_clean_broken_punctuation_and_description_completeness(self) -> None:
        from enrichissement import _clean_text, count_broken_punctuation, has_full_description

        repaired = _clean_text("Architecture d?entreprise :? Conception\ufffd — Es-tu intéressé(e) ? Contacte-nous.")
        self.assertEqual(repaired, "Architecture d’entreprise : Conception — Es-tu intéressé(e) ? Contacte-nous.")
        self.assertEqual(count_broken_punctuation(repaired), 0)

        from assistant_et_interface import extract_text_from_pdf_bytes
        fake_page = MagicMock()
        fake_page.extract_text.return_value = "Étudiant DEC informatique Python SQL"
        fake_reader = MagicMock()
        fake_reader.pages = [fake_page]
        with patch("pypdf.PdfReader", return_value=fake_reader):
            pdf_txt = extract_text_from_pdf_bytes(b"%PDF-1.4 sample")
        self.assertIn("Python SQL", pdf_txt)

        fallback_txt = "Intitulé employeur : Développeur Python. Caractéristiques de l'offre (Talent.com) : Temps plein."
        self.assertFalse(has_full_description(fallback_txt))
        self.assertTrue(has_full_description("Description complète du poste de développeur Python et PostgreSQL avec missions détaillées au sein de l'équipe."))

    def test_collapse_multicity_partner_stubs_keeps_full_descriptions(self) -> None:
        from pipeline import collapse_multicity_partner_stubs

        stub_qc = enrich_offer_metadata(
            JobBankOffer(
                id="ge-1001",
                source_id="1001",
                url="https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/1001",
                titre="développeur/développeuse de logiciels",
                titre_employeur="Remote Software Developer (GitHub)",
                entreprise="Workada",
                lieu="Québec (QC)",
                source="guichet-emplois",
                source_partenaire="Talent.com",
                description="Intitulé employeur : Remote Software Developer (GitHub). Caractéristiques de l'offre (Talent.com) : Temps plein.",
            )
        )
        stub_mtl = enrich_offer_metadata(
            JobBankOffer(
                id="ge-1002",
                source_id="1002",
                url="https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/1002",
                titre="développeur/développeuse de logiciels",
                titre_employeur="Remote Software Developer (GitHub)",
                entreprise="Workada",
                lieu="Montréal (QC)",
                source="guichet-emplois",
                source_partenaire="Talent.com",
                description="Intitulé employeur : Remote Software Developer (GitHub). Caractéristiques de l'offre (Talent.com) : Temps plein.",
            )
        )
        direct_full = enrich_offer_metadata(
            JobBankOffer(
                id="ge-1003",
                source_id="1003",
                url="https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/1003",
                titre="Programmeur Python",
                entreprise="Ezo Inc.",
                lieu="Québec (QC)",
                source="guichet-emplois",
                source_partenaire="Guichet-Emplois",
                description="Poste permanent au sein de notre équipe de développement Python, FastAPI, Docker et PostgreSQL pour nos projets clients.",
            )
        )
        kept, collapsed = collapse_multicity_partner_stubs([stub_qc, stub_mtl, direct_full])
        self.assertEqual(collapsed, 1)
        self.assertEqual(len(kept), 2)
        self.assertIn("ge-1002", kept[0].doublons)

    def test_tailored_cv_plan_and_cover_letter_zero_invention(self) -> None:
        cv_text = (
            "Amine Diallo\n"
            "Étudiant au DEC en Techniques de l'informatique — Collège O'Sullivan de Québec\n"
            "Recherche un stage d'hiver en développement logiciel.\n"
            "- Projet académique : Conception d'une API REST avec Python, FastAPI et PostgreSQL.\n"
            "- Compétences : Python, FastAPI, PostgreSQL, Git, Docker, Linux, Français, Anglais.\n"
        )
        offer = enrich_offer_metadata(
            JobBankOffer(
                id="ge-555",
                source_id="555",
                url="https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/555",
                titre="Stagiaire développeur backend",
                entreprise="Tech Boréal",
                lieu="Québec (QC)",
                source="guichet-emplois",
                est_stage=True,
                statut_stage="confirmed_stage",
                description=(
                    "Missions : Développer des API REST en Python et FastAPI ; gérer la base PostgreSQL ; "
                    "conteneuriser avec Docker et déployer sur Kubernetes et Terraform."
                ),
            )
        )
        profile = build_candidate_profile_from_text(cv_text)
        plan = build_tailored_cv_plan(profile, offer)
        self.assertIn("Python", plan.competences_a_remonter)
        self.assertIn("Kubernetes", plan.competences_manquantes_honnetes)
        self.assertNotIn("Kubernetes", plan.competences_a_remonter)
        self.assertIn("# Plan d'adaptation CV", plan.cv_adapte_markdown)

        gen_letter = generate_tailored_cover_letter(cv_text, offer)
        self.assertEqual(gen_letter.mode, "generated")
        self.assertIn("Tech Boréal", gen_letter.lettre_texte)
        self.assertIn("Amine Diallo", gen_letter.lettre_texte)
        self.assertIn("Python", gen_letter.lettre_texte)
        # Les technos absentes du CV ne sont pas revendiquées dans la lettre générée
        self.assertNotIn("Kubernetes", gen_letter.lettre_texte)
        self.assertNotIn("Terraform", gen_letter.lettre_texte)
        self.assertTrue(any("Kubernetes" in a for a in gen_letter.alertes_honnetete))

        rev_letter = generate_tailored_cover_letter(
            cv_text,
            offer,
            existing_letter_text="Madame, Monsieur, Je postule chez [Nom entreprise] comme développeur.",
        )
        self.assertEqual(rev_letter.mode, "revised")
        self.assertIsNotNone(rev_letter.audit_avant)
        self.assertIn("[Nom entreprise]", rev_letter.audit_avant.zones_a_remplir_oubliees)

    def test_robots_permission_caches_and_reads_crawl_delay(self) -> None:
        from cache_http import check_robots_permission

        session = MagicMock()
        resp = MagicMock()
        resp.status_code = 200
        resp.text = "User-agent: *\nCrawl-delay: 5\nDisallow: /private/\n"
        session.get.return_value = resp
        session._robots_cache = {}

        ok1, d1 = check_robots_permission(session, "https://example.org", "https://example.org/jobs/1", default_delay=2.0)
        ok2, d2 = check_robots_permission(session, "https://example.org", "https://example.org/private/secret", default_delay=2.0)
        self.assertTrue(ok1)
        self.assertEqual(d1, 5.0)
        self.assertFalse(ok2)
        self.assertEqual(d2, 5.0)
        # /robots.txt n'est interrogé qu'une seule fois grâce au cache de session
        self.assertEqual(session.get.call_count, 1)

    def test_vue_web_sorting_accents_doublons_and_tailor_api(self) -> None:
        from http.server import ThreadingHTTPServer
        import threading
        import urllib.error
        import urllib.request
        from pipeline import consolidate_data_directory
        from vue_web import create_web_handler

        with tempfile.TemporaryDirectory() as tmp:
            d_dir = Path(tmp) / "data"
            c_dir = Path(tmp) / "cache"
            d_dir.mkdir(parents=True, exist_ok=True)
            (d_dir / "offres_guichet_emplois.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "ge-10",
                            "source_id": "10",
                            "source": "guichet-emplois",
                            "source_partenaire": "Talent.com",
                            "url": "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/10",
                            "titre": "Développeur Senior Java",
                            "entreprise": "Banque Alpha",
                            "lieu": "Montréal (QC)",
                            "modalite": "Hybride",
                            "date_publication": "2026-12-01",
                            "description": "Développement Java Spring Boot avec 8 ans d'expérience requise.",
                        },
                        {
                            "id": "ge-20",
                            "source_id": "20",
                            "source": "guichet-emplois",
                            "url": "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/20",
                            "titre": "Stagiaire Développeur Python",
                            "entreprise": "Studio Boréal",
                            "lieu": "Québec (QC)",
                            "modalite": "Hybride",
                            "date_publication": "2026-12-02",
                            "description": "Stage étudiant au DEC informatique en Python, FastAPI et SQL à Québec.",
                        },
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            consolidate_data_directory(d_dir)

            handler = create_web_handler(data_dir=d_dir, cache_dir=c_dir, project_dir=Path(__file__).parent)
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{port}"
                import re as _re
                html_page = urllib.request.urlopen(f"{base}/").read().decode("utf-8")
                csrf_token = _re.search(r'<meta name="csrf-token" content="([^"]+)"', html_page).group(1)
                # 1. Recherche insensible aux accents + tri DEC croissant/décroissant
                res_q = json.loads(urllib.request.urlopen(f"{base}/api/offers?q=quebec&sort=dec").read().decode("utf-8"))
                self.assertEqual(res_q["total_matching"], 1)
                self.assertEqual(res_q["offers"][0]["id"], "ge-20")

                # 2. Tri par score DEC en ordre décroissant (ge-20 stage DEC > ge-10 senior)
                res_all = json.loads(urllib.request.urlopen(f"{base}/api/offers?sort=dec").read().decode("utf-8"))
                self.assertEqual([o["id"] for o in res_all["offers"]], ["ge-20", "ge-10"])

                # 3. Filtre doublons=1 ne matche PAS source_partenaire sans fusion réelle
                res_dup = json.loads(urllib.request.urlopen(f"{base}/api/offers?doublons=1").read().decode("utf-8"))
                self.assertEqual(res_dup["total_matching"], 0)

                # 4. Paramètre numérique invalide renvoie HTTP 400
                with self.assertRaises(urllib.error.HTTPError) as http_err:
                    urllib.request.urlopen(f"{base}/api/offers?limit=abc")
                self.assertEqual(http_err.exception.code, 400)

                # 5. Endpoint /api/tailor-application génère CV adapté + lettre personnalisée
                req_tailor = urllib.request.Request(
                    f"{base}/api/tailor-application",
                    data=json.dumps(
                        {
                            "cv_text": "Amine Diallo\nÉtudiant DEC informatique. Compétences : Python, FastAPI, SQL.",
                            "offer_id": "ge-20",
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf_token},
                    method="POST",
                )
                tailor_res = json.loads(urllib.request.urlopen(req_tailor).read().decode("utf-8"))
                self.assertEqual(tailor_res["offer"]["id"], "ge-20")
                self.assertIn("Python", tailor_res["cv_plan"]["competences_a_remonter"])
                self.assertIn("Studio Boréal", tailor_res["tailored_letter"]["lettre_texte"])
                self.assertGreaterEqual(len(tailor_res["match"]["raisons_score"]), 2)
            finally:
                server.shutdown()
                server.server_close()

    def test_vue_web_security_host_origin_csrf_content_type_and_lock(self) -> None:
        from http.server import ThreadingHTTPServer
        import re as _re
        import threading
        import time as _time
        import urllib.error
        import urllib.request
        from vue_web import create_web_handler

        with tempfile.TemporaryDirectory() as tmp:
            d_dir = Path(tmp) / "data"
            c_dir = Path(tmp) / "cache"
            d_dir.mkdir(parents=True, exist_ok=True)
            c_dir.mkdir(parents=True, exist_ok=True)

            handler = create_web_handler(data_dir=d_dir, cache_dir=c_dir, project_dir=Path(__file__).parent)
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{port}"
                html_page = urllib.request.urlopen(f"{base}/").read().decode("utf-8")
                csrf_token = _re.search(r'<meta name="csrf-token" content="([^"]+)"', html_page).group(1)

                # 1. Host externe rejeté (DNS rebinding -> 403)
                req_host = urllib.request.Request(f"{base}/api/overview", headers={"Host": "evil.example:8000"})
                with self.assertRaises(urllib.error.HTTPError) as err_h:
                    urllib.request.urlopen(req_host)
                self.assertEqual(err_h.exception.code, 403)

                # 2. POST sans Content-Type: application/json -> 415
                req_ct = urllib.request.Request(
                    f"{base}/api/clean-cache",
                    data=b"{}",
                    headers={"Content-Type": "text/plain", "X-CSRF-Token": csrf_token},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as err_ct:
                    urllib.request.urlopen(req_ct)
                self.assertEqual(err_ct.exception.code, 415)

                # 3. POST sans jeton CSRF ou mauvais jeton -> 403
                req_nocsrf = urllib.request.Request(
                    f"{base}/api/purge",
                    data=b'{"keep_history": true}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as err_csrf:
                    urllib.request.urlopen(req_nocsrf)
                self.assertEqual(err_csrf.exception.code, 403)

                # 4. Origin externe sur POST -> 403 même avec CSRF valide
                req_orig = urllib.request.Request(
                    f"{base}/api/clean-cache",
                    data=b"{}",
                    headers={
                        "Content-Type": "application/json",
                        "X-CSRF-Token": csrf_token,
                        "Origin": "https://evil.example",
                    },
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as err_orig:
                    urllib.request.urlopen(req_orig)
                self.assertEqual(err_orig.exception.code, 403)

                # 5. Verrou anti-race: /api/purge et /api/consolidate refusés (409) pendant collecte active
                blocker = threading.Event()

                def _slow_collect(**_kwargs: object) -> dict[str, object]:
                    blocker.wait(timeout=2.0)
                    return {"total_offres_unifiees_ti": 0}

                with patch("vue_web.run_autonomous_full_collection", side_effect=_slow_collect):
                    req_start = urllib.request.Request(
                        f"{base}/api/collecte-start",
                        data=b'{"sans_cache": false}',
                        headers={"Content-Type": "application/json", "X-CSRF-Token": csrf_token},
                        method="POST",
                    )
                    st_res = json.loads(urllib.request.urlopen(req_start).read().decode("utf-8"))
                    self.assertTrue(st_res["ok"])
                    _time.sleep(0.05)

                    req_purge = urllib.request.Request(
                        f"{base}/api/purge",
                        data=b'{"keep_history": true}',
                        headers={"Content-Type": "application/json", "X-CSRF-Token": csrf_token},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as err_lock:
                        urllib.request.urlopen(req_purge)
                    self.assertEqual(err_lock.exception.code, 409)

                    blocker.set()
                    _time.sleep(0.1)
            finally:
                server.shutdown()
                server.server_close()

    def test_robots_permission_fail_closed_and_404_fallback(self) -> None:
        import requests
        from cache_http import check_robots_permission

        for status in (403, 500, 503):
            session = MagicMock()
            session._robots_cache = {}
            session.get.return_value = MagicMock(status_code=status, text="")
            ok, _ = check_robots_permission(session, "https://blocked.example", "https://blocked.example/jobs", default_delay=2.0)
            self.assertFalse(ok)

        session_err = MagicMock()
        session_err._robots_cache = {}
        session_err.get.side_effect = requests.Timeout("timeout")
        ok_err, _ = check_robots_permission(session_err, "https://down.example", "https://down.example/jobs", default_delay=2.0)
        self.assertFalse(ok_err)

        session_404 = MagicMock()
        session_404._robots_cache = {}
        session_404.get.return_value = MagicMock(status_code=404, text="")
        ok_404, d_404 = check_robots_permission(session_404, "https://no-robots.example", "https://no-robots.example/jobs", default_delay=2.0)
        self.assertTrue(ok_404)
        self.assertEqual(d_404, 2.0)

    def test_extract_tech_skills_ignores_negations_and_aliases(self) -> None:
        text = (
            "Expérience avec ReactJS, Mongo et réseau Cisco sans fil. "
            "Aucune connaissance de Python requise. Pas besoin de Docker ni de Kubernetes. Go n'est pas requis."
        )
        skills = extract_tech_skills(text)
        self.assertIn("React", skills)
        self.assertIn("MongoDB", skills)
        self.assertIn("Cybersécurité (SIEM / SOC)", skills)
        self.assertNotIn("Python", skills)
        self.assertNotIn("Docker", skills)
        self.assertNotIn("Kubernetes", skills)
        self.assertNotIn("Go", skills)

    def test_cv_honesty_no_fake_dec_intermediaire_and_no_keyword_stuffing_win(self) -> None:
        from assistant_et_interface import match_cv_with_offer

        raw_profile = build_candidate_profile_from_text("Développeur logiciel\nCompétences : Python, FastAPI, PostgreSQL")
        self.assertEqual(raw_profile.niveau_etudes, "Non précisé dans le CV")
        self.assertEqual(raw_profile.niveau_seniorite, "Non précisé dans le CV")

        empty_profile = build_candidate_profile_from_text("Bonjour, je cherche un travail dans un commerce local.")
        self.assertEqual(empty_profile.competences, [])
        self.assertEqual(empty_profile.domaine_principal, "Aucun domaine TI détecté")
        self.assertEqual(empty_profile.niveau_etudes, "Non précisé dans le CV")
        self.assertEqual(empty_profile.niveau_seniorite, "Non précisé dans le CV")

        offer = enrich_offer_metadata(
            JobBankOffer(
                id="ge-888",
                source_id="888",
                url="https://example.com/888",
                titre="Développeur Python Backend",
                entreprise="Randstad Technologies",
                lieu="Québec (QC)",
                source="guichet-emplois",
                competences_cles=["Python", "FastAPI", "PostgreSQL", "Docker", "Git"],
                missions_cles=["Build and maintain backend API services with our engineering team"],
                description="Développement API backend Python FastAPI PostgreSQL Docker Git.",
            )
        )
        offer_no_skills = enrich_offer_metadata(
            JobBankOffer(
                id="ge-889",
                source_id="889",
                url="https://example.com/889",
                titre="Technicien informatique",
                entreprise="Entreprise Test",
                lieu="Québec (QC)",
                competences_cles=[],
                description="Support informatique général.",
            )
        )
        empty_match = match_cv_with_offer(empty_profile, offer_no_skills)
        self.assertLessEqual(empty_match.score_ats, 10)

        keyword_dump_profile = build_candidate_profile_from_text("Python FastAPI PostgreSQL Docker Git")
        real_cv_profile = build_candidate_profile_from_text(
            "Jean Tremblay\nÉtudiant DEC en informatique — Recherche de stage\n"
            "- Projet : Conception d'une API REST complète en Python FastAPI avec PostgreSQL, Docker et Git.\n"
            "- Expérience : Développement de tests unitaires automatisés et déploiement Linux."
        )
        dump_match = match_cv_with_offer(keyword_dump_profile, offer)
        real_match = match_cv_with_offer(real_cv_profile, offer)
        self.assertLessEqual(dump_match.score_ats, 62)
        self.assertGreater(real_match.score_ats, dump_match.score_ats)

        empty_letter = generate_tailored_cover_letter("Bonjour je suis motivé", offer)
        self.assertNotIn("rigoureuse et orientée résultats", empty_letter.lettre_texte)
        self.assertNotIn("Collégial (DEC", empty_letter.lettre_texte)
        self.assertNotIn("développement logiciel, bases de données et infrastructure TI", empty_letter.lettre_texte)
        self.assertNotIn("Build and maintain backend API", empty_letter.lettre_texte)
        self.assertIn("[À compléter", empty_letter.lettre_texte)
        self.assertTrue(any("agence/cabinet de recrutement" in a or "cabinet/agence" in a for a in empty_letter.alertes_honnetete))

    def test_merge_rule_blocks_same_source_and_hub_chaining(self) -> None:
        from pipeline import is_cross_source_duplicate, unify_and_deduplicate_offers

        ge1 = enrich_offer_metadata(
            JobBankOffer(
                id="ge-1",
                source_id="1",
                source="guichet-emplois",
                url="https://www.guichetemplois.gc.ca/offredemploi/1",
                titre="Développeur Python",
                entreprise="Tech Québec",
                ville="Québec",
            )
        )
        ge2 = enrich_offer_metadata(
            JobBankOffer(
                id="ge-2",
                source_id="2",
                source="guichet-emplois",
                source_partenaire="workopolis",
                url="https://www.guichetemplois.gc.ca/offredemploi/2",
                titre="Développeur Python",
                entreprise="Tech Québec",
                ville="Québec",
            )
        )
        self.assertFalse(is_cross_source_duplicate(ge1, ge2))
        ge_res, _ = unify_and_deduplicate_offers([ge1, ge2])
        self.assertEqual(len(ge_res), 2)

        tc1 = enrich_offer_metadata(
            JobBankOffer(
                id="tc-1",
                source_id="1",
                source="talent-canada",
                url="https://ca.talent.com/job/1",
                titre="Développeur Full Stack",
                entreprise="Acme TI",
                ville="Montréal",
                description="Développement Web React Node.js et SQL en équipe agile.",
            )
        )
        ji1 = enrich_offer_metadata(
            JobBankOffer(
                id="ji-1",
                source_id="1",
                source="jobillico",
                url="https://www.jobillico.com/job/1",
                titre="Développeur Full Stack",
                entreprise="Acme TI",
                ville="Montréal",
            )
        )
        ji2 = enrich_offer_metadata(
            JobBankOffer(
                id="ji-2",
                source_id="2",
                source="jobillico",
                url="https://www.jobillico.com/job/2",
                titre="Développeur Full Stack",
                entreprise="Acme TI",
                ville="Montréal",
            )
        )
        hub_res, hub_stats = unify_and_deduplicate_offers([tc1, ji1, ji2])
        self.assertEqual(len(hub_res), 2)
        self.assertEqual(hub_stats["doublons_inter_fusionnes"], 1)

    def test_offline_consolidation_preserves_history_and_failed_sources_not_disappeared(self) -> None:
        from pipeline import compare_with_previous_offers, consolidate_data_directory

        with tempfile.TemporaryDirectory() as tmp:
            d_dir = Path(tmp) / "data"
            d_dir.mkdir(parents=True, exist_ok=True)
            (d_dir / "offres_guichet_emplois.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "ge-100",
                            "source_id": "100",
                            "url": "https://www.guichetemplois.gc.ca/offredemploi/100",
                            "titre": "Développeur Python",
                            "entreprise": "Alpha TI",
                            "lieu": "Québec (QC)",
                            "date_publication": "2026-11-10",
                            "description": "Développement Python.",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            consolidate_data_directory(d_dir, record_history=True)

            # Collecte 2 simulée avec nouvel ajout ge-200 et jb-300
            (d_dir / "offres_guichet_emplois.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "ge-100",
                            "source_id": "100",
                            "url": "https://www.guichetemplois.gc.ca/offredemploi/100",
                            "titre": "Développeur Python",
                            "entreprise": "Alpha TI",
                            "lieu": "Québec (QC)",
                            "date_publication": "2026-11-10",
                            "description": "Développement Python.",
                        },
                        {
                            "id": "ge-200",
                            "source_id": "200",
                            "url": "https://www.guichetemplois.gc.ca/offredemploi/200",
                            "titre": "Analyste cybersécurité",
                            "entreprise": "Secur TI",
                            "lieu": "Québec (QC)",
                            "date_publication": "2026-12-01",
                            "description": "Sécurité réseau.",
                        },
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            consolidate_data_directory(d_dir, record_history=True)

            # Reconsolidation hors ligne (record_history=False) : ne doit NI dupliquer l'historique NI effacer nouvelle=True
            consolidate_data_directory(d_dir, record_history=False)
            unified = json.loads((d_dir / "offres_unifiees.json").read_text(encoding="utf-8"))
            by_id = {o["id"]: o for o in unified}
            self.assertTrue(by_id["ge-200"]["nouvelle"])
            with (d_dir / "historique-collectes.csv").open(encoding="utf-8-sig", newline="") as f:
                hist_rows = list(csv.DictReader(f, delimiter=";"))
            self.assertEqual(len(hist_rows), 2)

            # Simulation d'une panne guichet-emplois (excluded_sources={"guichet-emplois"}) : ge-100/ge-200 absentes mais NON disparues
            diff_err = compare_with_previous_offers(unified, [], excluded_sources={"guichet-emplois"})
            self.assertIsNotNone(diff_err)
            self.assertEqual(diff_err["nb_disparues"], 0)
            self.assertEqual(diff_err["sources_exclues_erreur"], ["guichet-emplois"])

    def test_clean_cache_preserves_valid_rejected_pages_and_counts_corrupt(self) -> None:
        from cache_http import _cache_file_for_url, clean_cache

        with tempfile.TemporaryDirectory() as tmp:
            d_dir = Path(tmp) / "data"
            c_dir = Path(tmp) / "cache"
            d_dir.mkdir(parents=True, exist_ok=True)
            c_dir.mkdir(parents=True, exist_ok=True)
            now = 1_760_000_000.0

            (d_dir / "offres_unifiees.json").write_text("[]", encoding="utf-8")
            gone_url = "https://example.com/disappeared/999"
            kept_rejected_url = "https://www.guichetemplois.gc.ca/rechercheemplois/offredemploi/44444"
            expired_url = "https://example.com/old/111"

            (d_dir / "rapport_collecte.json").write_text(
                json.dumps({"changements_depuis_precedente": {"disparues": [{"url": gone_url}]}}),
                encoding="utf-8",
            )
            _cache_file_for_url(kept_rejected_url, c_dir).write_text(
                json.dumps({"url": kept_rejected_url, "fetched_at": now - 600, "content": "offres hors-TI gardées 24h"}),
                encoding="utf-8",
            )
            _cache_file_for_url(gone_url, c_dir).write_text(
                json.dumps({"url": gone_url, "fetched_at": now - 600, "content": "disparue"}),
                encoding="utf-8",
            )
            _cache_file_for_url(expired_url, c_dir).write_text(
                json.dumps({"url": expired_url, "fetched_at": now - 90000, "content": "expirée"}),
                encoding="utf-8",
            )
            corrupt_path = c_dir / "corrupt_entry.json"
            corrupt_path.write_text("{json invalide", encoding="utf-8")

            st = clean_cache(cache_dir=c_dir, data_dir=d_dir, ttl_seconds=86400, now=now)
            self.assertEqual(st["disparues"], 1)
            self.assertEqual(st["expirees"], 1)
            self.assertEqual(st["corrompues"], 1)
            self.assertEqual(st["pages_supprimees"], 3)
            self.assertTrue(_cache_file_for_url(kept_rejected_url, c_dir).exists())
            self.assertFalse(corrupt_path.exists())

    def test_docx_zip_bomb_streaming_and_pdf_page_limit(self) -> None:
        import io
        from assistant_et_interface import MAX_DOCX_XML_BYTES, extract_text_from_docx_bytes, extract_text_from_pdf_bytes

        # 1. Faux ZIP dépassant MAX_DOCX_XML_BYTES lors de la lecture en flux
        oversized_xml = b"<w:document>" + (b"a" * (MAX_DOCX_XML_BYTES + 1024)) + b"</w:document>"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("word/document.xml", oversized_xml)
        with self.assertRaises(ValueError):
            extract_text_from_docx_bytes(buf.getvalue())

        # 2. PDF > 30 pages rejeté par la limite anti-DoS
        fake_reader = MagicMock()
        fake_reader.pages = [MagicMock() for _ in range(31)]
        with patch("pypdf.PdfReader", return_value=fake_reader):
            with self.assertRaises(ValueError) as ctx_pdf:
                extract_text_from_pdf_bytes(b"%PDF-1.4 mock")
            self.assertIn("30 pages", str(ctx_pdf.exception))

    def test_run_autonomous_collection_circuit_breaks_source_on_429(self) -> None:
        from pipeline import run_autonomous_full_collection

        with tempfile.TemporaryDirectory() as tmp:
            d_dir = Path(tmp) / "data"
            c_dir = Path(tmp) / "cache"
            d_dir.mkdir(parents=True, exist_ok=True)
            c_dir.mkdir(parents=True, exist_ok=True)

            # Ancien snapshot avec une offre Guichet-Emplois existante
            (d_dir / "offres_unifiees.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "ge-700",
                            "source_id": "700",
                            "source": "guichet-emplois",
                            "url": "https://www.guichetemplois.gc.ca/offredemploi/700",
                            "titre": "Développeur Python",
                            "entreprise": "Alpha",
                        }
                    ]
                ),
                encoding="utf-8",
            )

            class _FakeResp:
                def __init__(self, status_code: int, text: str = "", headers: dict | None = None) -> None:
                    self.status_code = status_code
                    self.text = text
                    self.headers = headers or {}

                def raise_for_status(self) -> None:
                    if self.status_code >= 400:
                        import requests
                        raise requests.HTTPError(response=self)

            calls: list[str] = []

            def _fake_get(url: str, timeout: int = 15):
                calls.append(url)
                if url.endswith("/robots.txt"):
                    return _FakeResp(200, "User-agent: *\nAllow: /\nCrawl-delay: 0\n")
                if "guichetemplois.gc.ca" in url:
                    return _FakeResp(429, "Too Many Requests", headers={"Retry-After": "60"})
                return _FakeResp(200, "<html></html>")

            with patch("pipeline.requests.Session.get", side_effect=_fake_get), patch("cache_http.time.sleep"):
                rep = run_autonomous_full_collection(
                    data_dir=d_dir,
                    cache_dir=c_dir,
                    guichet_pages=3,
                    jobboom_pages=1,
                    delay=0.0,
                    use_cache=False,
                )

            ge_info = rep["respect_sources"]["guichet-emplois"]
            self.assertTrue(ge_info["acces_bloque"])
            self.assertEqual(ge_info["statut_blocage"], 429)
            self.assertFalse(ge_info["collecte_reussie"])
            # Arrêt immédiat sur la 1re page 429 : pas d'acharnement ni de retries sur GE
            ge_non_robots = [u for u in calls if "guichetemplois.gc.ca" in u and not u.endswith("/robots.txt")]
            self.assertEqual(len(ge_non_robots), 1)
            # L'offre ge-700 précédente ne doit pas être signalée « disparue » à cause du blocage 429
            ch = rep["changements_depuis_precedente"]
            self.assertEqual(ch["nb_disparues"], 0)
            self.assertIn("guichet-emplois", ch["sources_exclues_erreur"])

    def test_pdf_and_markdown_line_wraps_hyphens_and_plan_honesty(self) -> None:
        from assistant_et_interface import (
            _extract_candidate_header_and_evidence,
            _normalize_cv_document_text,
            read_cv_document,
        )

        # 1. Césures PDF et puces multi-lignes + en-têtes Markdown / tableaux
        raw_wrapped = (
            "# CV — Karim Ouellet\n"
            "---\n"
            "EXPÉRIENCE PROFESSIONNELLE (PAGE 2)\n"
            "| Langages | Python, FastAPI |\n"
            "- Conception et développe-\n"
            "  ment d'une API REST avec Postgre-\n"
            "  SQL et Docker.\n"
        )
        cleaned = _normalize_cv_document_text(raw_wrapped)
        self.assertIn("développement", cleaned)
        self.assertIn("PostgreSQL", cleaned)

        prof = build_candidate_profile_from_text(cleaned)
        self.assertIn("Python", prof.competences)
        self.assertIn("FastAPI", prof.competences)
        self.assertIn("PostgreSQL", prof.competences)
        self.assertEqual(prof.niveau_etudes, "Non précisé dans le CV")

        name, evidence = _extract_candidate_header_and_evidence(raw_wrapped)
        self.assertEqual(name, "Karim Ouellet")
        self.assertEqual(len(evidence), 1)
        self.assertIn("Conception et développement d'une API REST avec PostgreSQL et Docker.", evidence[0])
        self.assertFalse(any("PAGE 2" in ev for ev in evidence))

        # 2. Plan CV ne doit jamais injecter « Non précisé dans le CV »
        offer = enrich_offer_metadata(
            JobBankOffer(
                id="ge-444",
                source_id="444",
                url="https://example.com/444",
                titre="Développeur Backend Python",
                entreprise="Tech Québec",
                lieu="Québec (QC)",
                competences_cles=["Python", "FastAPI", "PostgreSQL"],
            )
        )
        plan = build_tailored_cv_plan(prof, offer)
        self.assertNotIn("Non précisé dans le CV", plan.titre_suggere)
        self.assertNotIn("Non précisé dans le CV", plan.accroche_suggeree)

        # 3. Lecture réelle des PDF et Markdown de cv_exemples_test si présents
        sample_pdf = Path(__file__).parent / "cv_exemples_test" / "01_etudiant_dec_stage_wrap.pdf"
        if sample_pdf.is_file():
            pdf_txt = read_cv_document(sample_pdf)
            self.assertIn("PostgreSQL", pdf_txt)
            self.assertIn("développement", pdf_txt)
            pdf_prof = build_candidate_profile_from_text(pdf_txt)
            self.assertEqual(pdf_prof.niveau_etudes, "Collégial (DEC / AEC)")
            self.assertEqual(pdf_prof.niveau_seniorite, "Étudiant / Stage")
            self.assertIn("PostgreSQL", pdf_prof.competences)

    def test_dec_education_alignment_stage_line_wrap_and_web_extract_only(self) -> None:
        from http.server import ThreadingHTTPServer
        import re as _re
        import threading
        import urllib.request
        from assistant_et_interface import match_cv_with_offer
        from vue_web import create_web_handler

        # 1. « je recherche\nun stage » sur 2 lignes détecte cherche_stage=True
        cv_wrapped = (
            "Nadia Benali\n"
            "DEC en Techniques de l'informatique — je recherche\n"
            "un stage en développement Python / Web.\n"
            "- Projet : API REST Python FastAPI PostgreSQL Docker Git HTML/CSS JavaScript Linux SQL.\n"
        )
        prof = build_candidate_profile_from_text(cv_wrapped)
        self.assertTrue(prof.cherche_stage)
        self.assertEqual(prof.niveau_etudes, "Collégial (DEC / AEC)")

        # 2. Pour une étudiante DEC en stage, une offre DEC/Stage passe devant une offre Baccalauréat Intermédiaire
        dec_offer = enrich_offer_metadata(
            JobBankOffer(
                id="ge-dec",
                source_id="111",
                url="https://example.com/dec",
                titre="Développeur Python Web",
                entreprise="Alpha",
                lieu="Montréal (QC)",
                niveau_etudes="Collégial (DEC)",
                competences_cles=["Python", "FastAPI", "PostgreSQL", "Docker", "Git", "SQL"],
                description="Poste DEC en développement Python FastAPI.",
            )
        )
        bac_offer = enrich_offer_metadata(
            JobBankOffer(
                id="ge-bac",
                source_id="222",
                url="https://example.com/bac",
                titre="Développeur sites Web",
                entreprise="Beta",
                lieu="Montréal (QC)",
                niveau_etudes="Baccalauréat",
                competences_cles=["Python", "FastAPI", "PostgreSQL", "Docker", "Git", "SQL"],
                description="Études: Baccalauréat. ou experience équivalente.",
            )
        )
        m_dec = match_cv_with_offer(prof, dec_offer)
        m_bac = match_cv_with_offer(prof, bac_offer)
        self.assertGreater(m_dec.score_ats, m_bac.score_ats)
        self.assertTrue(any("Baccalauréat" in r for r in m_bac.raisons_score))

        # 3. Web /api/cv-match avec extract_only=True extrait le profil sans lancer le classement
        with tempfile.TemporaryDirectory() as tmp:
            d_dir = Path(tmp) / "data"
            c_dir = Path(tmp) / "cache"
            d_dir.mkdir(parents=True, exist_ok=True)
            c_dir.mkdir(parents=True, exist_ok=True)
            handler = create_web_handler(data_dir=d_dir, cache_dir=c_dir, project_dir=Path(__file__).parent)
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{port}"
                html_page = urllib.request.urlopen(f"{base}/").read().decode("utf-8")
                csrf = _re.search(r'<meta name="csrf-token" content="([^"]+)"', html_page).group(1)
                req = urllib.request.Request(
                    f"{base}/api/cv-match",
                    data=json.dumps({"cv_text": cv_wrapped, "extract_only": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    method="POST",
                )
                res = json.loads(urllib.request.urlopen(req).read().decode("utf-8"))
                self.assertEqual(res["matches"], [])
                self.assertIn("Nadia Benali", res["extracted_cv_text"])
                self.assertTrue(res["profile"]["cherche_stage"])
            finally:
                server.shutdown()
                server.server_close()

    def test_experience_written_numbers_teaching_exclusion_and_mission_noise(self) -> None:
        from enrichissement import (
            classify_cnp_2021,
            extract_experience_and_seniority,
            extract_key_missions,
            is_ti_coherent_title,
            parse_min_experience_years,
        )

        # 1. Nombres d'années écrits en lettres en français et niveaux Technicien N2 / N3
        exp5, sen5 = extract_experience_and_seniority(
            "Technicien en informatique",
            "Exigences : Minimum de cinq (5) années d'expérience pertinente en TI.",
        )
        self.assertEqual(sen5, "Senior")
        self.assertEqual(parse_min_experience_years(exp5), 5.0)

        exp3, sen3 = extract_experience_and_seniority(
            "Technicien informatique",
            "Profil : Minimum de trois ans d'expérience dans un environnement Windows.",
        )
        self.assertEqual(sen3, "Intermédiaire")
        self.assertEqual(parse_min_experience_years(exp3), 3.0)

        _, sen_n2 = extract_experience_and_seniority("Technicien TI (niveau 2)", "Support complexe.")
        self.assertEqual(sen_n2, "Intermédiaire")
        _, sen_n3 = extract_experience_and_seniority("Technicien TI (niveau 3)", "Escalade infrastructure.")
        self.assertEqual(sen_n3, "Senior")

        # 2. En-tête parasite Guichet-Emplois remplacé par la vraie durée « Expérience: 1 an à moins de 2 ans »
        ge_exp, ge_sen = extract_experience_and_seniority(
            "développeur Web full-stack",
            "Tâches : Concevoir le code. Expérience: 1 an à moins de 2 ans.",
            existing_exp="Expérience et spécialisation Systèmes de gestion de contenu",
        )
        self.assertEqual(ge_exp, "1 an à moins de 2 ans")
        self.assertEqual(ge_sen, "Junior / DEC")
        self.assertEqual(parse_min_experience_years(ge_exp), 1.0)

        # 3. Exclusion des postes d'enseignant / formateur hors cible praticien TI
        self.assertFalse(is_ti_coherent_title("Enseignant Programmeur Analyste", "Enseigner Python et Java au collège."))
        self.assertIsNone(classify_cnp_2021("Enseignant Programmeur Analyste", "Enseigner Python et Java."))

        # 4. Filtrage des phrases de présentation RH dans missions_cles
        noisy_desc = (
            "À propos Collège CDI est le plus grand réseau de collèges privés au Canada. "
            "Informations de base Lieu de travail : CHU de Québec. "
            "Études: Baccalauréat. "
            "Vous êtes à la recherche d'un stage en informatique pour l'hiver. "
            "Principales responsabilités : Concevoir et tester des APIs REST sécurisées en Python. "
            "Automatiser les déploiements applicatifs sous Docker et Linux."
        )
        missions = extract_key_missions(noisy_desc)
        self.assertTrue(any("Concevoir et tester des APIs REST" in m for m in missions))
        self.assertFalse(any("À propos" in m or "Informations de base" in m or "Études:" in m for m in missions))

    def test_extract_candidate_location_and_strict_profile_zone_coherence(self) -> None:
        from assistant_et_interface import match_cv_against_offers_detailed
        from enrichissement import extract_candidate_location

        # 1. Localisation extraite de l'en-tête sans confondre la ville d'études plus bas
        cv_student_qc = (
            "Nadia Benali\n"
            "Québec (QC) | nadia@exemple.ca | (418) 555-0119\n"
            "Étudiante finissante au DEC en informatique, je recherche un stage de fin d'études.\n"
            "- Projet synthèse : API REST en Python, FastAPI, PostgreSQL, Docker, Git et SQL.\n"
            "## FORMATION\n"
            "DEC en Techniques de l'informatique — Cégep de Sherbrooke\n"
        )
        city, reg = extract_candidate_location(cv_student_qc)
        self.assertEqual((city, reg), ("Québec", "Capitale-Nationale"))

        # 2. Cohérence stricte étudiant DEC à Québec : garde uniquement le stage local / télétravail
        off_stage_qc = enrich_offer_metadata(
            JobBankOffer(
                id="tc-stage-qc",
                source_id="101",
                source="talent-canada",
                url="https://example.com/101",
                titre="Stagiaire en informatique",
                entreprise="CHU de Québec",
                lieu="Québec (QC)",
                modalite="Sur place",
                est_stage=True,
                statut_stage="confirmed_stage",
                date_publication="2026-12-01",
                description="Stage pratique : assister l'équipe de développement logiciel et configurer les postes.",
            )
        )
        off_2yrs_qc = enrich_offer_metadata(
            JobBankOffer(
                id="ge-2yrs",
                source_id="102",
                source="guichet-emplois",
                url="https://example.com/102",
                titre="Développeur Python",
                entreprise="Boréal",
                lieu="Québec (QC)",
                modalite="Hybride",
                date_publication="2026-12-01",
                competences_cles=["Python", "FastAPI", "PostgreSQL", "Docker", "Git", "SQL"],
                description="Tâches : Développer des services Web. Expérience: 2 ans à moins de 3 ans.",
            )
        )
        off_stage_mtl = enrich_offer_metadata(
            JobBankOffer(
                id="jb-stage-mtl",
                source_id="103",
                source="jobboom",
                url="https://example.com/103",
                titre="Stage développeur Python",
                entreprise="Studio MTL",
                lieu="Montréal (QC)",
                modalite="Sur place",
                est_stage=True,
                statut_stage="confirmed_stage",
                date_publication="2026-12-01",
                competences_cles=["Python", "FastAPI", "Docker"],
                description="Stage sur place à Montréal en développement Python.",
            )
        )

        prof_st, matches_st, diag_st = match_cv_against_offers_detailed(
            cv_student_qc,
            [off_2yrs_qc, off_stage_mtl, off_stage_qc],
            top_n=10,
            strict_eligibility=True,
            zone_mode="auto",
        )
        self.assertEqual(prof_st.annees_experience, 0.0)
        self.assertEqual([m.offer.id for m in matches_st], ["tc-stage-qc"])
        self.assertEqual(diag_st["offres_eligibles_total"], 1)
        self.assertEqual(diag_st["offres_ecartees_total"], 2)

        # 3. Candidat expérimenté (DEC + Baccalauréat, 2 ans d'expérience à Québec) :
        #    diplôme le plus élevé = Baccalauréat, aucun stage étudiant proposé, aucun poste 5 ans / Senior proposé
        cv_inter_qc = (
            "Karim Ouellet\n"
            "Québec, QC | (418) 555-0142 | karim@exemple.ca\n"
            "Développeur backend titulaire d'un Baccalauréat en informatique avec 2 ans d'expérience.\n"
            "- Conception d'APIs REST en Python, FastAPI, PostgreSQL, Docker, Git et SQL.\n"
            "FORMATION : Baccalauréat en informatique (Université Laval) et DEC en informatique.\n"
        )
        off_5yrs_senior = enrich_offer_metadata(
            JobBankOffer(
                id="tc-5yrs",
                source_id="104",
                source="talent-canada",
                url="https://example.com/104",
                titre="Développeur Python Senior",
                entreprise=" Gamma ",
                lieu="Québec (QC)",
                date_publication="2026-12-01",
                competences_cles=["Python", "FastAPI", "PostgreSQL", "Docker"],
                description="Minimum de 5 ans d'expérience en développement Python.",
            )
        )
        prof_k, matches_k, _ = match_cv_against_offers_detailed(
            cv_inter_qc,
            [off_stage_qc, off_5yrs_senior, off_2yrs_qc],
            top_n=10,
            strict_eligibility=True,
            zone_mode="auto",
        )
        self.assertEqual(prof_k.niveau_etudes, "Universitaire (Baccalauréat)")
        self.assertEqual(prof_k.annees_experience, 2.0)
        self.assertEqual([m.offer.id for m in matches_k], ["ge-2yrs"])

    def test_web_cv_match_strict_eligibility_zone_filters_and_diagnostics(self) -> None:
        from dataclasses import asdict
        from http.server import ThreadingHTTPServer
        import re as _re
        import threading
        import urllib.request
        from vue_web import create_web_handler

        off_stage_qc = enrich_offer_metadata(
            JobBankOffer(
                id="tc-stage-qc",
                source_id="201",
                source="talent-canada",
                url="https://example.com/201",
                titre="Stagiaire développeur Python",
                entreprise="CHU Québec",
                lieu="Québec (QC)",
                modalite="Sur place",
                est_stage=True,
                statut_stage="confirmed_stage",
                date_publication="2026-12-05",
                competences_cles=["Python", "SQL"],
                description="Stage en développement Python et SQL à Québec.",
            )
        )
        off_stage_mtl = enrich_offer_metadata(
            JobBankOffer(
                id="jb-stage-mtl",
                source_id="202",
                source="jobboom",
                url="https://example.com/202",
                titre="Stagiaire développeur Python",
                entreprise="Agence MTL",
                lieu="Montréal (QC)",
                modalite="Sur place",
                est_stage=True,
                statut_stage="confirmed_stage",
                date_publication="2026-12-05",
                competences_cles=["Python", "SQL"],
                description="Stage sur place à Montréal en Python et SQL.",
            )
        )
        off_senior_qc = enrich_offer_metadata(
            JobBankOffer(
                id="ge-senior-qc",
                source_id="203",
                source="guichet-emplois",
                url="https://example.com/203",
                titre="Architecte logiciel Python",
                entreprise="Corp QC",
                lieu="Québec (QC)",
                modalite="Hybride",
                date_publication="2026-12-05",
                competences_cles=["Python", "SQL"],
                description="Expérience: 5 ans ou plus en architecture Python.",
            )
        )
        cv_txt = (
            "Nadia Benali — Québec (QC)\n"
            "Étudiante au DEC en informatique, je recherche un stage.\n"
            "- Développement d'une application Python et SQL avec tests automatisés.\n"
        )

        with tempfile.TemporaryDirectory() as tmp:
            d_dir = Path(tmp) / "data"
            c_dir = Path(tmp) / "cache"
            d_dir.mkdir(parents=True, exist_ok=True)
            c_dir.mkdir(parents=True, exist_ok=True)
            (d_dir / "offres_unifiees.json").write_text(
                json.dumps([asdict(off_stage_qc), asdict(off_stage_mtl), asdict(off_senior_qc)], ensure_ascii=False),
                encoding="utf-8",
            )
            handler = create_web_handler(data_dir=d_dir, cache_dir=c_dir, project_dir=Path(__file__).parent)
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{port}"
                html_page = urllib.request.urlopen(f"{base}/").read().decode("utf-8")
                self.assertIn("Nombre max d'offres affichées", html_page)
                csrf = _re.search(r'<meta name="csrf-token" content="([^"]+)"', html_page).group(1)

                # Mode auto strict : seul le stage à Québec est retenu
                req_auto = urllib.request.Request(
                    f"{base}/api/cv-match",
                    data=json.dumps(
                        {"cv_text": cv_txt, "top_n": 10, "zone_mode": "auto", "strict_eligibility": True}
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    method="POST",
                )
                res_auto = json.loads(urllib.request.urlopen(req_auto).read().decode("utf-8"))
                self.assertEqual([m["offer"]["id"] for m in res_auto["matches"]], ["tc-stage-qc"])
                self.assertEqual(res_auto["diagnostics"]["total_offres_analysees"], 3)
                self.assertEqual(res_auto["diagnostics"]["offres_ecartees_total"], 2)

                # Mode sans filtre de zone ("all") : les 2 stages (Québec + Montréal) sont retenus, le Senior reste exclu
                req_all = urllib.request.Request(
                    f"{base}/api/cv-match",
                    data=json.dumps(
                        {"cv_text": cv_txt, "top_n": 10, "zone_mode": "all", "strict_eligibility": True}
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    method="POST",
                )
                res_all = json.loads(urllib.request.urlopen(req_all).read().decode("utf-8"))
                self.assertEqual({m["offer"]["id"] for m in res_all["matches"]}, {"tc-stage-qc", "jb-stage-mtl"})
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()

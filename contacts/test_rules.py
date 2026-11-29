"""The pure rules of the chain (contacts/domains.py, contacts/people.py): the employer's domain, the department
deduced from the ROME code, the ranking of the people found. Cases from the probe of 28/11 (plan, section 8)."""
from django.test import SimpleTestCase

from contacts import domains, people
from onboarding import rome


class RegistrableTests(SimpleTestCase):
    def test_the_registrable_part_of_a_host(self):
        for host, expected in (("recrutement.groupegca.com", "groupegca.com"), ("www.acme.fr", "acme.fr"),
                               ("ACME.FR", "acme.fr"), ("jobs.acme.co.uk", "acme.co.uk"),
                               ("emploi.mairie.gouv.fr", "mairie.gouv.fr"), ("acme.fr.", "acme.fr"),
                               ("localhost", None), ("192.0.2.10", None), ("", None)):
            with self.subTest(host=host):
                self.assertEqual(domains.registrable(host), expected)


class OfferDomainTests(SimpleTestCase):
    def test_the_apply_page_of_the_employer_comes_first(self):
        self.assertEqual(domains.from_urls("https://recrutement.groupegca.com/offre/12",
                                           "https://www.hellowork.com/fr-fr/emplois/1.html"), "groupegca.com")

    def test_then_the_offer_page_when_it_is_the_employer(self):
        self.assertEqual(domains.from_urls("", "https://careers.acme.fr/jobs/1"), "acme.fr")

    def test_job_boards_ats_and_generic_hosts_are_never_the_employer(self):
        for url in ("https://www.welcometothejungle.com/fr/companies/x/jobs/y", "https://jobs.lever.co/acme/1",
                    "https://acme.recruitee.com/o/dev", "https://boards.greenhouse.io/acme/jobs/1",
                    "https://jobs.ashbyhq.com/acme/1", "https://acme.teamtailor.com/jobs/1",
                    "https://candidat.francetravail.fr/offres/1", "https://www.apec.fr/candidat/1",
                    "https://fr.indeed.com/viewjob?jk=1", "https://www.linkedin.com/jobs/view/1",
                    "https://acme.wd3.myworkdayjobs.com/fr/1", "https://join.com/companies/acme/1",
                    "https://www.taleez.com/apply/1", "https://acme.softy.pro/offre/1",
                    "https://editis.gestmax.fr/1", "https://labonnealternance.apprentissage.beta.gouv.fr/1",
                    "https://www.emploi-territorial.fr/offre/1", "https://choisirleservicepublic.gouv.fr/offre/1",
                    "https://docs.google.com/forms/d/1", "https://forms.gle/abc", "http://acme.fr:8080/x",
                    "javascript:alert(1)", "mailto:rh@acme.fr", ""):
            with self.subTest(url=url):
                self.assertIsNone(domains.from_urls(url, ""))

    def test_the_employer_slug_of_an_ats_page(self):
        for url, slug in (("https://payplug.teamtailor.com/jobs/8793564-senior", "payplug"),
                          ("https://acme.recruitee.com/o/dev", "acme"), ("https://acme.wd3.myworkdayjobs.com/fr/1", "acme"),
                          ("https://jobs.lever.co/acme-group/1", "acmegroup"),
                          ("https://boards.greenhouse.io/acme/jobs/1", "acme"), ("https://jobs.ashbyhq.com/acme/1", "acme"),
                          ("https://apply.workable.com/acme/j/1", "acme"),
                          ("https://www.welcometothejungle.com/fr/companies/acme/jobs/y", "acme"),
                          ("https://join.com/companies/acme/1", "acme"), ("https://www.taleez.com/apply/1", ""),
                          ("https://careers.teamtailor.com/jobs/1", ""), ("https://www.teamtailor.com/", ""),
                          ("https://acme.fr/jobs/1", ""), ("https://evilteamtailor.com/x", ""), ("", ""),
                          ("javascript:alert(1)", "")):
            with self.subTest(url=url):
                self.assertEqual(domains.ats_slug(url), slug)
        self.assertEqual(domains.ats_slug("https://www.hellowork.com/1", "https://acme.teamtailor.com/1"), "acme")

    def test_the_list_covers_the_ats_of_the_collection(self):
        # Every platform of jobs/data/ats-france.txt hosts offers of many employers.
        from django.conf import settings
        platforms = {line.split(":", 1)[0] for line in
                     (settings.BASE_DIR / "jobs" / "data" / "ats-france.txt").read_text().splitlines() if line}
        for platform in platforms:
            with self.subTest(platform=platform):
                self.assertTrue(any(platform in board for board in domains.NOT_EMPLOYERS), platform)


class HunterChoiceTests(SimpleTestCase):
    def rows(self, *entries):
        return [{"domain": domain, "company_name": name, "email_count": count} for domain, name, count in entries]

    def test_fold_drops_accents_case_spaces_groupe_and_france(self):
        self.assertEqual(domains.fold("Groupe GCA"), "gca")
        self.assertEqual(domains.fold("Accor France"), "accor")
        self.assertEqual(domains.fold("Crédit Mutuel Alliance Fédérale"), "creditmutuelalliancefederale")
        self.assertEqual(domains.fold("Unis-Cité"), "uniscite")

    def test_a_name_that_matches_wins_fr_first_then_the_most_addresses(self):
        rows = self.rows(("soprema.com", "SOPREMA", 900), ("soprema.fr", "Soprema", 40),
                         ("soprema-ca.com", "Soprema Canada", 2000))
        self.assertEqual(domains.choose("Soprema", rows).domain, "soprema.fr")
        rows = self.rows(("accor.com", "Accor", 5000), ("accorhotels.com", "AccorHotels", 300))
        self.assertEqual(domains.choose("Accor", rows).domain, "accor.com")

    def test_a_foreign_domain_goes_when_a_fr_com_or_eu_exists(self):
        rows = self.rows(("ensam-casa.ma", "ENSAM Casablanca", 300), ("ensam.eu", "ENSAM", 100))
        self.assertEqual(domains.choose("ENSAM", rows).domain, "ensam.eu")

    def test_a_name_that_does_not_match_is_dropped(self):
        rows = self.rows(("orchestre-creditmutuel.fr", "Orchestre du Crédit Mutuel", 10),
                         ("creditmutuel.fr", "Crédit Mutuel", 3000))
        self.assertEqual(domains.choose("Crédit Mutuel Alliance Fédérale", rows).domain, "creditmutuel.fr")
        self.assertIsNone(domains.choose("Crédit Mutuel Alliance Fédérale", rows[:1]))

    def test_a_short_name_must_match_whole(self):
        # orf.at for « Orf Conseil », unis.fr for « Unis-Cité » (probe of 28/11).
        self.assertIsNone(domains.choose("Orf Conseil", self.rows(("orf.at", "ORF", 900))))
        self.assertIsNone(domains.choose("Unis-Cité", self.rows(("unis.fr", "UNIS", 50))))
        self.assertEqual(domains.choose("Groupe GCA", self.rows(("groupegca.com", "GCA", 30))).domain,
                         "groupegca.com")

    def test_a_small_count_of_addresses_reads_as_a_small_structure(self):
        self.assertTrue(domains.choose("Atelier Lumière",
                                       self.rows(("atelier-lumiere.fr", "Atelier Lumière", 4))).small)
        self.assertFalse(domains.choose("Accor", self.rows(("accor.com", "Accor", 5000))).small)

    def test_a_fr_domain_with_almost_no_address_does_not_beat_the_real_one(self):
        # PayPlug, essai d'Alexis du 29/11 : payplug.fr (2 adresses) passait devant payplug.com (151), où crawl4ai
        # trouve l'équipe marketing ; il ne connaît personne sur payplug.fr.
        rows = self.rows(("payplug.com", "Payplug", 151), ("payplug.uk", "Payplug", 0), ("payplug.fr", "PayPlug", 2),
                         ("payplug.co.kr", "PAYPLUG", 1))
        found = domains.choose("PAYPLUG", rows)
        self.assertEqual(found.domain, "payplug.com")
        self.assertFalse(found.small)  # the size is the employer's, not that of the domain kept

    def test_ranked_gives_every_candidate_best_first(self):
        rows = self.rows(("payplug.com", "Payplug", 151), ("payplug.fr", "PayPlug", 2), ("autre.fr", "Autre", 9))
        self.assertEqual([found.domain for found in domains.ranked("PAYPLUG", rows)], ["payplug.com", "payplug.fr"])
        self.assertEqual(domains.ranked("PAYPLUG", []), [])

    def test_the_slug_of_the_ats_breaks_ties(self):
        rows = self.rows(("alain-ellouz-paris.com", "Alain Ellouz Paris", 0),
                         ("alain-ellouz-paris.fr", "Alain Ellouz Paris", 0))
        self.assertEqual(domains.choose("Alain Ellouz Paris", rows).domain, "alain-ellouz-paris.fr")
        self.assertEqual(domains.choose("Alain Ellouz Paris", rows, slug="alainellouzparis").domain,
                         "alain-ellouz-paris.fr")
        rows = self.rows(("acme-group.com", "Acme", 40), ("acme.fr", "Acme", 30))
        self.assertEqual(domains.choose("Acme", rows, slug="acmegroup").domain, "acme-group.com")

    def test_rows_of_the_wrong_shape_are_skipped(self):
        rows = [{"domain": 12}, "x", {"domain": "acme.fr"}, {"domain": "a b.fr", "company_name": "Acme"},
                {"domain": "acme.fr", "company_name": "Acme", "email_count": "many"}]
        self.assertEqual(domains.choose("Acme", rows).domain, "acme.fr")
        self.assertIsNone(domains.choose("Acme", None))


class SameEmployerTests(SimpleTestCase):
    def test_a_mailbox_domain_that_carries_the_employer_name(self):
        # Alain Ellouz, essai d'Alexis du 29/11 : anymailfinder trouve le fondateur sur atelieralainellouz.com quand
        # hunter donne alain-ellouz-paris.fr.
        for employer, host in (("Alain Ellouz Paris", "atelieralainellouz.com"), ("PAYPLUG", "payplug.com"),
                               ("Crédit Mutuel Alliance Fédérale", "creditmutuel.fr"),
                               ("Groupe Soprema", "mail.soprema.fr"), ("Soprema", "groupe-soprema.com"),
                               ("Boulanger", "boulanger.com")):
            with self.subTest(employer=employer):
                self.assertTrue(domains.same_employer(employer, host))

    def test_anything_else_is_not(self):
        for employer, host in (("Alain Ellouz Paris", "alainmilliat.com"), ("Alain Ellouz Paris", "paris.fr"),
                               ("Crédit Mutuel Alliance Fédérale", "alliance.fr"), ("PAYPLUG", "gmail.com"),
                               ("Orf Conseil", "orf.at"), ("Groupe Paris", "paris.fr"), ("", "acme.fr"),
                               # cases of the review of 29/11: a word inside another name is not the employer
                               ("Boulanger", "boulangerie-dupont.fr"), ("Orange", "orangerie.fr"),
                               ("Total", "total-immobilier.fr"), ("Mairie de Lyon", "mairie-paris.fr"),
                               ("Mairie de Paris", "mairie-lyon.fr"), ("Ville de Paris", "villeneuve-sur-lot.fr"),
                               ("Pro Sport", "prosport-escroc.com"), ("Alain Ellouz", "alainellouz-escroc.com"),
                               ("Acme", ""), ("Acme", "acme.fr.evil.example"), ("Acme", "192.0.2.1")):
            with self.subTest(employer=employer, host=host):
                self.assertFalse(domains.same_employer(employer, host))


class DepartmentTests(SimpleTestCase):
    def test_every_rome_domain_has_a_department(self):
        for code, _ in rome.PROFESSIONAL_DOMAINS:
            with self.subTest(code=code):
                self.assertIn(people.department(code + "01"), people.CATEGORIES)

    def test_some_codes(self):
        for code, expected in (("M1805", "it"), ("M1503", "hr"), ("M1705", "marketing"), ("D1402", "sales"),
                               ("N1103", "logistics"), ("M1203", "finance"), ("M1101", "buyer"),
                               ("H1206", "engineering"), ("J1501", "operations"), ("", "operations"),
                               ("Z9999", "operations")):
            with self.subTest(code=code):
                self.assertEqual(people.department(code), expected)

    def test_the_categories_are_those_anymailfinder_knows(self):
        self.assertEqual(set(people.CATEGORIES), {"ceo", "engineering", "finance", "hr", "it", "logistics",
                                                  "marketing", "operations", "buyer", "sales"})


class RankingTests(SimpleTestCase):
    def person(self, title, country="FR", department=""):
        return {"title": title, "location": {"country_code": country}, "insight": {"department": department}}

    def test_hr_then_the_manager_of_the_trade_then_the_head(self):
        found = [self.person("Président"), self.person("Chirurgien"), self.person("Responsable marketing"),
                 self.person("Chargée de recrutement"), self.person("Technicien de maintenance")]
        ranked = people.rank(found, "marketing", "Chef de projet marketing digital")
        self.assertEqual([(row["title"], reason) for row, reason in ranked],
                         [("Chargée de recrutement", people.HR), ("Responsable marketing", people.TRADE),
                          ("Président", people.HEAD)])

    def test_signals_in_french_and_english(self):
        for title, reason in (("DRH", people.HR), ("Talent Acquisition Manager", people.HR),
                              ("Head of People", people.HR), ("Directrice des ressources humaines", people.HR),
                              ("Engineering Manager", people.TRADE), ("CEO & co-founder", people.HEAD),
                              ("Gérante", people.HEAD), ("Directeur général", people.HEAD),
                              ("Directeur informatique", people.TRADE)):
            with self.subTest(title=title):
                ranked = people.rank([self.person(title)], "it" if "informatique" in title or "Engineering"
                                     in title else "engineering", "Développeur")
                self.assertEqual(ranked[0][1], reason)

    def test_a_manager_of_another_trade_has_no_signal(self):
        self.assertEqual(people.rank([self.person("Responsable logistique")], "marketing", "Chargé de marketing"),
                         [])

    def test_a_word_of_the_offer_title_makes_the_trade(self):
        ranked = people.rank([self.person("Responsable de la boulangerie")], "operations", "Boulanger pâtissier")
        self.assertEqual(ranked, [])  # « boulanger » is not « boulangerie »: whole words only
        ranked = people.rank([self.person("Chef pâtissier")], "operations", "Pâtissier H/F")
        self.assertEqual(ranked[0][1], people.TRADE)

    def test_france_first_within_a_reason_and_five_at_most(self):
        found = [self.person("Recruteur", "US")] + [self.person(f"Chargé de recrutement {n}") for n in range(6)]
        ranked = people.rank(found, "sales", "Commercial")
        self.assertEqual(len(ranked), 5)
        self.assertEqual(ranked[0][0]["location"]["country_code"], "FR")

    def test_job_title_and_odd_shapes(self):
        found = [{"job_title": "Recruteuse"}, {"title": None}, "x", {"title": ["a"]}, {}]
        self.assertEqual([reason for _, reason in people.rank(found, "sales", "Commercial")], [people.HR])

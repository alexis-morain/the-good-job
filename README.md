# The Good Job

**The day's job offers, already sorted, in your inbox at 7 am.**

The Good Job reads 26 French job sites and the career pages of more than 1,300 employers every night. In the morning
you only get the offers that fit you, each scored out of 10 by Claude with the reason in one sentence. You sort them
with a swipe, and your answers shape the next night's scores. It never applies on your behalf.

[thegoodjob.fr](https://thegoodjob.fr) · [How it works](#how-it-works) · [Use cases](#use-cases) ·
[Self-hosting](docs/self-hosting.md) · [Contributing](CONTRIBUTING.md)

[![License: AGPL-3.0-or-later](https://img.shields.io/badge/license-AGPL--3.0--or--later-191918)](LICENSE)
![Python 3.12](https://img.shields.io/badge/python-3.12-2f6fb5)
![Django 5.2 LTS](https://img.shields.io/badge/django-5.2_LTS-245133)
![Status: beta](https://img.shields.io/badge/status-free_beta-b07a12)

![The Good Job: the home page on a laptop, the sort page on a phone](docs/images/hero.png)

> **En français.** The Good Job est une veille emploi open source pour la France : un questionnaire de quatre
> minutes, puis chaque matin de semaine un mail avec les offres de la nuit qui vous vont, notées sur 10 par Claude
> avec la raison en une phrase. Tous les métiers, aucune offre sponsorisée, aucune candidature envoyée à votre place.
> L'interface et les mails sont en français ; le code et cette page sont en anglais.

## Why

Job boards show everything and sort by date. Alerts match keywords, so a "chargée de médiation" never sees the
"responsable des publics" offer that fits her better, and a nurse who refuses night shifts gets them every day.
Reading 200 offers to find 4 is the real work of a job search, and it is the part a model does well: read an offer
against what one person said they want and refuse, and say why in one line.

The Good Job does that reading, and leaves every decision to the person.

## What a day looks like

**Once, four minutes.** You type the job you are looking for (one to three titles, with suggestions from France
Travail's ROME register), then your hard limits (place, remote work, contracts, minimum pay, keywords), what you
prefer, and in your own words what you want and refuse. A CV is optional. A live counter shows how many recent
offers pass your limits, and Claude ends with "here is what I understood", which you can correct in one sentence.

![The first question: which job are you looking for](docs/images/questionnaire.png)

![The summary: what you exclude, what you prefer, in your words, and what Claude understood](docs/images/summary.png)

**Every night.** The collector fetches new offers. Your hard limits are applied by code: an offer outside them never
reaches Claude. Claude scores the rest for you, in batches that never mix two people.

**Every weekday at 7 am.** One mail, 15 offers at most, those scored 5 and above, best first. Each card has the
score, the reason, the source and a link to the offer on the source site. One button leads to the sort page. There
are no yes/no links in the mail, because corporate antivirus software clicks every link.

<p align="center"><img src="docs/images/mail.png" alt="The morning mail: four offers scored 9, 8, 7 and 5 out of 10, each with its reason" width="560"></p>

**The sort page.** Swipe right for "interested", left for "not for me", or "maybe"; mouse, keyboard and plain
buttons work too, and so does the page without JavaScript. Every Saturday Claude rereads your answers and writes
what it learned, in two or three sentences you can correct or delete. That summary feeds the next scores.

![The sort page, with "what I learned from your choices" above the offer card](docs/images/sort.png)

**When an offer is a yes.** "Mes offres" keeps your offers by answer, with a status and a private note. For a yes,
Claude drafts a short mail and LinkedIn message from the offer and your summary (never your CV), which you copy or
open in your own mail app; The Good Job sends nothing. With your own [treg](https://treg.to) key, "Trouver qui
recrute" looks for the hiring manager or HR contact from the employer's public pages.

![A prepared application message: subject, mail and LinkedIn message, ready to copy](docs/images/message.png)

## Use cases

The people below are fictional; the screens above use the same examples.

### Nora, teacher moving into cultural mediation (Lyon)

Nora types "Chargée de médiation culturelle" and "Responsable des publics", says she is changing careers, limits the
search to 30 km around Lyon, CDI or CDD, and writes "I want to work with the public, not behind a desk".

- Offers in Marseille or on a 3-month contract never reach Claude: code drops them.
- A museum offer half on the floor with school groups scores 9: "You want to work with the public: the job is half
  on the floor."
- Because she is changing careers, the mail may add one "piste à côté" (side track) outside her usual titles, such as
  an education project coordinator in an association.
- After two weeks of swiping, Saturday's summary reads "You mostly pick mediation jobs on a CDI and drop short
  contracts". She keeps it; short contracts now score lower before she sees them.

### Karim, nurse who wants to stop night shifts (Nantes)

Karim types "Infirmier en soins généraux". His limits are Nantes and 40 km around, CDI only. In his own words: "I
want day shifts; I have done nights for six years".

- Night shifts are a preference, not a hard limit, so a night offer at the hospital he likes is still shown, at
  6 out of 10, with the reason: "The CDI and the city fit, but you wrote you prefer day shifts to night shifts."
- He decides. The score never hides an offer that passes his limits; it orders them and says why.

### Léa, freelance developer (remote, day rate)

Léa looks for "Développeuse web" and "Growth hacker" missions, full remote only, at 450 € a day or more, and refuses
"jobs paid on commission only".

- Freelance boards (Free-Work, Codeur, Freelance-informatique) and the career pages of 1,300 employers are read
  every night; an offer with an on-site requirement or a lower stated rate is dropped by code.
- The title keywords are optional strict filters: if she adds "React", only offers whose title contains it are kept.

### Someone who changes their mind

Every answer stays editable in "Ma recherche", and the next night's scores use the new search. "Mes données" shows everything stored, unsubscribes in one click, or deletes the account
and everything linked to it.

## How it works

```mermaid
flowchart LR
    A["26 job sites<br/>+ 1,300 career pages"] -->|04:00 collecte| B["New offers<br/>checked field by field"]
    B -->|notation, phase 1<br/>Claude Haiku| C["Short summary<br/>+ ROME job code per offer"]
    C --> D{"Hard limits<br/>applied by code"}
    D -->|pass| E["Scores out of 10<br/>Claude Sonnet, one person per batch"]
    D -->|fail| X["Never shown"]
    E -->|07:00 envoi| F["Morning mail<br/>scores ≥ 5, 15 max"]
    F --> G["Sort page<br/>yes · maybe · no"]
    G -->|Saturday| H["What I learned<br/>editable summary"]
    H -.-> E
```

```
manage.py collecte      runs the collector (a separate program, see below) and imports new offers
manage.py notation      phase "resumes": one short summary and a ROME code per offer (Claude Haiku 5.5)
                        phase "personnes": scores each person's candidate offers in batches (Claude Sonnet 5.5)
manage.py envoi         sends the morning mail (weekdays)
manage.py synthese_apprise          writes the "what I learned" summary of each person
manage.py relance_onboarding        reminds people who left the questionnaire unfinished
manage.py purge_offres              deletes full texts after 7 days and offers after 45 days
manage.py purge_login_codes         deletes old sign-in codes
manage.py nuit nuit|matin|soir      runs the commands of one time slot, with monitoring
manage.py planificateur             the scheduler: starts `nuit <slot>` when a slot is due
```

- Django 5.2 LTS, Python 3.12, SQLite in WAL mode, gunicorn, whitenoise. Pages are rendered on the server; JavaScript
  only adds the swipe and a few comforts.
- Claude is called through OpenRouter. Output is validated against a JSON schema, and any text Claude writes that the
  site shows again goes through an allowlist that refuses links, domains, mail addresses and phone numbers.
- Every command above has a `--dry-run`, except `planificateur`. `manage.py <command> --help` lists the options.

## What it costs a user

The Good Job bills nothing. Each person connects their own [OpenRouter](https://openrouter.ai) account in one click
(OAuth) and pays the model calls made for them, at OpenRouter's price, with no margin: about $0.05 to sign up, then
$2 a month at most. They set the spending limit themselves on OpenRouter. The site's own key only pays for the work
shared by everyone (the one summary per offer), never for a person.

## What it never does

- Apply on your behalf, or send a message for you.
- Sell a place in the mail: no employer pays to appear.
- Keep your CV. It is read in memory, never written to disk; its text is extracted in an isolated subprocess, contact
  details are removed before Claude sees it, and only the extracted profile (positions, skills, education) is stored.
- Keep you. One click unsubscribes from any mail (link and RFC 8058 header), one more deletes the account and
  everything linked to it, sessions included.
- Write mail addresses, tokens or profile content in the logs: they carry account keys only.

Every score is labelled "Notes générées par IA, la décision vous appartient" (AI-generated scores, the decision is
yours).

## Sources and safeguards

Offers come from 26 French sources: generalist job boards, public sector sites, culture and book trade sites,
freelance boards, and the career pages that employers host on recruiting software (Greenhouse, Lever, Workday,
Teamtailor, Taleez and others). One sheet per source, with what is kept and how to cut it:
[docs/sources/](docs/sources/README.md).

- Kept for each offer: title, employer, place, contract, dates, salary when given, the link to the offer at its
  source, and a short summary written by Claude. The full text is only used for the night's scoring and is deleted
  7 days after collection; the offer itself after 45 days or once it expires.
- Traffic goes back to the source: every card links to the offer's page on the source site, never to a direct
  application link, and shows the source's name and its attribution text when it requires one.
- A source can be cut in one action from the admin ("Couper et supprimer ses offres"). The procedure for a site
  asking to be removed is in [docs/retrait-source.md](docs/retrait-source.md) (in French).
- No recruiter contact field is imported. A name written inside an offer's text leaves with that text, after 7 days
  at most.
- Data from third-party sites is checked field by field at import; an absurd item is dropped, never trusted.

Each site has its own terms of use. If you run your own instance, checking them and answering the sites' requests
is your job, not the authors'.

## Self-hosting

Possible, not supported. You need Docker, an OpenRouter account, a Resend account for mail, and a collector: the
collector, *Francophone Jobs Scraper*, is a separate proprietary program and is not in this repository, so without
it the site runs on an empty offer table. Everything else (the configuration table, the scheduler, backups to an
S3-compatible bucket, deployment) is in [docs/self-hosting.md](docs/self-hosting.md).

```bash
docker compose up -d --build        # migrates the database, then serves on http://localhost:8000
docker compose exec web python manage.py createsuperuser
```

## Status

Free beta, 80 places, at [thegoodjob.fr](https://thegoodjob.fr). The sign-in, the questionnaire, the collection, the
scoring, the sort page, the morning mail, "Mes offres" with prepared messages, the data-protection pages, each
person's OpenRouter key, the scheduler and its monitoring are coded, tested and in production. Next: a beta with
people from varied trades, and making the collector optional for self-hosting.

The repository was called `tri-offres` until November 2026; containers, the database file and scripts keep that name.

## Project layout

| Folder | What is in it |
|---|---|
| `accounts/` | Users, profiles, sign-in by code and link, each person's OpenRouter key |
| `onboarding/` | The questionnaire, ROME job domains, CV reading, Claude's summary, "Ma recherche" |
| `jobs/` | Sources, offers, the collector's import, place and job-code references, purges |
| `matching/` | Scores, the night's scoring, the sort page, the morning mail, "what I learned", prepared messages |
| `contacts/`, `treg/` | "Trouver qui recrute", on each person's own treg key |
| `llm/` | One way to call Claude (`api`, `oauth` for local development, `fake` for tests), schema-checked output |
| `mail/` | Mail templates and the Resend backend |
| `supervision/` | The scheduler, task records, alerts, the admin dashboard |
| `ui/` | The visual system ("The Quiet Page", see [DESIGN.md](DESIGN.md)) and shared templates |
| `e2e/` | End-to-end tests with Playwright and axe-core, at 1440 and 390 px |

## Development

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python manage.py test                       # the test suite, with the fake Claude engine
.venv/bin/python manage.py test e2e.test_onboarding   # end-to-end tests, Playwright and axe-core
DJANGO_DEBUG=1 DATABASE_PATH=/tmp/tri-offres-dev.sqlite3 .venv/bin/python manage.py migrate
DJANGO_DEBUG=1 DATABASE_PATH=/tmp/tri-offres-dev.sqlite3 .venv/bin/python manage.py runserver
```

With `DJANGO_DEBUG=1` and no `RESEND_API_KEY`, the sign-in code is printed in the console. The tests never call
Claude nor the network. The visual system is described in [DESIGN.md](DESIGN.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Contributions need a signed Contributor License Agreement.

## License

The Good Job is free software under the [GNU Affero General Public License v3.0 or later](LICENSE) (`AGPL-3.0-or-later`). If you run a modified
version as a network service, you must offer its source to its users.

Third-party material shipped in this repository keeps its own license:

- axe-core, used by the end-to-end tests only: MPL-2.0 ([details](e2e/vendor/LICENCES.md)).
- `jobs/data/rome-titles.json.gz`: built from the ROME of France Travail, Licence Ouverte; `jobs/data/communes.json.gz`:
  built from the API Découpage administratif (geo.api.gouv.fr), Licence Ouverte Etalab 2.0. Build scripts in
  `scripts/`.

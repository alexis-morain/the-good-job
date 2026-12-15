# Self-hosting The Good Job

Running your own instance is possible but not supported: the authors run one hosted instance (https://thegoodjob.fr)
and answer no support requests for others. Read the whole page before you start.

## What you need

- Docker with Compose.
- **An OpenRouter account** (`CLAUDE_ENGINE=api`, `OPENROUTER_API_KEY`) for the calls that serve no one in
  particular (the offers' pre-pass), at your cost. Every call made for a person (CV extraction, summary, scoring)
  goes out on that person's own OpenRouter key, which they connect by OAuth and which is sealed with
  `OPENROUTER_KEYS_FERNET`. The site never falls back to your key for them. The other engine, `oauth`, runs `claude -p` on a Claude subscription:
  it exists for local development only, and the code refuses to use it for any account outside `DEV_EMAILS`. A
  personal Claude subscription must never serve other people.
- **A Resend account** to send mail (`RESEND_API_KEY`), and a sender address on a domain you control. Without the
  key, mails are printed to the container log.
- **A collector.** This is the main limit today: see the next section.

## The collector is not included

`manage.py collecte` runs an external program, *Francophone Jobs Scraper*, as a subprocess (`jobs/scraper.py`) and
reads the offers it writes in a local folder. That program is proprietary, by the same author, and is not part of
this repository. The `Dockerfile` copies it from `vendor/actor/` at the commit written in `ACTOR_REF`, which
`scripts/fetch_actor.sh` fills from a private clone.

As a consequence, **the image does not build without `vendor/actor/`**, and without a collector no offers come in:
accounts, the questionnaire, scoring and mails work, but on an empty offer table. Making the collector optional is
on the list of things to do before the beta.

## Configuration

Settings are read from environment variables (`config/settings.py`). There is no `.env` loader. With Docker, a
variable reaches the container only if the `environment:` block of `docker-compose.yml` lists it; the block reads
its values from your shell, or from a `.env` file next to it, which Compose uses for interpolation only. Never add
`env_file:` pointing at a file that holds other secrets.

| Variable | Default | What it does |
|---|---|---|
| `DJANGO_SECRET_KEY` | none | Required unless `DJANGO_DEBUG=1`. Signs sessions and unsubscribe links |
| `DJANGO_SECRET_KEY_FALLBACKS` | empty | Old keys, comma-separated, so that old unsubscribe links keep working after a rotation |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated host names |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | empty | Needed behind a proxy that serves HTTPS |
| `SITE_URL` | `http://localhost:8000` | Public address used in mails. The one-click unsubscribe header is only sent with `https://` |
| `DATABASE_PATH` | `/data/tri-offres.sqlite3` in the image | SQLite file |
| `CLAUDE_ENGINE` | empty (no Claude) | `api` for self-hosting; `fake` is used by the tests |
| `OPENROUTER_API_KEY` | none | The site's own OpenRouter key, for the shared calls of the `api` engine (never a person's) |
| `OPENROUTER_KEYS_FERNET` | none | Fernet keys, comma-separated: the first seals the people's OpenRouter keys, all of them open (rotation). **Required** with `CLAUDE_ENGINE=api`. Generate one with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`; lose it and everyone reconnects |
| `RESEND_API_KEY` | none | Without it, mails go to the log |
| `DEFAULT_FROM_EMAIL` | `The Good Job <noreply@example.org>` | Sender of every mail. **Required** when `RESEND_API_KEY` is set and `DJANGO_DEBUG` is off: the site refuses to start without it |
| `MAIL_REPLY_TO` | `contact@example.org` | Reply-to of every mail, and the contact address of the legal pages. Required in the same case |
| `LEGAL_NAME`, `LEGAL_ADDRESS`, `LEGAL_SIRET` | `Nom de l’éditeur`, empty, empty | The publisher on the legal notice; an empty address or SIRET hides its line. `LEGAL_NAME` is required in the same case as the two above |
| `ALERT_EMAIL` | `MAIL_REPLY_TO` | Where the scheduler sends its alerts |
| `HEALTHCHECKS_PING_URL` | empty | healthchecks.io ping URL (a secret); empty means no ping |
| `BETA` | `1` | While `1`, the site says « bêta gratuite » (wording only) |
| `ADMIN_ACCESS_TEAM_DOMAIN`, `ADMIN_ACCESS_AUD` | empty | With an `https://` `SITE_URL`, `/admin` answers 404 unless the request carries a valid Cloudflare Access token for this team and audience. Over `http://` (local use) the guard is off and the admin login of Django applies |
| `HSTS_SECONDS` | empty | Empty means one hour in HTTPS and off in HTTP |
| `SOURCE_CODE_URL` | empty | https URL of the public code, linked from the footer, the home page and the legal notice (AGPL-3.0, section 13); empty hides the links |
| `DEV_EMAILS` | empty | Addresses the `oauth` engine may serve (development only) |
| `BETA_CAPACITY` | `80` | Accounts accepted before new sign-ups go to a waiting list |
| `LOGIN_MAIL_DAILY_CAP` | `60` | Sign-in mails per day for the whole site |
| `CV_DAILY_CAP`, `SUMMARY_DAILY_CAP`, `ON_DEMAND_DAILY_CAP` | `40`, `150`, `40` | Daily caps on Claude calls made from the site |
| `NIGHT_SCORE_CAP`, `PREPASS_NIGHT_CAP` | `2000`, `2000` | Caps on Claude calls per night |
| `TRUST_CF_CONNECTING_IP` | off | Read the client IP from Cloudflare's header; only behind a Cloudflare tunnel |
| `SCRAPER_PROXY_URL` | empty | HTTP proxy the collector goes out by |
| `SCRAPER_PROXY_REQUIRED` | off | If on, `collecte` refuses to run without the proxy |
| `SCRAPER_MAX_RESULTS_PER_SOURCE`, `SCRAPER_MAX_MINUTES_PER_SOURCE`, `SCRAPER_TIMEOUT_S` | `1000`, `30`, `5400` | Collector limits |
| `SCRAPER_VOCAB_MAX_SHARE` | `0.003` | Share of the reference job titles above which a word is left out of the collector's title vocabulary |
| `SCRAPER_VOCAB_TYPED_MAX_SHARE` | `0.01` | The same limit for the words a person typed themselves (their jobs, their required keywords) |

Nothing personal is written in the code: the sender, the reply-to address and the publisher's name come from the
environment, so an instance never writes in someone else's name.

## Running it

```bash
docker compose up -d --build        # migrates the database, then serves on http://localhost:8000
docker compose exec web python manage.py createsuperuser
```

Run management commands with `docker compose exec web python manage.py …` in the running container (or
`docker compose run --rm web python manage.py …`: the entrypoint runs a given command as it is, without migrating).

`docker-compose.yml` is written for local use: it publishes port 8000 directly and does not list
`OPENROUTER_API_KEY` nor `RESEND_API_KEY` (it does pass `CLAUDE_ENGINE` and `OPENROUTER_KEYS_FERNET` from your shell). Add the
keys you use to its `environment:` block for a real instance, and put the site behind an HTTPS proxy. The admin is at
`/admin/`, a health check at `/healthz`.

## Running the night

`docker compose up` starts two services from the same image: `web`, and `scheduler`
(`manage.py planificateur`), which starts `manage.py nuit <slot>` at three times of the day, Paris time:

| Slot | Time | Steps |
|---|---|---|
| `nuit` | 04:00 | `collecte` and `notation` (weekdays), then the purges (offers, sign-in codes, journal, sessions, task records); `synthese_apprise` on Saturdays |
| `matin` | 07:00 | `envoi`, the morning mail (weekdays) |
| `soir` | 18:00 | `relance_onboarding` |

Each pass is recorded (`TaskRun`), pinged to healthchecks.io when `HEALTHCHECKS_PING_URL` is set, and mailed to
`ALERT_EMAIL` when it fails or is killed. The admin shows the figures at `/admin/tableau/`. A slot can be run by hand:
`docker compose exec web python manage.py nuit matin --dry-run`.

The collection may take more than an hour. Back up `/data` (the database, and `/data/scraper`, where the collector
keeps the list of offers it has already seen); `docker/litestream.yml` and [docs/restauration.md](restauration.md)
describe a continuous replica of the database to an S3-compatible bucket.

## Deploying on a server

`scripts/deploy.sh` deploys over SSH to a host that runs its apps with `midclt` (TrueNAS SCALE), from your workstation; every host, path and address
comes from `TRI_DEPLOY_*` variables, and the script keeps the secrets out of the compose file. It is a personal tool
written for that setup: read [deploiement.md](deploiement.md) (in French) before adapting it.


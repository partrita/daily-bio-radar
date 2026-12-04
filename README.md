# Daily Bio Radar

**Fork it, change the keywords, and get a literature + preprint + clinical-trial digest every
morning — for free, on GitHub Actions.**

[![Daily Bio Radar](https://github.com/partrita/daily-bio-radar/actions/workflows/daily-radar.yml/badge.svg)](https://github.com/partrita/daily-bio-radar/actions/workflows/daily-radar.yml)
[![Use this template](https://img.shields.io/badge/Use%20this-template-2ea44f?logo=github)](https://github.com/partrita/daily-bio-radar/generate)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![No API key](https://img.shields.io/badge/API%20keys-none%20required-brightgreen)](#costs-and-privacy)

Built from the lessons of two production bots — [`pubmed-miner`](https://github.com/partrita/pubmed-miner)
(citation-aware literature scoring) and [`clinicaltrial-watch`](https://github.com/partrita/clinicaltrial-watch)
(trial change monitoring) — compressed into one template you can run in five minutes.

- No LLM, no API key, no server. Python + PyYAML only.
- Sources: **PubMed**, **bioRxiv/medRxiv** (via Europe PMC), **ClinicalTrials.gov**.
- Delivery: **GitHub Pages**, **Slack**, **Telegram**, **Discord**.
- State is committed back, so you only see what is new since the last run.
- On a quiet day the previous digest stays online instead of being replaced by an empty page.

---

## See it

**Live page:** <https://partrita.github.io/daily-bio-radar/> — rebuilt every morning by the
workflow below and served from GitHub Pages.

The generated page (`docs/index.html`) looks like this: a dated header, then one section per
source with compact cards — title, venue/authors, and a two-sentence abstract excerpt.

```text
Daily digest · 2026-12-04 06:00 KST
Daily Bio Radar
Antibody & biologics engineering · 5 new items

PUBMED
  High-throughput antibody screening with high-quality factor nanophotonics…
  Science advances · Abdollahramezani S, Omo-Lamai D, Bosman GP

PREPRINT
  Functional characterization of an intracellular single domain antibody…
  biorxiv · Gauthier C, Raynaud P, …

CLINICAL TRIAL
  MagnetisMM-32: A Study to Learn About Elranatamab…
  Recruiting · PHASE3 · Pfizer
```

Slack receives a header plus one section per item; Telegram and Discord receive a compact
Markdown list. All three are optional and independently switchable.

---

## Five-minute setup

1. **Create your copy** — press **Use this template → Create a new repository** (or
   `gh repo create my-radar --template partrita/daily-bio-radar --public`).
2. **Edit `config.yml`** — at minimum, replace the `keywords.include` and
   `sources.*.queries` with your own terms. Commit.
3. **Enable Actions** — *Settings → Actions → General → Workflow permissions*:
   select **Read and write permissions** (the job commits the digest and state).
4. **Enable Pages** — *Settings → Pages → Build and deployment → Source*:
   **GitHub Actions**. The first run publishes `docs/index.html`.
5. **Run it now** — *Actions → Daily Bio Radar → Run workflow*. Check the run log, then open
   `https://<you>.github.io/<repo>/`.

That is it. The cron runs daily at **21:00 UTC (06:00 KST)**.

### Optional notification channels

Add repository secrets (*Settings → Secrets and variables → Actions*) and flip the matching
switch in `config.yml`:

| Channel | Secrets | Config |
| --- | --- | --- |
| Slack | `SLACK_WEBHOOK_URL` | `outputs.slack.enabled: true` |
| Telegram | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | `outputs.telegram.enabled: true` |
| Discord | `DISCORD_WEBHOOK_URL` | `outputs.discord.enabled: true` |

`NCBI_EMAIL` is optional but polite: NCBI gives better rate limits when it can contact you.

---

## Configuration

```yaml
profile: "Antibody & biologics engineering"
lookback_hours: 30          # overlap catches late index updates and timezone drift
max_items_per_source: 8
max_items_total: 20

keywords:
  include: [antibody, nanobody, VHH, bispecific, "affinity maturation"]
  exclude: ["retraction", "correction to"]

sources:
  pubmed:
    enabled: true
    queries: ["antibody design", "nanobody", '"antibody language model"']
  preprints:
    enabled: true
    servers: [biorxiv, medrxiv]
    queries: ["antibody", "nanobody", "bispecific"]
  clinicaltrials:
    enabled: true
    conditions: ["inflammatory bowel disease", "oncology"]
    interventions: ["antibody", "bispecific"]

outputs:
  pages: {enabled: true, path: docs/index.html, title: "Daily Bio Radar"}
  slack: {enabled: false, webhook_env: SLACK_WEBHOOK_URL}
  telegram: {enabled: false, token_env: TELEGRAM_BOT_TOKEN, chat_id_env: TELEGRAM_CHAT_ID}
  discord: {enabled: false, webhook_env: DISCORD_WEBHOOK_URL}

state_path: .radar/state.json
```

### How filtering works

An item is kept when **a keyword appears in the title**, or **two keywords appear in the
abstract/body**. The two-hit rule for body text is deliberate: it stops a paper that mentions
"antibody" once (an ELISA step, a biomarker platform) from filling the digest. `exclude` always
wins. Leave `include` empty to accept everything your queries return.

### Adding a source

Write a `fetch_<name>(config, since, limit) -> list[Item]` function in `src/radar.py`, add it
to `collect()`, and give it a label in `SOURCE_LABELS`. `Item` needs an `id`, `source`, `title`
and `url`; everything else is optional. Keep IDs stable — that is what prevents repeats.

### Optional: LLM summaries

The template intentionally ships without one: it keeps runs free and the output reproducible.
If you want a model-written summary, add a step after `collect()` that replaces
`item.summary` for the top N items using your provider's API and a repository secret. The rest
of the pipeline (state, HTML, channels) needs no changes.

---

## How it works

```mermaid
flowchart LR
    C[config.yml] --> R[src/radar.py]
    S1[(PubMed<br/>E-utilities)] --> R
    S2[(Europe PMC<br/>bioRxiv/medRxiv)] --> R
    S3[(ClinicalTrials.gov<br/>API v2)] --> R
    R --> F{keyword filter<br/>+ state dedupe}
    F --> H[docs/index.html]
    F --> SL[Slack]
    F --> TG[Telegram]
    F --> DC[Discord]
    H --> P[GitHub Pages]
    F --> ST[.radar/state.json]
    ST --> R
```

A run is a single Python process. Every source is wrapped independently: one API being down
produces a warning and the rest of the digest still goes out. The workflow commits
`docs/index.html` and `.radar/state.json`, so the repository itself is the database.

```
daily-bio-radar/
├── config.yml                  # the only file most users edit
├── src/radar.py                # sources, filtering, rendering, notifications
├── tests/test_radar.py         # stdlib unittest, no network
├── requirements.txt            # PyYAML
├── docs/index.html             # generated digest (GitHub Pages root)
├── .radar/state.json           # IDs already sent (created on first run)
└── .github/workflows/daily-radar.yml
```

---

## Local run

```bash
pip install -r requirements.txt
python src/radar.py --config config.yml --dry-run     # print, change nothing
python src/radar.py --config config.yml --no-state    # write docs/, ignore state
python -m unittest discover -s tests                  # 14 tests, no network
```

Useful flags: `--lookback-hours 72`, `--force` (re-send seen items), `--no-state`.

---

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `No new items today` every day | Queries too narrow, or everything is already in state | Widen `include`, run with `--force` once, or delete `.radar/state.json` |
| Workflow fails at *Commit the digest and state* | Workflow permissions are read-only | Settings → Actions → General → **Read and write permissions** |
| Pages URL shows 404 | Pages source is not “GitHub Actions”, or the first deploy has not finished | Settings → Pages → Source: GitHub Actions; re-run the workflow |
| `deploy` job fails with “Pages site not found” | Pages was never enabled | Enable Pages once, then re-run |
| No Slack/Telegram/Discord message | Channel disabled in config, or secret name mismatch | Check `outputs.*.enabled` and the secret names in the table above |
| PubMed returns nothing | NCBI rate limiting or a too-specific query | Add `NCBI_EMAIL`; test the query on pubmed.ncbi.nlm.nih.gov first |
| Private repository | Actions minutes are limited on free plans | Make the repo public, or reduce the schedule to weekly |

---

## Costs and privacy

- **Cost:** public repositories run on the free GitHub Actions allowance. A run takes well
  under a minute; the only dependency is PyYAML.
- **API keys:** none are required. Optional `NCBI_EMAIL` is sent to NCBI only.
- **Data:** the digest and the list of seen IDs live in your repository. If the repository is
  public, so is your reading list — use a private repository if that matters. No analytics,
  no third-party service beyond the four sources and the channels you enable.

## Related

- [`pubmed-miner`](https://github.com/partrita/pubmed-miner) — citation- and journal-weighted
  literature discovery published as an MdBook.
- [`clinicaltrial-watch`](https://github.com/partrita/clinicaltrial-watch) — change monitoring
  for trials you already follow.
- [`antibody-mcp`](https://github.com/partrita/antibody-mcp) — the same sources as MCP tools
  for Claude, Cursor and other agents.

## License

MIT © Kim Taeyun

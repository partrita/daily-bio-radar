#!/usr/bin/env python3
"""Daily Bio Radar — a fork-and-go literature, preprint and clinical-trial digest.

Everything runs in GitHub Actions with nothing but Python and PyYAML:

1. read ``config.yml`` (keywords, sources, delivery channels),
2. query PubMed, bioRxiv/medRxiv (via Europe PMC) and ClinicalTrials.gov,
3. drop items already sent in a previous run (``.radar/state.json``),
4. render a static digest to ``docs/index.html`` for GitHub Pages,
5. optionally post to Slack, Telegram and Discord.

There is no LLM in the default path: the "summary" is a trimmed abstract. That keeps the
template free to run and predictable. Add a summariser later if you want one — see README.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import yaml

KST = timezone(timedelta(hours=9))
USER_AGENT = "daily-bio-radar/1.0 (+https://github.com/partrita/daily-bio-radar)"
SOURCE_LABELS = {
    "pubmed": "PubMed",
    "preprint": "Preprint",
    "clinicaltrials": "Clinical trial",
}
_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


# --------------------------------------------------------------------------- model


@dataclass
class Item:
    id: str
    source: str
    title: str
    url: str
    summary: str = ""
    meta: str = ""
    published: str = ""
    score: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source": self.source,
            "title": self.title,
            "url": self.url,
            "summary": self.summary,
            "meta": self.meta,
            "published": self.published,
            "score": self.score,
        }


# ----------------------------------------------------------------------- utilities


def clean_text(value: Any) -> str:
    """Strip JATS/HTML tags and collapse whitespace."""
    if not value:
        return ""
    text = _TAG.sub(" ", str(value))
    text = html.unescape(text)
    text = _WS.sub(" ", text).strip()
    return re.sub(r"\s+([.,;:!?])", r"\1", text)


def summarize(text: Any, limit: int = 320) -> str:
    """Return the first two sentences, capped at ``limit`` characters."""
    clean = clean_text(text)
    if len(clean) <= limit:
        return clean
    sentences = re.split(r"(?<=[.!?])\s+", clean)
    out = ""
    for sentence in sentences[:2]:
        if len(out) + len(sentence) + 1 > limit:
            break
        out = f"{out} {sentence}".strip()
    if not out:
        out = clean[:limit].rsplit(" ", 1)[0]
    return out.rstrip() + ("…" if len(out) < len(clean) else "")


def keyword_filter(title: str, body: str, include: list[str], exclude: list[str]) -> bool:
    """Keep an item when a keyword is in the title, or two keywords appear in the body.

    The two-hit rule for body text stops papers that mention "antibody" once in passing
    (an ELISA method, a biomarker platform) from filling the digest.
    """
    low_title = title.lower()
    low_all = f"{title} {body}".lower()
    if exclude and any(term.lower() in low_all for term in exclude):
        return False
    if not include:
        return True
    if any(term.lower() in low_title for term in include):
        return True
    return sum(1 for term in include if term.lower() in low_all) >= 2


RETRYABLE_HTTP_CODES = {429, 500, 502, 503, 504}


def get_json(
    url: str,
    params: dict[str, Any] | None = None,
    timeout: int = 30,
    retries: int = 3,
    backoff: float = 1.0,
) -> Any:
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed hosts
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRYABLE_HTTP_CODES or attempt == retries - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == retries - 1:
                raise
        time.sleep(backoff * (2**attempt))
    raise RuntimeError("unreachable")


def merge_config(defaults: dict[str, Any], loaded: dict[str, Any]) -> dict[str, Any]:
    """One-level deep merge so a minimal config.yml stays readable."""
    merged = dict(defaults)
    for key, value in (loaded or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    return merged


DEFAULTS: dict[str, Any] = {
    "profile": "my research radar",
    "lookback_hours": 24,
    "max_items_per_source": 8,
    "max_items_total": 20,
    "keywords": {"include": [], "exclude": []},
    "sources": {
        "pubmed": {"enabled": True, "queries": []},
        "preprints": {"enabled": True, "servers": ["biorxiv", "medrxiv"], "queries": []},
        "clinicaltrials": {"enabled": True, "conditions": [], "interventions": []},
    },
    "outputs": {
        "pages": {"enabled": True, "path": "docs/index.html", "title": "Daily Bio Radar"},
        "slack": {"enabled": False, "webhook_env": "SLACK_WEBHOOK_URL"},
        "telegram": {
            "enabled": False,
            "token_env": "TELEGRAM_BOT_TOKEN",
            "chat_id_env": "TELEGRAM_CHAT_ID",
        },
        "discord": {"enabled": False, "webhook_env": "DISCORD_WEBHOOK_URL"},
    },
    "state_path": ".radar/state.json",
}


def load_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise SystemExit(f"config not found: {path}")
    loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(loaded, dict):
        raise SystemExit(f"{path} must contain a YAML mapping")
    return merge_config(DEFAULTS, loaded)


# ------------------------------------------------------------------------- sources


def fetch_pubmed(cfg: dict[str, Any], since: datetime, limit: int) -> list[Item]:
    queries = cfg["sources"]["pubmed"].get("queries") or []
    include = cfg["keywords"].get("include") or []
    exclude = cfg["keywords"].get("exclude") or []
    terms = queries or include
    if not terms:
        return []
    days = max(1, math.ceil((datetime.now(timezone.utc) - since).total_seconds() / 86400))
    term = f"({' OR '.join(f'({q})' for q in terms)})"
    params: dict[str, Any] = {
        "db": "pubmed",
        "term": term,
        "retmode": "json",
        "retmax": str(limit),
        "sort": "pub_date",
        "datetype": "reldate",
        "reldate": str(days),
        "tool": "daily-bio-radar",
    }
    if email := os.getenv("NCBI_EMAIL"):
        params["email"] = email
    search = get_json("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi", params)
    ids = search.get("esearchresult", {}).get("idlist", [])
    if not ids:
        return []
    summary = get_json(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi",
        {"db": "pubmed", "id": ",".join(ids), "retmode": "json", "tool": "daily-bio-radar"},
    )
    result = summary.get("result", {})
    items = []
    for pmid in ids:
        record = result.get(pmid, {})
        title = clean_text(record.get("title"))
        authors = [a.get("name", "") for a in (record.get("authors") or [])[:3]]
        journal = record.get("fulljournalname") or record.get("source") or "PubMed"
        if not keyword_filter(title, journal, include, exclude):
            continue
        items.append(
            Item(
                id=f"pubmed:{pmid}",
                source="pubmed",
                title=title or "(untitled)",
                url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                meta=f"{journal} · {', '.join(filter(None, authors))}".strip(" ·"),
                published=(record.get("pubdate") or "")[:10],
            )
        )
    return items


def fetch_preprints(cfg: dict[str, Any], since: datetime, limit: int) -> list[Item]:
    pre = cfg["sources"]["preprints"]
    queries = pre.get("queries") or cfg["keywords"].get("include") or []
    include = cfg["keywords"].get("include") or []
    exclude = cfg["keywords"].get("exclude") or []
    servers = {str(server).lower() for server in pre.get("servers", [])}
    if not queries:
        return []
    start = since.date()
    end = date.today()
    topic = " OR ".join(f"({q})" for q in queries)
    query = f"({topic}) AND SRC:PPR AND FIRST_PDATE:[{start} TO {end}]"
    payload = get_json(
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
        {
            "query": query,
            "format": "json",
            "pageSize": str(limit),
            "resultType": "core",
            "sort": "P_PDATE_D desc",
        },
    )
    results = (payload.get("resultList") or {}).get("result", [])
    items = []
    for record in results:
        publisher = clean_text((record.get("bookOrReportDetails") or {}).get("publisher")).lower()
        if servers and publisher and not any(server in publisher for server in servers):
            continue
        title = clean_text(record.get("title"))
        abstract = record.get("abstractText") or ""
        if not keyword_filter(title, clean_text(abstract), include, exclude):
            continue
        doi = (record.get("doi") or "").strip()
        url = f"https://doi.org/{doi}" if doi else "https://europepmc.org/"
        items.append(
            Item(
                id=f"preprint:{doi or record.get('id', title)}",
                source="preprint",
                title=title or "(untitled)",
                url=url,
                summary=summarize(abstract),
                meta=f"{publisher or 'preprint'} · {record.get('authorString', '')[:120]}".strip(" ·"),
                published=str(record.get("firstPublicationDate") or ""),
            )
        )
    return items


def fetch_trials(cfg: dict[str, Any], since: datetime, limit: int) -> list[Item]:
    trials = cfg["sources"]["clinicaltrials"]
    if not trials.get("enabled"):
        return []
    conditions = trials.get("conditions") or []
    interventions = trials.get("interventions") or []
    include = cfg["keywords"].get("include") or []
    exclude = cfg["keywords"].get("exclude") or []
    cutoff = since.date()
    items: list[Item] = []
    for condition in conditions[:5]:
        params: dict[str, Any] = {
            "query.cond": condition,
            "pageSize": str(limit),
            "sort": "LastUpdatePostDate:desc",
            "filter.overallStatus": "RECRUITING,NOT_YET_RECRUITING,ACTIVE_NOT_RECRUITING",
        }
        if interventions:
            params["query.intr"] = " OR ".join(interventions)
        payload = get_json("https://clinicaltrials.gov/api/v2/studies", params)
        for study in payload.get("studies", []) or []:
            protocol = study.get("protocolSection", {})
            identification = protocol.get("identificationModule", {})
            status = protocol.get("statusModule", {})
            updated = (status.get("lastUpdatePostDateStruct") or {}).get("date") or ""
            if updated:
                try:
                    if date.fromisoformat(updated) < cutoff:
                        continue
                except ValueError:
                    pass
            title = clean_text(identification.get("briefTitle"))
            if not keyword_filter(title, condition, include, exclude):
                continue
            nct = identification.get("nctId")
            phase = ", ".join((protocol.get("designModule") or {}).get("phases", []) or [])
            items.append(
                Item(
                    id=f"trial:{nct}",
                    source="clinicaltrials",
                    title=title or "(untitled trial)",
                    url=f"https://clinicaltrials.gov/study/{nct}",
                    summary="",
                    meta=" · ".join(
                        filter(
                            None,
                            [
                                status.get("overallStatus", "").replace("_", " ").title(),
                                phase,
                                (protocol.get("sponsorCollaboratorsModule") or {})
                                .get("leadSponsor", {})
                                .get("name", ""),
                            ],
                        )
                    ),
                    published=updated,
                )
            )
    return items


# -------------------------------------------------------------------------- output


def render_markdown(items: list[Item], title: str, generated: datetime) -> str:
    lines = [f"*{title}* — {generated:%Y-%m-%d %H:%M} KST", ""]
    for item in items:
        lines.append(f"• *{item.title}*")
        if item.meta:
            lines.append(f"  {item.meta}")
        lines.append(f"  {item.url}")
    return "\n".join(lines)


def render_html(items: list[Item], title: str, generated: datetime, profile: str) -> str:
    grouped: dict[str, list[Item]] = {}
    for item in items:
        grouped.setdefault(item.source, []).append(item)
    sections = []
    for source in ("pubmed", "preprint", "clinicaltrials"):
        group = grouped.get(source)
        if not group:
            continue
        cards = "\n".join(item_card(item) for item in group)
        sections.append(
            f"""
      <section>
        <h2>{html.escape(SOURCE_LABELS[source])}<span class="count">{len(group)}</span></h2>
        <div class="cards">{cards}</div>
      </section>"""
        )
    body = (
        "\n".join(sections)
        if sections
        else """
      <section class="empty">
        <h2>No new items today</h2>
        <p>Everything matching <code>config.yml</code> was already sent, or the sources
        returned nothing. The radar will try again tomorrow.</p>
      </section>"""
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
  <style>
    :root {{ color-scheme: light dark; --fg:#1b1f24; --muted:#5b6670; --bg:#f6f7f9; --card:#fff; --accent:#0b6bcb; --line:#e3e6ea; }}
    @media (prefers-color-scheme: dark) {{ :root {{ --fg:#e8eaed; --muted:#9aa4ad; --bg:#14171a; --card:#1d2125; --accent:#6cb6ff; --line:#2c3238; }} }}
    * {{ box-sizing: border-box; }}
    body {{ margin:0; background:var(--bg); color:var(--fg); font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif; }}
    main {{ max-width: 820px; margin: 0 auto; padding: 40px 20px 64px; }}
    header {{ margin-bottom: 28px; }}
    .kicker {{ color: var(--muted); font-size: 13px; letter-spacing: .04em; text-transform: uppercase; }}
    h1 {{ font-size: 30px; margin: 6px 0 4px; letter-spacing: -.01em; }}
    .sub {{ color: var(--muted); margin: 0; }}
    section {{ margin: 30px 0 0; }}
    h2 {{ font-size: 14px; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); display:flex; align-items:center; gap:8px; border-bottom:1px solid var(--line); padding-bottom:8px; }}
    .count {{ background:var(--line); color:var(--fg); border-radius: 999px; padding: 1px 8px; font-size: 12px; }}
    .cards {{ display: grid; gap: 12px; margin-top: 14px; }}
    article {{ background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 16px 18px; }}
    article h3 {{ margin: 0 0 6px; font-size: 17px; line-height: 1.35; font-weight: 600; }}
    article h3 a {{ color: var(--fg); text-decoration: none; }}
    article h3 a:hover {{ color: var(--accent); text-decoration: underline; }}
    .meta {{ color: var(--muted); font-size: 13px; margin: 0 0 8px; }}
    .summary {{ margin: 0; color: var(--fg); font-size: 14.5px; opacity: .92; }}
    .empty {{ background: var(--card); border: 1px dashed var(--line); border-radius: 12px; padding: 22px; }}
    footer {{ margin-top: 40px; color: var(--muted); font-size: 12.5px; border-top: 1px solid var(--line); padding-top: 16px; }}
    code {{ background: var(--line); padding: 1px 5px; border-radius: 4px; }}
  </style>
</head>
<body>
  <main>
    <header>
      <div class="kicker">Daily digest · {generated:%Y-%m-%d %H:%M} KST</div>
      <h1>{html.escape(title)}</h1>
      <p class="sub">{html.escape(profile)} · {len(items)} new item{'s' if len(items) != 1 else ''}</p>
    </header>{body}
    <footer>Generated by <a href="https://github.com/partrita/daily-bio-radar">daily-bio-radar</a>.
    Sources: PubMed, Europe PMC (bioRxiv/medRxiv), ClinicalTrials.gov.</footer>
  </main>
</body>
</html>
"""


def item_card(item: Item) -> str:
    summary = f'\n          <p class="summary">{html.escape(item.summary)}</p>' if item.summary else ""
    meta = f'\n          <p class="meta">{html.escape(item.meta)}</p>' if item.meta else ""
    return f"""
          <article>
            <h3><a href="{html.escape(item.url)}" rel="noopener">{html.escape(item.title)}</a></h3>{meta}{summary}
          </article>"""


def post_json(url: str, payload: dict[str, Any], timeout: int = 20) -> None:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json", "User-Agent": USER_AGENT}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        response.read()


def notify_slack(items: list[Item], title: str, generated: datetime) -> None:
    webhook = os.getenv("SLACK_WEBHOOK_URL")
    if not webhook:
        print("slack: SLACK_WEBHOOK_URL is not set, skipping")
        return
    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"{title} · {generated:%m-%d}"},
        }
    ]
    for item in items[:12]:
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*<{item.url}|{item.title}>*\n{item.meta}",
                },
            }
        )
    post_json(webhook, {"blocks": blocks, "text": f"{title}: {len(items)} new items"})


def notify_telegram(items: list[Item], title: str, generated: datetime) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("telegram: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set, skipping")
        return
    text = render_markdown(items, title, generated)
    for chunk_start in range(0, len(text), 3800):
        chunk = text[chunk_start : chunk_start + 3800]
        post_json(
            f"https://api.telegram.org/bot{token}/sendMessage",
            {"chat_id": chat_id, "text": chunk, "parse_mode": "Markdown", "disable_web_page_preview": True},
        )


def notify_discord(items: list[Item], title: str, generated: datetime) -> None:
    webhook = os.getenv("DISCORD_WEBHOOK_URL")
    if not webhook:
        print("discord: DISCORD_WEBHOOK_URL is not set, skipping")
        return
    lines = [f"**{title}** — {generated:%Y-%m-%d %H:%M} KST"]
    for item in items:
        lines.append(f"• [{item.title}]({item.url})")
    text = "\n".join(lines)
    for chunk_start in range(0, len(text), 1900):
        post_json(webhook, {"content": text[chunk_start : chunk_start + 1900]})


# --------------------------------------------------------------------------- state


def load_state(path: Path) -> dict[str, list[str]]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    seen = data.get("seen", {}) if isinstance(data, dict) else {}
    return {key: list(value) for key, value in seen.items() if isinstance(value, list)}


def save_state(path: Path, seen: dict[str, list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    trimmed = {key: value[-2000:] for key, value in seen.items()}
    path.write_text(json.dumps({"seen": trimmed}, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------- main


def collect(
    config: dict[str, Any], since: datetime
) -> tuple[list[Item], list[str]]:
    limit = int(config.get("max_items_per_source", 8))
    jobs: list[tuple[str, Callable[[], list[Item]]]] = []
    sources = config["sources"]
    if sources["pubmed"].get("enabled"):
        jobs.append(("pubmed", lambda: fetch_pubmed(config, since, limit)))
    if sources["preprints"].get("enabled"):
        jobs.append(("preprints", lambda: fetch_preprints(config, since, limit)))
    if sources["clinicaltrials"].get("enabled"):
        jobs.append(("clinicaltrials", lambda: fetch_trials(config, since, limit)))
    items: list[Item] = []
    errors: list[str] = []
    for name, job in jobs:
        try:
            found = job()
            print(f"{name}: {len(found)} item(s)")
            items.extend(found)
        except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
            errors.append(f"{name}: {exc}")
            print(f"warning: {name} failed: {exc}", file=sys.stderr)
    return items, errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config.yml", type=Path)
    parser.add_argument("--dry-run", action="store_true", help="Print the digest, send nothing.")
    parser.add_argument("--no-state", action="store_true", help="Ignore and do not write state.")
    parser.add_argument("--force", action="store_true", help="Re-send items already seen.")
    parser.add_argument("--lookback-hours", type=int, default=None)
    args = parser.parse_args()

    config = load_config(args.config)
    hours = args.lookback_hours or int(config.get("lookback_hours", 24))
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=hours)
    generated = now.astimezone(KST)

    items, errors = collect(config, since)
    enabled_sources = sum(
        1 for name in ("pubmed", "preprints", "clinicaltrials") if config["sources"][name].get("enabled")
    )
    if enabled_sources and len(errors) >= enabled_sources:
        print("error: every source failed", file=sys.stderr)
        return 1

    state_path = Path(config.get("state_path", ".radar/state.json"))
    seen = {} if (args.no_state or args.force) else load_state(state_path)
    fresh = [item for item in items if item.id not in set(seen.get(item.source, []))]
    fresh.sort(key=lambda item: (item.published, item.source), reverse=True)
    fresh = fresh[: int(config.get("max_items_total", 20))]

    print(f"{len(fresh)} new item(s) out of {len(items)} fetched")

    title = config["outputs"]["pages"].get("title") or "Daily Bio Radar"
    if args.dry_run:
        print(render_markdown(fresh, title, generated))
    else:
        if config["outputs"]["pages"].get("enabled", True):
            out = Path(config["outputs"]["pages"].get("path", "docs/index.html"))
            out.parent.mkdir(parents=True, exist_ok=True)
            # Keep yesterday's digest up on a quiet day instead of replacing it with an empty page.
            if fresh or not out.exists():
                out.write_text(
                    render_html(fresh, title, generated, config.get("profile", "")),
                    encoding="utf-8",
                )
                print(f"pages: wrote {out}")
            else:
                print(f"pages: no new items, keeping {out}")
        if fresh:
            if config["outputs"]["slack"].get("enabled"):
                notify_slack(fresh, title, generated)
            if config["outputs"]["telegram"].get("enabled"):
                notify_telegram(fresh, title, generated)
            if config["outputs"]["discord"].get("enabled"):
                notify_discord(fresh, title, generated)
        else:
            print("nothing new; notifications skipped")

    if not (args.no_state or args.dry_run):
        for item in items:
            bucket = seen.setdefault(item.source, [])
            if item.id not in bucket:
                bucket.append(item.id)
        save_state(state_path, seen)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# job-scraper

> Filter consulting opportunity emails against my CV with Claude, then send a ranked daily report.
> Runs unattended on GitHub Actions for around $0.50/month.

---

## What this is

Two small pipelines that handle different parts of my consulting job hunt:

- **`match`** — reads unread mails from my Office 365 inbox each weekday, asks Claude whether each one is a real opportunity, ranks the keepers against the right CV version, and emails me a short HTML report.
- **`market_analysis`** — currently **experimental**. Pulls ~30 ads from Jobtech and LinkedIn each week and compares both my CV variants against market demand. Disabled from cron until output is validated.

Built for me (Johan, consulting PM/RTE based in Gothenburg). Anyone is welcome to fork it, but the CV files and search terms are obviously personal.

## Why it exists

I get a lot of inbound: assignment offers from agencies, LinkedIn alerts, recruiter forwards. Most of it is noise. The ones I actually want to act on are scattered across two CV positionings — project leadership vs SAFe/RTE — and reading 20 mails every morning to find the 1–2 worth replying to was eating my mornings.

Two design choices fell out of that:

- **Local prefilter first, Claude second.** Newsletters and notifications never reach the LLM, so quiet days cost $0.
- **Two CV variants, picked per email.** The same mail might match RTE strongly and PM weakly. The script picks the right one before scoring.

## The two pipelines

### `match` — daily inbox triage  *[validated for daily personal use]*

| | |
|---|---|
| Trigger | Cron, weekdays 07:00 Swedish time (`0 6 * * 1-5` UTC) + manual dispatch |
| Reads | Unread mails from `MAILBOX_UPN` via Microsoft Graph (last 24h, max 20) |
| Local prefilter | Skips newsletters/automation without job keywords — 0 API cost for those |
| Claude analysis | One call per non-filtered mail; classifies + scores + picks CV |
| Sends | HTML report via Graph `sendMail`, **only if there are matches** |
| Typical cost | $0 on quiet days, ~$0.013 per real opportunity, ~$0.50–1.00/month total |
| Status | Stable enough for daily automated runs against my own mailbox. Not "enterprise-ready", but it works reliably. |

### `market_analysis` — weekly market intel  *[experimental, manual only]*

| | |
|---|---|
| Trigger | **None scheduled.** Manual via `gh workflow run` or the Actions tab |
| Pulls | ~30 ads from Jobtech (Arbetsförmedlingen) + LinkedIn public guest API |
| Claude analysis | One call, compares both CV variants against the ad pool |
| Sends | HTML market report via Graph `sendMail` |
| Typical cost | ~$0.05 per manual run |
| Status | Output quality not validated. Search terms, ad scraping, and analysis prompt all need iteration before this earns its automated slot. |

The split exists because the questions are different:

- `match` answers *"should I reply to these specific mails today?"*
- `market_analysis` answers *"is my CV positioned for what the market wants this quarter?"*

## Architecture

```
External sources                Office 365 mailbox             GitHub Actions
────────────────                ──────────────────             ──────────────
                                                                       │
  LinkedIn alerts ──┐                                                  │
  Indeed ───────────┤                                                  │
  Cinode ───────────┼─► Gmail ─manual/auto fwd──► johan@johanli…──────┤
  Jobbsafari etc ───┤                                  ▲               │
                    │                                  │               │
  Recruiters direct ┘                                  │ (Graph API)   │
                                                       │               ▼
                                                       │         cron / dispatch
                                                       │               │
                                                       │     ┌─────────┴─────────┐
                                                       │     │                   │
                                                       │     ▼                   ▼
                                                       │ src/match.py    src/market_analysis.py
                                                       │     │             (manual only)
                                                       │     ▼                   │
                                                       │ Local prefilter         ▼
                                                       │  (regex/heur)     Jobtech + LinkedIn
                                                       │     │             public APIs
                                                       │     ▼                   │
                                                       │ Claude (only            ▼
                                                       │  for non-noise)    Claude (1 call,
                                                       │     │              both CVs)
                                                       │     ▼                   │
                                                       └── HTML report via Graph sendMail
                                                              │                  │
                                                              ▼                  ▼
                                                       johan@johanlindengard.com
```

### Components

| File | Purpose | Notes |
|---|---|---|
| `src/match.py` | Daily pipeline. Read → prefilter → Claude → report → send | Has `--test` and `--no-email` |
| `src/market_analysis.py` | Weekly pipeline. Fetch ads → dual-CV Claude analysis → report → send | Same flags |
| `src/claude_client.py` | Anthropic wrapper: prompt caching, token tracking, monthly cost projection, budget enforcement (`BudgetExceeded` raised *before* a call would exceed cap) | Shared by both |
| `src/graph_client.py` | Microsoft Graph wrapper: `get_graph_token()` + `send_mail()` | Used for both read and send |
| `data/cv_pl.md`, `data/cv_rte.md` | The two CV variants Claude scores against | Selected per email via regex keyword match |
| `reports/` | Local HTML reports from `--no-email`/`--test` runs | Gitignored |
| `.github/workflows/match.yml` | Cron weekdays 07:00 + manual dispatch | |
| `.github/workflows/market_analysis.yml` | Manual dispatch only (schedule commented out) | |
| `requirements.txt` | Python deps for local + CI | |

## Cost & safety

This was the part I was paranoid about — I didn't want a quiet bug to drain my Anthropic credit. Three layers protect against that.

### 1. Local prefilter — cheap things stay cheap

Before Claude is called, every mail is scored locally with `is_likely_noise()`:

- **Skip if** subject contains a newsletter marker (`📰`, `nyhetsbrev`, `weekly report`, ...)
- **Skip if** sender is automated (`noreply@`, `notification@`, ...) **AND** subject has no job keyword
- **Otherwise pass** — Claude takes it from here

The keyword list covers Swedish (`uppdrag`, `tjänst`, `söker`) and English (`job`, `role`, `opportunity`, `manager`, `engineer`, ...). LinkedIn-style alerts from `noreply@linkedin.com` pass because "manager"/"engineer"/"role" rescue them.

**Quiet days = 0 Claude calls = $0.**

### 2. No-op path

If no matches survive the analysis, `src/match.py` skips the report build and send entirely:

```
📭 No relevant job emails found — skipping Claude analysis and report send
   (1 mejl hämtade, 1 prefiltrerade, 0 uppdrag identifierade)

📊 API usage: inga anrop denna körning.
```

### 3. Hard budget caps

`src/claude_client.py` raises `BudgetExceeded` **before** any Claude call if it would exceed limits. Defaults are conservative:

| Cap (env var) | Default | What it protects against |
|---|---|---|
| `MAX_API_CALLS_PER_RUN` | 50 | A bug that calls in a loop |
| `MAX_EMAILS_PER_RUN` | 20 | A spam day with 200 unread |
| `MAX_ESTIMATED_COST_USD_PER_RUN` | $0.25 | Single-run cost ceiling |
| `MAX_MAIL_BODY_CHARS` | 1500 | A 50KB forwarded thread |
| `MAX_ADS_PER_ANALYSIS` | 40 | `market_analysis` blowup |

Theoretical worst-case monthly cost = `$0.25 × 22 weekdays = $5.50`. That's the ceiling, not the expected.

### Cost in practice

| Scenario | Claude calls | Cost |
|---|---|---|
| Only newsletters in inbox (prefilter wins) | 0 | $0.00 |
| 1 real opportunity + some noise | 1 | ~$0.013 |
| 5 unfiltered mails, 2 are jobs | 5 | ~$0.025 |
| Hit the budget cap | up to N | ≤$0.25 |
| **Typical month (match only)** | — | **~$0.50–1.00** |
| `market_analysis` manual run | 1 | ~$0.05 |

Prompt caching cuts marginal cost: the first non-filtered mail of the day pays the CV cache write (×1.25 input rate), subsequent mails get 90% off the CV part.

## Setup

If you fork this, you'll need:

### Prerequisites

- A Microsoft 365 mailbox with Exchange Online (Business Basic or higher)
- Tenant admin rights (for granting application permissions)
- An Anthropic API key
- A GitHub repo (private recommended — workflows reference personal CVs)

### Azure AD app — quick checklist

1. portal.azure.com → **Microsoft Entra ID** → **App registrations** → **New registration**
2. Single-tenant, no redirect URI
3. **API permissions** → Microsoft Graph → **Application permissions**:
   - `Mail.Read` (read inbox)
   - `Mail.Send` (send reports)
4. **Grant admin consent** for both
5. **Certificates & secrets** → New client secret → copy the **Value** immediately (only shown once)

You'll end up with three values: `MS_CLIENT_ID`, `MS_TENANT_ID`, `MS_CLIENT_SECRET`.

### GitHub Secrets

Six secrets total. Set via **Settings → Secrets and variables → Actions**, or in bulk from a local `.env`:

```bash
gh secret set -f .env -R <owner>/<repo>
```

| Secret | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API key (`sk-ant-...`) |
| `MS_CLIENT_ID` | Azure app — Application (client) ID |
| `MS_TENANT_ID` | Azure tenant — Directory (tenant) ID |
| `MS_CLIENT_SECRET` | Azure app — client secret Value |
| `MAILBOX_UPN` | Mailbox to read **and** send as (your work email) |
| `EMAIL_TO` | Where reports land (usually same as `MAILBOX_UPN`) |

Optional (defaults in the code are fine for most cases): `SEARCH_TERMS`, `CLAUDE_MODEL`, the `MAX_*` budget caps. See `.env.example`.

### Gmail forwarding for job alerts

LinkedIn, Indeed, Cinode etc. send alerts to whatever address you signed up with. If that's a Gmail or other non-M365 address, two ways to route them into the pipeline:

- **Manual forward** — forward interesting alerts to your M365 mailbox by hand. The prefilter handles `Fwd:`/`VB:` subjects without special treatment; your forwarding address is a person, so it passes the sender check.
- **Auto-forward** — set up Gmail filters that forward LinkedIn/Indeed alerts automatically. The original `noreply@linkedin.com` FROM is preserved, but the prefilter passes them via job keywords in the subject.

Both work. I use manual for high-noise sources and auto-forward for high-signal ones.

## Local development

```bash
git clone https://github.com/<owner>/job-scraper.git
cd job-scraper
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp .env.example .env
# Fill in real values — at minimum ANTHROPIC_API_KEY and the MS_* trio
```

### Safe runs (no email sent)

```bash
# Synthetic test fixtures, no Graph, no SMTP
.venv/bin/python src/match.py --test

# Real Graph read against your mailbox, but report stays local in reports/
.venv/bin/python src/match.py --no-email

# market_analysis has the same flags
.venv/bin/python src/market_analysis.py --test
.venv/bin/python src/market_analysis.py --no-email
```

`--no-email` saves the HTML report to `reports/test_report.html` /
`reports/test_market_report.html` (the whole `reports/` directory is gitignored).

### Run the smoke tests

```bash
PYTHONPATH=src .venv/bin/python -c "import match; match._validate_prefilter()"
PYTHONPATH=src .venv/bin/python -c "import match; match._validate_keyword_matching()"
```

Both print pass/fail per case.

## Operations

### Scheduled runs

- **`match`** — weekdays 07:00 Swedish time (`cron: "0 6 * * 1-5"` UTC)
- **`market_analysis`** — **disabled**, manual only

### Manual trigger

```bash
gh workflow run "CV-matchning" -R <owner>/<repo>
gh workflow run "Marknadsanalys (experimentell)" -R <owner>/<repo>
```

### Read logs

```bash
gh run list -R <owner>/<repo> -L 5
gh run view <run-id> -R <owner>/<repo> --log
```

Secrets are auto-masked as `***` by GitHub Actions. Every run ends with a cost summary:

```
📊 API usage (denna körning):
   - Anrop:                  1
   - Input tokens (ocachat): 463
   - Cache writes:           2,338
   - Cache reads:            0
   - Output tokens:          218
   - Dagens kostnad:         $0.0134 USD
   - Projicerad månadskost:  $0.4020 USD  (× 30 dagar)
```

## Roadmap

In rough order of likely usefulness:

1. **Validate `market_analysis` output quality** before re-enabling cron
2. Add prompt caching to `market_analysis` (CVs are static there too)
3. Track historical match scores in a small SQLite log to spot drift in recruiter behavior
4. Optional Haiku fallback for prefilter-borderline mails to cut $/run further
5. Slack/Discord webhook instead of email for true real-time pings

## Known limitations

- **One mailbox only.** `MAILBOX_UPN` is a single UPN. Multi-account intake is handled via Gmail forwarding.
- **Newsletter prefilter is regex.** A genuinely vague-subject opportunity from `noreply@…` could be skipped. The list will need tuning if I notice real opportunities being lost.
- **Claude scoring isn't validated against outcomes.** I haven't gone back and labeled "did the 9/10 mails actually become engagements." Obvious next step but requires real data.
- **`market_analysis` output quality is unproven** — hence the manual-only status.
- **No retry logic.** If Graph or Claude is down, the daily run just fails; next day catches the same mails (still unread).

---

*Built by Johan Lindengard with [Claude Code](https://claude.com/claude-code). This README is intentionally written for "future me" — if you're not me, the patterns might still be useful.*

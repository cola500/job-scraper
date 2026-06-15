# job-scraper

> Automatiserad triagering av konsultmail mot eget CV — körs obevakat på GitHub Actions för ~0.50 USD/månad.

```
📬 Hämtar mejl från Office 365...
   Hittade 11 mejl
   Analyserar: We are looking for a Scrum Master - Swedish Speaking - Stockholm
   🔗 candidates: jobs.cinode.com
   → Uppdrag! Poäng: 9/10  (CV: RTE/Delivery Manager)
   Analyserar: Sista chansen på kampanjen!
   ⏭  Hoppar (prefilter: automatisk avsändare utan job-keyword) — ingen API-kostnad
   Analyserar: Fw: IT-Projektledare på Nexer Group
   → Uppdrag! Poäng: 8/10  (CV: Projektledare)
   ...
🔗 Found candidate job links: jobs.cinode.com, arbetsformedlingen.se, app.verama.com

📊 API usage (denna körning):
   - Anrop: 4
   - Dagens kostnad: $0.0223 USD
   - Projicerad månadskost: $0.67 USD
✅ Rapport skickad
```

Jag är konsult inom projektledning och SAFe/RTE — alltså två olika CV-positioneringar. Inboxen är full: assignment-mail från konsultbolag, LinkedIn-alerts, rekryterar-forwards. Det mesta är brus, men de 1–2 mailen om dagen som faktiskt är värda att svara på drunknar i resten. Att läsa 20 mail varje morgon för att hitta dem åt en stor del av dagen.

Det här repot löser det med två pipelines som körs på GitHub Actions. Den ena (`match`) går igenom olästa mail varje vardagsmorgon och mailar ut en ranklad rapport. Den andra (`market_analysis`) jämför mina två CV-varianter mot bredare marknadsdata varje vecka.

## Vad detta repo visar

- **Local prefilter first, Claude second** — Nyhetsbrev och uppenbar automatik filtreras lokalt med regex innan något skickas till LLM. Lugna dagar kostar $0.
- **Two CV variants, valda per mail** — Samma inbox kan trigga olika CV. Ett SAFe-uppdrag bedöms mot RTE-CV:t, en klassisk projektledar-roll mot PL-CV:t. Valet sker automatiskt på keywords i mailet, inte manuellt.
- **Hard budget caps före varje anrop** — `claude_client.py` höjer `BudgetExceeded` *innan* ett anrop som skulle spränga taket. En bugg som ringer i loop drar inte 50 USD i Claude-credit över natten — den stoppas vid 25 cent.
- **Hederlig avgränsning** — Byggt för en mailbox, en person, två CV. Inte ett företagsverktyg. Inte multi-tenant. Inte testat mot någon annans inbox. Forka gärna, men räkna med att hyfsa söktermer och CV-keywords för dig själv.

Avsedd för konsulter med en M365-inbox och en Anthropic-budget på under några dollar per månad — *inte* för rekryterare, för automatiserad ansökningsbomb, eller som ersättning för att läsa mailen själv när det väl finns en träff.

---

## Hur det funkar

```
Rekryterare / LinkedIn / Jobtech
            │
            ▼
   Office 365-inbox
            │
            ▼
  Lokal prefilter ──── brus? ──► skip (gratis)
            │
          signal
            │
            ▼
  Välj CV-variant ──► cv_pl.md (Projektledare)
            │         cv_rte.md (Release Train Engineer)
            ▼
  Claude API ──► poäng 1–10 + motivering
            │
            ▼
  HTML-rapport ──► din inbox
```

| Pipeline | Schema | Vad den gör |
|---|---|---|
| `match` | Vardagar 07:00 svensk tid (cron `0 6 * * 1-5` UTC) | Läser olästa mail från O365 → rankar mot rätt CV → mailar rapport |
| `market_analysis` | Manuell trigger (cron disabled) | Skrapar ~50 annonser från Jobtech + LinkedIn → gap-analys mot båda CV |

> ⚠️ Cron är hårdkodat i UTC. Under sommartid (CEST) fyrar `match` på 08:00 svensk tid, inte 07:00 — GitHub Actions justerar inte för DST.

## Kostnad och säkerhet

Tre lager skyddar mot oväntade kostnader:

**1. Lokal prefilter först** — nyhetsbrev, automatiska notifieringar och uppenbara icke-jobbmail når aldrig Claude. Lugna dagar kostar 0 USD.

**2. No-op-path** — om inget passerar prefilter eller blir uppdrag, byggs ingen rapport och inget mail skickas.

**3. Hårda budget-tak** — `claude_client.py` höjer `BudgetExceeded` *innan* ett anrop som skulle överskrida limiterna:

| Cap | Default | Skyddar mot |
|---|---|---|
| `MAX_API_CALLS_PER_RUN` | 50 | Bugg som anropar i loop |
| `MAX_EMAILS_PER_RUN` | 20 | Spam-dag med 200 olästa |
| `MAX_ESTIMATED_COST_USD_PER_RUN` | $0.25 | Single-run cost ceiling |

**Typisk månadskostnad:** $0.50–1.00 för `match`. ~$0.05 per manuell `market_analysis`-körning.

---

## Setup

### 1. Azure AD app-registrering (~5 min)

1. Gå till [portal.azure.com](https://portal.azure.com) → **Microsoft Entra ID** → **App registrations** → **New registration**
2. Single-tenant, ingen redirect URI
3. **API permissions** → Microsoft Graph → **Application permissions**: lägg till `Mail.Read` och `Mail.Send`
4. **Grant admin consent**
5. **Certificates & secrets** → New client secret → kopiera Value direkt (visas bara en gång)

Du får tre värden: `MS_CLIENT_ID`, `MS_TENANT_ID`, `MS_CLIENT_SECRET`.

### 2. GitHub Secrets

Gå till **Settings → Secrets and variables → Actions** och lägg till:

| Secret | Värde |
|---|---|
| `ANTHROPIC_API_KEY` | Från [console.anthropic.com](https://console.anthropic.com) |
| `MS_CLIENT_ID` | Azure-appens Application (client) ID |
| `MS_TENANT_ID` | Azure Directory (tenant) ID |
| `MS_CLIENT_SECRET` | Azure-appens client secret Value |
| `MAILBOX_UPN` | Din O365-adress (läses + skickar AS) |
| `EMAIL_TO` | Vart rapporten landar (oftast samma som MAILBOX_UPN) |
| `SEARCH_TERMS` | Komma-separerat, t.ex. `projektledare,release train engineer,RTE` |

Eller bulk-sätt från lokal `.env`:
```bash
gh secret set -f .env -R cola500/job-scraper
```

### 3. Uppdatera dina CV-filer

Redigera `data/cv_pl.md` och `data/cv_rte.md` med ditt eget innehåll. Ju mer detalj, desto bättre matchning.

---

## Lokal utveckling

```bash
git clone https://github.com/cola500/job-scraper.git
cd job-scraper
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # fyll i värden
```

### Säkra testkörningar

```bash
# Syntetiska fixtures — ingen Graph, inget mail skickas
.venv/bin/python src/match.py --test

# Riktig inbox-läsning, men rapporten sparas lokalt istället för att mailas
.venv/bin/python src/match.py --no-email

# Samma flaggor fungerar för market_analysis
.venv/bin/python src/market_analysis.py --test
```

Lokala rapporter sparas i `reports/` (gitignored).

### Smoke-tests

```bash
PYTHONPATH=src .venv/bin/python -c "import match; match._validate_prefilter()"
PYTHONPATH=src .venv/bin/python -c "import match; match._validate_keyword_matching()"
PYTHONPATH=src .venv/bin/python -m enrich   # candidate-domain-extraktion
```

---

## Drift

### Kill switch – slå på/av utan kodändring

Den dagliga `match`-pipelinen styrs av en **repository variable** (inte en secret):

**Slå på:** Settings → Secrets and variables → Actions → **Variables** → New variable →
`JOB_SCRAPER_ENABLED` = `true`

**Slå av:** sätt `JOB_SCRAPER_ENABLED` = `false` (eller ta bort variabeln helt).

Beteende:
- **Schemalagd körning** (cron) körs *bara* om `JOB_SCRAPER_ENABLED == 'true'`. Saknas variabeln, eller är den något annat än `true`, hoppas körningen över och loggen visar `Job scraper disabled by JOB_SCRAPER_ENABLED`.
- **Manuell körning** (`workflow_dispatch` / "Run workflow"-knappen / `gh workflow run`) **bypassar** flaggan och körs alltid — så att du kan test-köra även när scrapern är avstängd. Vill du att även manuell körning ska respektera flaggan, ändra `if`-villkoret i `.github/workflows/match.yml` till enbart `vars.JOB_SCRAPER_ENABLED == 'true'`.

> **Secret vs Variable:** *Secrets* är krypterade och maskeras i loggar — använd dem för känsliga värden (API-nycklar, lösenord). *Variables* är klartext och syns i loggar — använd dem för icke-hemlig konfiguration som på/av-flaggor. Kill switchen är inte hemlig, därför en Variable.

### Trigga manuellt

```bash
gh workflow run match.yml -R cola500/job-scraper
gh workflow run "Marknadsanalys (experimentell)" -R cola500/job-scraper
```

### Läs loggar

```bash
gh run list -R cola500/job-scraper -L 5
gh run view <run-id> --log
```

Varje körning avslutas med en kostnadssumma:
```
📊 API usage (denna körning):
   - Anrop: 4
   - Input tokens (ocachat): 4,544
   - Cache writes: 4,728 (1.25× input-pris)
   - Cache reads: 11,950 (0.10× input-pris)
   - Dagens kostnad: $0.0223 USD
   - Projicerad månadskost: $0.67 USD
```

---

## Roadmap

- [ ] **Slice 1 av description-enrichment** — när en kandidatdomän är publik och whitelistad, hämta hela annonsen och matcha Claude mot den utökade texten. (Slice 0 — observation-only — är live; loggar `🔗 Found candidate job links: ...` per körning.)
- [ ] **Validera `market_analysis`-output** och återaktivera schedule
- [ ] **Historisk score-logg** (SQLite) för att se hur rekryterar-beteendet driver över tid
- [ ] **Slack/webhook-ping** för 8+-poäng-uppdrag istället för mail
- [ ] **Haiku-fallback** för borderline-mail för att kapa $/run ytterligare
- [ ] **DST-medveten cron** så `match` faktiskt går 07:00 lokal tid året runt

---

## Known limitations

- **En mailbox.** Multi-account hanteras via Gmail auto-forward.
- **Prefilter är regex.** En vag-ämnes-uppdragsförfrågan från `noreply@…` kan skippas. Listan behöver tunas över tid.
- **Ingen retry-logik.** Om Graph eller Claude är nere failar körningen tyst — nästa dag fångar samma olästa mail.
- **`market_analysis` är ovaliderad.** Output-kvaliteten är inte bevisad, därav manual-only.
- **DST-bugg i schemat.** Cron är hårdkodat UTC → match körs 08:00 svensk tid under sommartid, inte 07:00.

---

*Byggt av [Johan Lindengard](https://www.linkedin.com/in/johan-lindengard) med [Claude Code](https://claude.ai/code).*

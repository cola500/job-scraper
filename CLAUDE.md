# CLAUDE.md – job-scraper

## Vad projektet gör
Automatiserar jobbsökning för Johan Lindengard, konsult inom projektledning och SAFe/RTE.
Två parallella flöden som körs via GitHub Actions:

1. **Daglig inbox-matchning** (`match.py`) – läser olästa mejl från Office 365, matchar mot Johans CV och skickar en ranklad rapport varje vardag 07:00
2. **Veckovis marknadsanalys** (`market_analysis.py`) – hämtar ~50 annonser från Jobtech + LinkedIn, analyserar marknadstrender och jämför mot CV varje måndag 07:30

---

## Filstruktur

```
job-scraper/
├── CLAUDE.md                          # Den här filen
├── match.py                           # Daglig inbox-matchning
├── market_analysis.py                 # Veckovis marknadsanalys
├── cv_pl.md                           # Johans CV – Projektledare/Uppdragsledare
├── cv_rte.md                          # Johans CV – Release Train Engineer
├── README.md                          # Setup-guide för Azure + GitHub Secrets
└── .github/
    └── workflows/
        ├── match.yml                  # Schema: varje vardag 07:00
        └── market_analysis.yml        # Schema: varje måndag 07:30
```

---

## CV-logik
Johan har två CV-versioner. `match.py` väljer automatiskt rätt baserat på uppdragstextens innehåll:
- **RTE-CV** (`cv_rte.md`) om texten innehåller: rte, release train, safe, scaled agile, art, delivery manager, scrum master, chief scrum, pi planning, lean agile, agilt tåg
- **PL-CV** (`cv_pl.md`) i alla andra fall

Samma logik ska implementeras i `market_analysis.py` (återstår).

---

## Secrets (GitHub + lokalt)

Läggs in under GitHub → Settings → Secrets and variables → Actions.
För lokal testning: skapa en `.env`-fil (ligger i `.gitignore`).

| Secret | Beskrivning |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API-nyckel från console.anthropic.com |
| `EMAIL_TO` | Mottagaradress för rapporter |
| `EMAIL_FROM` | Avsändaradress (Office 365) |
| `SMTP_USER` | Office 365-användarnamn |
| `SMTP_PASS` | Office 365-lösenord eller app-lösenord |
| `MS_CLIENT_ID` | Azure AD app-registrering |
| `MS_TENANT_ID` | Azure AD tenant |
| `MS_CLIENT_SECRET` | Azure AD client secret |
| `SEARCH_TERMS` | Kommaseparerade söktermer, t.ex. `projektledare,RTE,delivery manager` |

---

## Lokal testning utan secrets

Skapa `.env` i rooten:
```
ANTHROPIC_API_KEY=sk-ant-...
EMAIL_TO=johan@johanlindengard.com
EMAIL_FROM=johan@johanlindengard.com
SMTP_USER=johan@johanlindengard.com
SMTP_PASS=...
SEARCH_TERMS=projektledare,release train engineer,delivery manager
```

Kör med:
```bash
pip install requests beautifulsoup4 python-dotenv
python -c "from dotenv import load_dotenv; load_dotenv()" && python market_analysis.py
```

---

## Återstår att bygga

### Prioritet 1 – Testläge (kör utan Graph API)
Lägg till ett `--test`-flagga i `match.py` som kör mot hårdkodade exempelannonser
istället för att anropa Microsoft Graph. Bra för att verifiera Claude-biten och mejlutskicket.

### Prioritet 2 – CV-logik i market_analysis.py
`market_analysis.py` läser för närvarande inte `cv_pl.md` / `cv_rte.md` korrekt.
Implementera samma `select_cv()`-logik som i `match.py`, men kör analysen mot **båda** CV:na
och visa jämförelse i rapporten.

### Prioritet 3 – Azure AD-koppling
`match.py` är klar men saknar Microsoft Graph-credentials.
När Johan har registrerat Azure-appen (se README.md steg 1):
- Lägg in `MS_CLIENT_ID`, `MS_TENANT_ID`, `MS_CLIENT_SECRET` som GitHub Secrets
- Verifiera att Graph API-anropet i `fetch_emails()` pekar på rätt mailbox
- OBS: `client_credentials`-flödet kräver explicit användar-UPN i URL:en:
  `https://graph.microsoft.com/v1.0/users/{UPN}/messages`

### Prioritet 4 – Felhantering och notifiering
- Om inga mejl hittades: skicka ändå ett kort statusmejl
- Om API-anrop misslyckas: logga tydligt och fortsätt istället för att krascha
- Lägg till retry-logik för Graph API och Claude API

---

## Teknisk stack
- Python 3.12
- `requests` – HTTP-anrop mot Graph API, Jobtech, LinkedIn, Claude API
- `beautifulsoup4` – HTML-parsning av LinkedIn
- `smtplib` – mejlutskick via Office 365 SMTP
- `msal` – (planerat) Microsoft Authentication Library
- GitHub Actions – schemaläggning och körning i molnet
- Claude API (`claude-sonnet-4-20250514`) – matchning och analys

---

## Johans profil (för kontext vid matchning)
- **Roller:** Projektledare, Uppdragsledare, Release Train Engineer, Delivery Manager, Chief Scrum Master
- **Bransch:** IT, telekom, offentlig sektor, fordonsindustri
- **Nyckelkompetenser:** SAFe (RTE, PO/PM, Agilist), Scrum, leveransledning, beroenden och flöde, facilitering, coaching
- **Certifieringar:** SAFe 5.1 RTE, SAFe 5.1 PO/PM, CSM, SAFe 4 Agilist, ITIL, IPMA D
- **Tidigare kunder:** Telia, Skatteverket, Volvo Cars, DB Schenker, WirelessCar, VGR IT, SAAB, Nordea
- **Plats:** Göteborg (kan arbeta remote eller Stockholm)

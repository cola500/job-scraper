"""
CV-matcher: Hämtar olästa mejl från Office 365 och matchar mot CV via Claude API.
Skickar sedan en sammanfattning per mejl.

Användning:
    python match.py            # Normalt läge — kräver alla secrets
    python match.py --test     # Testläge — hoppar över Graph API, använder TEST_EMAILS
"""

import argparse
import os
import json
import re
import sys
import requests
from datetime import datetime, timedelta, timezone

from claude_client import (
    call_claude,
    print_call_summary,
    print_run_summary,
    BudgetExceeded,
)
from enrich import extract_candidate_domains
from graph_client import get_graph_token, send_mail

# Läs .env automatiskt om python-dotenv finns installerat.
# I GitHub Actions injiceras secrets direkt som env vars, så där behövs det inte.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ── Konfiguration (sätts via GitHub Secrets eller .env) ─────────────────────
# Valfria på modulnivå så att --test fungerar utan Graph-secrets.
# Validering sker i funktionerna som faktiskt använder dem
# (claude_client + graph_client).
EMAIL_TO    = os.environ.get("EMAIL_TO",    "")
# Mailbox som Graph API ska läsa OCH skickar mejl AS. Defaultar till EMAIL_TO
# eftersom det vanligen är samma adress. Måste vara en UPN.
MAILBOX_UPN = os.environ.get("MAILBOX_UPN", EMAIL_TO)

# Project root — funkar både när filen ligger i root och i src/.
PROJECT_ROOT      = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) \
                    if os.path.basename(os.path.dirname(os.path.abspath(__file__))) == "src" \
                    else os.path.dirname(os.path.abspath(__file__))
DATA_DIR          = os.path.join(PROJECT_ROOT, "data")
REPORTS_DIR       = os.path.join(PROJECT_ROOT, "reports")
TEST_REPORT_PATH  = os.path.join(REPORTS_DIR, "test_report.html")

# Modell + per-fil-tak. Globala budget-cap finns i claude_client.py.
CLAUDE_MODEL          = os.environ.get("CLAUDE_MODEL", "claude-sonnet-4-20250514")
MAX_EMAILS_PER_RUN    = int(os.environ.get("MAX_EMAILS_PER_RUN",    "20"))
# Mailbody trunkeras innan Claude — 1500 tecken räcker normalt för
# klassificering och poängsättning. Halverar input-kostnaden per mejl.
MAX_MAIL_BODY_CHARS   = int(os.environ.get("MAX_MAIL_BODY_CHARS",   "1500"))

# Läs in båda CV-versionerna från data/-katalogen
def _read(filename):
    with open(os.path.join(DATA_DIR, filename), "r", encoding="utf-8") as f:
        return f.read()

CV_PL  = _read("cv_pl.md")   # Projektledare / Uppdragsledare
CV_RTE = _read("cv_rte.md")  # Release Train Engineer / Delivery Manager

# ── Testdata för --test-läge (mimar Microsoft Graph API:s svarsstruktur) ────
TEST_EMAILS = [
    {
        "subject": "Release Train Engineer sökes till stort SAFe-program i Göteborg",
        "from": {"emailAddress": {"address": "recruiter@konsultbolaget.se"}},
        "receivedDateTime": "2026-05-17T08:15:00Z",
        "bodyPreview": "RTE för agilt tåg med 8 team...",
        "body": {
            "contentType": "text",
            "content": (
                "Hej!\n\n"
                "Vi söker en erfaren Release Train Engineer till ett stort uppdrag hos vår kund "
                "inom fordonsindustrin i Göteborg. Du kommer att leda ett Agile Release Train "
                "med 8 team och ansvara för PI Planning, beroendehantering och Lean-Agile coaching.\n\n"
                "Krav:\n"
                "- SAFe RTE-certifiering\n"
                "- Minst 5 års erfarenhet av Scaled Agile\n"
                "- Erfarenhet av PI Planning för stora ART:ar\n"
                "- Flytande svenska och engelska\n\n"
                "Start: omgående. Omfattning: 100%. Plats: Göteborg (hybrid).\n\n"
                "Mvh,\nAnna Andersson\nKonsultbolaget AB"
            ),
        },
    },
    {
        "subject": "Senior Projektledare till digitaliseringsprojekt hos myndighet",
        "from": {"emailAddress": {"address": "uppdrag@brainville.se"}},
        "receivedDateTime": "2026-05-17T09:42:00Z",
        "bodyPreview": "Uppdragsledare för digitalisering hos offentlig sektor...",
        "body": {
            "contentType": "text",
            "content": (
                "Hej Johan,\n\n"
                "Vi har ett uppdrag som kan passa dig — senior projektledare/uppdragsledare "
                "för ett digitaliseringsprojekt hos en svensk myndighet. Uppdraget innebär att "
                "leda ett tvärfunktionellt team om ca 12 personer och ansvara för leverans, "
                "styrning och stakeholder-kommunikation.\n\n"
                "Önskade kvalifikationer:\n"
                "- Minst 10 års erfarenhet som projektledare\n"
                "- Erfarenhet av offentlig sektor\n"
                "- IPMA- eller PMP-certifiering\n"
                "- God förståelse för både agila och traditionella metoder\n\n"
                "Start: 1 juni 2026. Omfattning: 80–100%. Plats: Stockholm (2 dagar/vecka på plats).\n\n"
                "Hör av dig om det låter intressant!\n\nMvh,\nErik Eriksson"
            ),
        },
    },
    {
        "subject": "Nyhetsbrev: De 5 hetaste trenderna inom AI 2026",
        "from": {"emailAddress": {"address": "newsletter@techblog.se"}},
        "receivedDateTime": "2026-05-17T06:00:00Z",
        "bodyPreview": "Veckans nyhetsbrev från TechBlog...",
        "body": {
            "contentType": "html",
            "content": (
                "<html><body>"
                "<h1>Veckans nyhetsbrev från TechBlog</h1>"
                "<p>I detta nummer: AI-trender 2026, nya språkmodeller och mer.</p>"
                "<p>Läs mer på vår blogg.</p>"
                "</body></html>"
            ),
        },
    },
]


RTE_KEYWORDS = [
    "rte", "release train", "safe", "scaled agile", "agile release",
    "art", "delivery manager", "scrum master", "chief scrum",
    "pi planning", "lean agile", "agilt tåg",
]

# Pre-kompilera regex med \b word boundaries så "art" inte matchar "smart",
# "safe" inte matchar "safer" osv. Fraser ("release train") matchas literalt
# men fortfarande med boundary i bägge ändar.
_RTE_PATTERNS = [
    re.compile(rf"\b{re.escape(kw)}\b", re.IGNORECASE)
    for kw in RTE_KEYWORDS
]


def select_cv(text: str) -> tuple[str, str]:
    """Väljer rätt CV-version baserat på uppdragstextens innehåll.
    Matchar nyckelord som hela ord/fraser, inte som substrings."""
    if any(p.search(text) for p in _RTE_PATTERNS):
        return CV_RTE, "RTE/Delivery Manager"
    return CV_PL, "Projektledare"


# ── Lokal prefilter: hoppa Claude för uppenbart icke-uppdrag-mejl ──────────
# Sparar API-kostnad genom att INTE skicka nyhetsbrev/automatik till Claude.
# Konservativ design — föredrar false positive (skicka onödigt till Claude)
# framför false negative (missa ett uppdrag).

# Tydliga nyhetsbrev-/automatik-markörer i ämnesraden — skippa oavsett avsändare.
_NEWSLETTER_SUBJECT_MARKERS = [
    "📰", "nyhetsbrev", "newsletter", "weekly report", "weekly digest",
    "veckans", "månadens", "monthly digest", "your weekly",
]

# Avsändar-mönster som ofta är automatik. Skippas bara om ämnesraden saknar
# job-keywords (annars kan det vara t.ex. LinkedIn-jobbnotis från noreply@).
_AUTOMATED_SENDER_PATTERNS = [
    "noreply", "no-reply", "donotreply", "do-not-reply",
    "newsletter@", "notification@", "alerts@",
]

# Nyckelord som "räddar" ett mejl från automatisk-avsändare-skip.
# Om något av dessa finns i ämnet → skicka till Claude ändå.
# Inkluderar både konsultuppdrag och jobbsajt-alerts (LinkedIn, Indeed,
# Jobbsafari, Arbetsförmedlingen, The Hub, Cinode, Wise IT, etc).
# Substring-matching: "job" fångar även "jobb", "jobs", "jobba".
_JOB_HINT_KEYWORDS = [
    # Svenska — uppdrag/anställning
    "uppdrag", "konsult", "tjänst", "ledig tjänst", "roll",
    "rekryterar", "rekrytering", "söker", "jobb",
    # Svenska — roller (för dokumentation; matchar även via substring/konstituenter)
    "projektledare", "uppdragsledare",
    # Engelska — generella jobb-/uppdragsord
    "job", "role", "position", "opportunity", "hiring",
    "assignment", "looking for", "we are hiring",
    # Engelska — roller (LinkedIn/Indeed-alerts pratar dessa termer)
    "rte", "release train", "release train engineer",
    "delivery manager", "scrum master", "agile coach",
    "project manager", "agilist",
    "manager", "engineer", "lead", "coach", "agile", "safe",
]


def is_likely_noise(email: dict) -> tuple[bool, str]:
    """Snabb lokal heuristik. Returnerar (skip, reason).
    True = mejlet är troligen INTE ett uppdrag → hoppa Claude-anropet."""
    subject = email.get("subject", "") or ""
    sender  = (email.get("from", {}).get("emailAddress", {}).get("address", "") or "").lower()
    subject_lower = subject.lower()

    for marker in _NEWSLETTER_SUBJECT_MARKERS:
        if marker in subject_lower:
            return True, f"ämnesmarkör: '{marker}'"

    is_automated = any(pat in sender for pat in _AUTOMATED_SENDER_PATTERNS)
    if is_automated:
        has_job_hint = any(kw in subject_lower for kw in _JOB_HINT_KEYWORDS)
        if not has_job_hint:
            return True, "automatisk avsändare utan job-keyword i ämnet"

    return False, ""


def _validate_prefilter() -> bool:
    """Smoke-test för is_likely_noise. Kör med:
        python -c "import match; assert match._validate_prefilter()"
    """
    def mk(subject: str, sender: str) -> dict:
        return {"subject": subject, "from": {"emailAddress": {"address": sender}}}

    cases = [
        # === Tydliga nyhetsbrev/automatik ska SKIPPAS ===
        (mk("📰 Konsultnyheter vecka 20", "info@cinode.com"),
         True,  "nyhetsbrev med emoji-markör"),
        (mk("Weekly Report for JLC", "noreply@md.getsentry.com"),
         True,  "noreply + 'weekly report' i ämne"),
        (mk("Important information", "noreply@bank.se"),
         True,  "noreply + vag ämnesrad → skip"),
        (mk("Månadens nyhetsbrev från oss", "info@firma.se"),
         True,  "ämnesmarkör 'månadens' eller 'nyhetsbrev'"),

        # === Direkt-uppdrag från personer ska PASSERA ===
        (mk("Release Train Engineer till finansbolag", "maria@techconsult.se"),
         False, "riktig uppdragsförfrågan från person"),
        (mk("Vi söker en uppdragsledare", "rekryterare@firma.se"),
         False, "person-avsändare + uppdragsord"),

        # === Jobbsajt-alerts från automatiska adresser (auto-forward eller direkt) ===
        (mk("New Project Manager jobs in Gothenburg", "noreply@linkedin.com"),
         False, "LinkedIn noreply + 'manager'/'job' i ämne → pass"),
        (mk("Agile Coach role matches your profile", "jobs-noreply@linkedin.com"),
         False, "LinkedIn jobs-noreply + 'agile'/'coach'/'role' → pass"),
        (mk("Nya jobb för Release Train Engineer", "notification@indeed.com"),
         False, "Indeed notification + 'jobb'/'release train' → pass"),

        # === Manuellt forwardade jobbalerts från Gmail (Johan klickar Forward) ===
        # Sender blir johan@jaernfoten.se (Johans Gmail) — inte automated → passerar
        # oavsett ämne, så länge nyhetsbrev-markörer saknas.
        (mk("Fwd: New Project Manager jobs in Gothenburg", "johan@jaernfoten.se"),
         False, "Manuell Fwd från Gmail → person-avsändare → pass"),
        (mk("VB: Agile Coach role at Spotify", "johan@jaernfoten.se"),
         False, "Manuell VB (Outlook-svenska) → person-avsändare → pass"),
        (mk("Fwd:", "johan@jaernfoten.se"),
         False, "Forward utan ämnesinfo — sender räddar"),
        (mk("Fwd: 📰 Konsultnyheter vecka 20", "johan@jaernfoten.se"),
         True,  "Manuellt forwardat nyhetsbrev — ämnesmarkör skippar fortfarande"),
    ]
    fails = 0
    for email, expected_skip, desc in cases:
        skip, reason = is_likely_noise(email)
        ok = skip == expected_skip
        mark = "✓" if ok else "✗ FEL"
        verdict = "SKIP" if skip else "PASS"
        why = f" ({reason})" if reason else ""
        if not ok: fails += 1
        print(f"   {mark}  [{verdict}] {desc}{why}")
    print(f"\n{'   ✅ Alla passerade' if fails == 0 else f'   ❌ {fails} fel'}")
    return fails == 0


def _validate_keyword_matching() -> bool:
    """Smoke-test för select_cv. Returnerar True om alla cases passerar.
    Kör med:
        python -c "import match; assert match._validate_keyword_matching()"
    """
    cases = [
        # (text, förväntad CV-label)
        ("smart startup safer workflow",       "Projektledare"),         # ska INTE trigga RTE
        ("SAFe Release Train Engineer",        "RTE/Delivery Manager"),  # rena RTE-nyckelord
        ("ART coordination för en feature",    "RTE/Delivery Manager"),  # ART som eget ord
        ("Vi söker en pi planning-facilitator","RTE/Delivery Manager"),  # fras med bindestreck
        ("Senior projektledare till bank",     "Projektledare"),         # rent PL
        ("startup-coach för scaleups",         "Projektledare"),         # "art" i "start" får inte trigga
        ("Erfarenhet av delivery manager",     "RTE/Delivery Manager"),  # fras
    ]
    fails = 0
    for text, expected in cases:
        _, got = select_cv(text)
        ok = got == expected
        mark = "✓" if ok else "✗ FEL"
        if not ok: fails += 1
        print(f"   {mark}  '{text[:50]:50s}' → {got}  (väntade: {expected})")
    print(f"\n{'   ✅ Alla passerade' if fails == 0 else f'   ❌ {fails} fel'}")
    return fails == 0


# ── Microsoft Graph: hämta olästa mejl från senaste 24h ─────────────────────
def fetch_emails(token: str) -> list[dict]:
    if not MAILBOX_UPN:
        raise RuntimeError(
            "MAILBOX_UPN (eller EMAIL_TO) saknas — Graph API behöver veta vilken "
            "mailbox som ska läsas. Sätt MAILBOX_UPN=johan@dindomän.com i .env."
        )
    # client_credentials-flödet har ingen "me" — måste peka på en specifik
    # mailbox via dess UPN (User Principal Name, oftast e-postadressen).
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    url = (
        f"https://graph.microsoft.com/v1.0/users/{MAILBOX_UPN}/messages"
        f"?$filter=isRead eq false and receivedDateTime ge {since}"
        "&$select=subject,from,bodyPreview,body,receivedDateTime"
        "&$top=20"
        "&$orderby=receivedDateTime desc"
    )
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.get(url, headers=headers)
    resp.raise_for_status()
    return resp.json().get("value", [])


# ── Claude API: matcha ett uppdrag mot CV ───────────────────────────────────
def match_with_claude(email: dict) -> dict | None:
    subject = email.get("subject", "(inget ämne)")
    sender  = email.get("from", {}).get("emailAddress", {}).get("address", "")
    body    = email.get("body", {}).get("content", email.get("bodyPreview", ""))

    # Rensa HTML om det finns
    if "<html" in body.lower() or "<body" in body.lower():
        import re
        body = re.sub(r"<[^>]+>", " ", body)
        body = re.sub(r"\s+", " ", body).strip()

    cv_text, cv_label = select_cv(f"{subject} {body}")

    # Statisk del — instruktioner + CV + JSON-schema. Identisk per CV-variant
    # över alla mejl i samma körning → cacha så vi slipper betala fullt pris
    # för CV-prefixet på mejl 2 och framåt.
    cache_prefix = f"""Du är en karriärassistent. Du kommer att analysera ett konsultmejl och avgöra om det är ett uppdrag/jobbmöjlighet.

VIKTIGT: Bedöm baserat på MEJLETS INNEHÅLL, inte på vem avsändaren är.
Uppdrag kan komma direkt från en extern rekryterare, men också via vidarebefordring
(då kan From-adressen vara användaren själv eller en kollega), från interna
distribution-listor eller från no-reply-adresser. Avsändaridentiteten är aldrig
avgörande — det är innehållet som räknas.

Ett mejl är ett uppdrag om innehållet beskriver en konkret rollförfrågan:
roll/titel, kompetenskrav, omfattning, plats, eller startdatum. Nyhetsbrev,
marknadsföring, statusrapporter och allmänna informationsmejl är INTE uppdrag.

KANDIDATENS CV ({cv_label}):
{cv_text}

SVARSFORMAT:
Om mejlet INTE är ett uppdrag/jobbmöjlighet, svara exakt: INTE_RELEVANT

Om det är ett uppdrag, svara med JSON (inget annat, inga markdown-kodblock):
{{
  "ar_uppdrag": true,
  "poang": <1-10>,
  "motivering": "<2-3 meningar om varför/varför inte du matchar>",
  "uppdragstyp": "<kort beskrivning av rollen>",
  "nyckelkrav": ["<krav1>", "<krav2>", "<krav3>"]
}}"""

    # Dynamisk del — det här mejlet specifikt.
    dynamic = f"""MEJL ATT ANALYSERA:
Ämne: {subject}
Från: {sender}
Innehåll:
{body[:MAX_MAIL_BODY_CHARS]}"""

    text, stats = call_claude(
        model=CLAUDE_MODEL,
        prompt=dynamic,
        cache_prefix=cache_prefix,
        max_tokens=1000,
    )
    print_call_summary(stats, label=f"mejl '{subject[:30]}'")
    text = text.strip()
    # Claude wrappar ofta JSON i ```json...``` även när vi ber om bara JSON.
    text = text.replace("```json", "").replace("```", "").strip()

    if text == "INTE_RELEVANT":
        return None

    try:
        data = json.loads(text)
        data["subject"]   = subject
        data["sender"]    = sender
        data["received"]  = email.get("receivedDateTime", "")
        data["cv_used"]   = cv_label
        return data
    except json.JSONDecodeError as e:
        # Skilj på "verkligen inte relevant" och "parse-fel" i loggen.
        print(f"   ⚠️  JSON-parse-fel för '{subject[:60]}': {e}")
        print(f"   Råsvar (första 200 tkn): {text[:200]!r}")
        return None


# ── Bygg HTML-rapport ────────────────────────────────────────────────────────
def build_report(matches: list[dict]) -> str:
    if not matches:
        return "<p>Inga relevanta uppdrag hittades i din inbox de senaste 24 timmarna.</p>"

    matches.sort(key=lambda x: x.get("poang", 0), reverse=True)

    rows = ""
    for m in matches:
        poang = m.get("poang", 0)
        color = "#2d7a2d" if poang >= 7 else "#b8860b" if poang >= 4 else "#a0522d"
        krav  = "".join(f"<li>{k}</li>" for k in m.get("nyckelkrav", []))
        rows += f"""
        <div style="border:1px solid #ddd; border-radius:8px; padding:16px; margin-bottom:16px;">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <strong style="font-size:16px;">{m['subject']}</strong>
            <span style="background:{color}; color:white; border-radius:20px; padding:4px 12px; font-weight:bold;">
              {poang}/10
            </span>
          </div>
          <div style="color:#666; font-size:13px; margin:4px 0 8px;">
            Från: {m['sender']} &nbsp;|&nbsp; {m.get('uppdragstyp','')} &nbsp;|&nbsp; 
            <em>CV: {m.get('cv_used','–')}</em>
          </div>
          <p style="margin:8px 0;">{m['motivering']}</p>
          <ul style="margin:4px 0; padding-left:20px; color:#444;">{krav}</ul>
        </div>"""

    date_str = datetime.now().strftime("%d %b %Y, %H:%M")
    return f"""<!DOCTYPE html>
<html lang="sv">
<head>
  <meta charset="utf-8">
  <title>CV-matchning {date_str}</title>
</head>
<body style="font-family:sans-serif; max-width:700px; margin:auto; padding:20px;">
      <h2 style="color:#333;">🎯 CV-matchning – {date_str}</h2>
      <p>Hittade <strong>{len(matches)}</strong> potentiella uppdrag:</p>
      {rows}
      <hr style="margin-top:32px;">
      <p style="color:#999; font-size:12px;">Genererad automatiskt av cv-matcher · GitHub Actions</p>
    </body></html>"""


# ── Skicka mejl via Microsoft Graph sendMail ────────────────────────────────
def send_email(html: str, num_matches: int) -> bool:
    """Skickar mejlet via samma Azure-app som läser inboxen.
    Returnerar False (utan att krascha) om obligatoriska värden saknas."""
    if not EMAIL_TO or not MAILBOX_UPN:
        print("⚠️  EMAIL_TO eller MAILBOX_UPN saknas — hoppar över mejlutskick.")
        return False

    token = get_graph_token()
    send_mail(
        token=token,
        from_upn=MAILBOX_UPN,
        to=EMAIL_TO,
        subject=f"🎯 CV-matchning: {num_matches} uppdrag hittade",
        html_body=html,
    )
    print(f"✅ Rapport skickad till {EMAIL_TO} (via Graph sendMail)")
    return True


def save_report_to_file(html: str, path: str = TEST_REPORT_PATH) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"💾 HTML-rapport sparad: {path}")
    return path


# ── Main ─────────────────────────────────────────────────────────────────────
def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="CV-matcher som läser mejl från Office 365 och matchar mot CV via Claude."
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Testläge: hoppar över Graph API och kör mot hårdkodade exempelmejl. "
             "Sparar alltid rapporten till test_report.html. SMTP körs bara om creds finns.",
    )
    parser.add_argument(
        "--no-email",
        action="store_true",
        help="Säker körning: kör hela analysen mot riktiga mejl men SKIPPA SMTP-utskick. "
             "Rapporten sparas alltid till test_report.html för manuell granskning. "
             "Använd detta vid första riktiga körningen för att verifiera resultatet innan mail skickas.",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    if args.test:
        print("🧪 Testläge — använder TEST_EMAILS istället för Graph API")
        emails = TEST_EMAILS
    else:
        print("📬 Hämtar mejl från Office 365...")
        token  = get_graph_token()
        emails = fetch_emails(token)
    print(f"   Hittade {len(emails)} mejl")

    if len(emails) > MAX_EMAILS_PER_RUN:
        print(f"   ⚠️  Begränsar till MAX_EMAILS_PER_RUN={MAX_EMAILS_PER_RUN} "
              f"(hoppar över {len(emails) - MAX_EMAILS_PER_RUN} st).")
        emails = emails[:MAX_EMAILS_PER_RUN]
    print(f"   Analyserar {len(emails)} mejl...")

    matches = []
    skipped_noise = 0
    # Slice 0: observation av kandidat-länkdomäner i HTML-bodies.
    # Inga HTTP-anrop görs; bara hostnames samlas så vi kan se över tid
    # vilka externa annonskällor som dyker upp i jobbmejl.
    all_candidate_domains: list[str] = []
    emails_with_candidates = 0
    for email in emails:
        subject = email.get("subject", "?")
        print(f"   Analyserar: {subject[:60]}")

        # Plocka kandidatdomäner från råa HTML-body innan den strippas.
        # Körs för ALLA mejl (även prefiltrerade) — observation, ingen påverkan.
        raw_body = email.get("body", {}).get("content", "") or ""
        candidate_domains = extract_candidate_domains(raw_body)
        if candidate_domains:
            emails_with_candidates += 1
            print(f"   🔗 candidates: {', '.join(candidate_domains)}")
            for d in candidate_domains:
                if d not in all_candidate_domains:
                    all_candidate_domains.append(d)

        # Billig lokal prefilter — undvik onödiga Claude-anrop
        skip, reason = is_likely_noise(email)
        if skip:
            print(f"   ⏭  Hoppar (prefilter: {reason}) — ingen API-kostnad")
            skipped_noise += 1
            continue

        try:
            result = match_with_claude(email)
        except BudgetExceeded as e:
            print(f"   🛑 Budgetskydd: {e}")
            print(f"   Avbryter analys efter {len(matches)} matchningar för att skydda kostnaden.")
            break
        except Exception as e:
            print(f"   ⚠️  Fel vid Claude-anrop: {type(e).__name__}: {e}")
            continue
        if result:
            print(f"   → Uppdrag! Poäng: {result['poang']}/10  (CV: {result['cv_used']})")
            matches.append(result)
        else:
            print(f"   → Inte relevant, hoppar över")

    # Slice 0 enrichment-observation: bara loggning, inget hämtas.
    if all_candidate_domains:
        print(
            f"\n🔗 Found candidate job links: {', '.join(all_candidate_domains)}  "
            f"({emails_with_candidates}/{len(emails)} mejl hade kandidatlänkar)"
        )
    else:
        print(f"\n🔗 No candidate job links found in {len(emails)} mejl.")

    # No-op-väg: inga matchningar = ingen rapport och inget mejl.
    if not matches:
        print("\n📭 No relevant job emails found — skipping Claude analysis and report send")
        print(f"   ({len(emails)} mejl hämtade, {skipped_noise} prefiltrerade, 0 uppdrag identifierade)")
        print_run_summary()
        return

    html = build_report(matches)

    if args.test or args.no_email:
        save_report_to_file(html)

    if args.no_email:
        print("📭 --no-email: hoppar över mejlutskick (rapport sparad lokalt för granskning).")
    else:
        send_email(html, len(matches))

    print_run_summary()


if __name__ == "__main__":
    main()

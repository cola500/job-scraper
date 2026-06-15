"""
market_analysis.py
Hämtar jobbannonser från Jobtech + LinkedIn, analyserar marknadstrender
och jämför mot Johans båda CV-versioner (PL + RTE). Skickar en veckorapport.

Användning:
    python market_analysis.py            # Normalt läge — kräver alla secrets
    python market_analysis.py --test     # Testläge — hoppar över Jobtech/LinkedIn,
                                         # använder TEST_ADS, sparar HTML lokalt
"""

import argparse
import json
import os
import re
import sys
import time
import requests
from bs4 import BeautifulSoup
from datetime import datetime
from zoneinfo import ZoneInfo

from claude_client import (
    call_claude,
    print_call_summary,
    print_run_summary,
    BudgetExceeded,
)
from graph_client import get_graph_token, send_mail

# Läs .env automatiskt om python-dotenv finns. I GitHub Actions injiceras
# secrets direkt som env vars, så där behövs det inte.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ── Konfiguration ────────────────────────────────────────────────────────────
# Valfria på modulnivå så --test fungerar utan secrets.
EMAIL_TO    = os.environ.get("EMAIL_TO",    "")
# Mailbox som skickar mejlet (Graph sendMail kräver explicit from-UPN).
MAILBOX_UPN = os.environ.get("MAILBOX_UPN", EMAIL_TO)

# Default-söktermerna matchar Johans roller. Kan överstyras via GitHub Secret.
SEARCH_TERMS_RAW  = os.environ.get(
    "SEARCH_TERMS",
    "projektledare,release train engineer,delivery manager,uppdragsledare,RTE,scrum master"
)
SEARCH_TERMS = [t.strip() for t in SEARCH_TERMS_RAW.split(",") if t.strip()]

# Project root — funkar både när filen ligger i root och i src/.
PROJECT_ROOT     = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) \
                   if os.path.basename(os.path.dirname(os.path.abspath(__file__))) == "src" \
                   else os.path.dirname(os.path.abspath(__file__))
DATA_DIR         = os.path.join(PROJECT_ROOT, "data")
REPORTS_DIR      = os.path.join(PROJECT_ROOT, "reports")
TEST_REPORT_PATH = os.path.join(REPORTS_DIR, "test_market_report.html")

# Modell — overridbar via env. Globala budget-cap finns i claude_client.py.
CLAUDE_MODEL          = os.environ.get("CLAUDE_MODEL", "claude-sonnet-4-20250514")
# Hur många annonser som skickas till Claude per körning. Påverkar input-kostnad
# linjärt. 40 är default — räcker för att fånga marknadsbilden utan att blåsa upp.
MAX_ADS_PER_ANALYSIS  = int(os.environ.get("MAX_ADS_PER_ANALYSIS",  "40"))
# Maxlängd på varje annons-text (chars). Långa annonser tar lätt 2000+ tkn var.
MAX_AD_DESC_CHARS     = int(os.environ.get("MAX_AD_DESC_CHARS",     "1500"))

# Användarvända tider i svensk lokal tid. ZoneInfo hanterar DST automatiskt
# (CET/CEST) — ingen hårdkodad offset. Actions kör i UTC internt.
STOCKHOLM_TZ = ZoneInfo("Europe/Stockholm")


# ── Läs in båda CV-versionerna från data/-katalogen ────────────────────────
def _read(filename: str) -> str:
    with open(os.path.join(DATA_DIR, filename), "r", encoding="utf-8") as f:
        return f.read()

CV_PL  = _read("cv_pl.md")   # Projektledare / Uppdragsledare
CV_RTE = _read("cv_rte.md")  # Release Train Engineer / Delivery Manager

RTE_KEYWORDS = [
    "rte", "release train", "safe", "scaled agile", "agile release",
    "art", "delivery manager", "scrum master", "chief scrum",
    "pi planning", "lean agile", "agilt tåg",
]

# Pre-kompilerad regex med \b word boundaries — se match.py för förklaring.
_RTE_PATTERNS = [
    re.compile(rf"\b{re.escape(kw)}\b", re.IGNORECASE)
    for kw in RTE_KEYWORDS
]


def select_cv(text: str) -> tuple[str, str]:
    """Väljer rätt CV-version baserat på textens innehåll.
    Används inte i main() (där kör vi båda), men finns för konsekvens
    med match.py och för framtida per-annons-logik. Matchar nyckelord
    som hela ord/fraser, inte som substrings."""
    if any(p.search(text) for p in _RTE_PATTERNS):
        return CV_RTE, "RTE/Delivery Manager"
    return CV_PL, "Projektledare"


HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}


# ── Testdata för --test-läge ────────────────────────────────────────────────
TEST_ADS = [
    {
        "title":       "Release Train Engineer till stort SAFe-program",
        "employer":    "Fordonsbolaget AB",
        "description": "Vi söker en RTE för ett ART med 7 team. Du leder PI Planning, "
                       "hanterar beroenden och coachar Scrum Masters. SAFe RTE-cert krav.",
        "source":      "Jobtech/Platsbanken",
    },
    {
        "title":       "Senior Projektledare digitalisering",
        "employer":    "Myndigheten X",
        "description": "Erfaren PL till 18-månadersuppdrag inom digitalisering. "
                       "Ansvar för budget, tidplan och stakeholder-kommunikation. "
                       "IPMA eller PMP krav. 10+ års erfarenhet.",
        "source":      "Jobtech/Platsbanken",
    },
    {
        "title":       "Delivery Manager — Scaled Agile",
        "employer":    "TechBolaget",
        "description": "Delivery Manager för en växande tribe. Ansvar för leveransflöde, "
                       "OKR-uppföljning, agil coaching. Erfarenhet av SAFe eller LeSS önskvärt.",
        "source":      "LinkedIn",
    },
    {
        "title":       "Scrum Master / Agile Coach",
        "employer":    "Telekomjätten",
        "description": "SM för 2 produktteam. Faciliterar ceremonier, coachar i agila "
                       "principer, jobbar med ledningsgruppen på portföljnivå. CSM krav.",
        "source":      "LinkedIn",
    },
    {
        "title":       "Uppdragsledare offentlig sektor",
        "employer":    "Konsultbyrån",
        "description": "Vi söker en uppdragsledare för ramavtal hos kommuner och regioner. "
                       "Erfarenhet av offentlig upphandling och leveransstyrning är ett krav.",
        "source":      "Jobtech/Platsbanken",
    },
]


# ── Jobtech API ──────────────────────────────────────────────────────────────
def fetch_jobtech(query: str, limit: int = 15) -> list[dict]:
    """Hämtar annonser från Arbetsförmedlingens öppna API."""
    url = "https://jobsearch.api.jobtechdev.se/search"
    params = {"q": query, "limit": limit, "offset": 0}
    try:
        resp = requests.get(url, params=params, timeout=10)
        resp.raise_for_status()
        hits = resp.json().get("hits", [])
        return [
            {
                "title":       h.get("headline", ""),
                "employer":    h.get("employer", {}).get("name", ""),
                "description": h.get("description", {}).get("text", "")[:MAX_AD_DESC_CHARS],
                "source":      "Jobtech/Platsbanken",
            }
            for h in hits
        ]
    except Exception as e:
        print(f"  ⚠️  Jobtech-fel för '{query}': {e}")
        return []


# ── LinkedIn (publik guest-API) ───────────────────────────────────────────────
def fetch_linkedin(query: str, limit: int = 10) -> list[dict]:
    """Hämtar annonser från LinkedIns publika jobbsida (ingen inloggning krävs)."""
    url = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
    params = {"keywords": query, "location": "Sverige", "start": 0}
    results = []
    try:
        resp = requests.get(url, params=params, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        cards = soup.find_all("li", limit=limit)
        for card in cards:
            title    = card.find("h3")
            company  = card.find("h4")
            desc_tag = card.find("p")
            results.append({
                "title":       title.get_text(strip=True)   if title    else "",
                "employer":    company.get_text(strip=True) if company  else "",
                "description": desc_tag.get_text(strip=True) if desc_tag else "",
                "source":      "LinkedIn",
            })
    except Exception as e:
        print(f"  ⚠️  LinkedIn-fel för '{query}': {e}")
    return results


# ── Samla alla annonser ──────────────────────────────────────────────────────
def collect_all_ads() -> list[dict]:
    all_ads = []
    seen = set()
    for term in SEARCH_TERMS:
        print(f"  🔍 Söker: {term}")
        ads = fetch_jobtech(term, limit=15) + fetch_linkedin(term, limit=8)
        for ad in ads:
            key = (ad["title"].lower(), ad["employer"].lower())
            if key not in seen and ad["title"]:
                seen.add(key)
                all_ads.append(ad)
        time.sleep(1)  # Var snäll mot APIerna
    print(f"  📋 Totalt {len(all_ads)} unika annonser insamlade")
    return all_ads


# ── Claude-analys ────────────────────────────────────────────────────────────
def analyze_with_claude(ads: list[dict]) -> dict:
    """Skickar alla annonser + båda CV-versionerna till Claude i ETT anrop.
    Returnerar en jämförelse mellan PL- och RTE-positionering.
    (ANTHROPIC_API_KEY-validering sker i claude_client.call_claude.)"""
    ads_text = "\n\n---\n\n".join(
        f"Titel: {a['title']}\nArbetsgivare: {a['employer']}\nKälla: {a['source']}\n{a['description'][:MAX_AD_DESC_CHARS]}"
        for a in ads[:MAX_ADS_PER_ANALYSIS]
    )

    prompt = f"""Du är en karriärstrateg och marknadsanalytiker. Analysera dessa jobbannonser
och jämför mot KANDIDATENS TVÅ CV-versioner. Kandidaten har två positioneringar
och vill veta vilken som matchar marknaden bäst just nu.

JOBBANNONSER ({len(ads)} st):
{ads_text}

CV A — Projektledare/Uppdragsledare:
{CV_PL}

CV B — RTE/Delivery Manager:
{CV_RTE}

Svara ENBART med ett JSON-objekt (inga backticks, ingen förklaring):
{{
  "marknadsinsikt": "<2-3 meningar om marknadsläget just nu>",
  "certifieringar_i_trend": ["...", "..."],
  "verktyg_i_trend": ["...", "..."],
  "som_pl": {{
    "matchningsgrad": <0-100>,
    "top_kompetenser": [
      {{"kompetens": "...", "frekvens": <antal>, "har_kandidaten": true/false}}
    ],
    "styrkor": ["...", "..."],
    "luckor": [
      {{"lucka": "...", "prioritet": "hög/medel/låg", "aktion": "..."}}
    ],
    "cv_rekommendationer": ["...", "..."]
  }},
  "som_rte": {{
    "matchningsgrad": <0-100>,
    "top_kompetenser": [
      {{"kompetens": "...", "frekvens": <antal>, "har_kandidaten": true/false}}
    ],
    "styrkor": ["...", "..."],
    "luckor": [
      {{"lucka": "...", "prioritet": "hög/medel/låg", "aktion": "..."}}
    ],
    "cv_rekommendationer": ["...", "..."]
  }}
}}

Regler:
- top_kompetenser: max 10 per CV — de mest efterfrågade kompetenserna för respektive roll
- luckor: max 5 per CV — konkreta och åtgärdbara
- styrkor: max 5 per CV — vad kandidaten har som marknaden vill ha
- cv_rekommendationer: 3-5 per CV — konkreta förändringar för det specifika CV:t
- matchningsgrad: hur väl just det CV:t matchar de annonser som är relevanta för rollen
- marknadsinsikt, certifieringar_i_trend, verktyg_i_trend: gemensamma över hela ads-poolen
"""

    text, stats = call_claude(
        model=CLAUDE_MODEL,
        prompt=prompt,
        max_tokens=3500,
        timeout=90,
    )
    print_call_summary(stats, label="marknadsanalys")
    text = text.strip()
    text = text.replace("```json", "").replace("```", "").strip()
    return json.loads(text)


# ── HTML-rapport ─────────────────────────────────────────────────────────────
def _color_for_match(matchgrad: int) -> str:
    if matchgrad >= 70: return "#2d7a2d"
    if matchgrad >= 40: return "#b8860b"
    return "#c0392b"


def _render_cv_section(cv_data: dict, cv_label: str) -> str:
    """Renderar en sektion för en specifik CV-positionering inom analysen."""
    matchgrad = cv_data.get("matchningsgrad", 0)
    color     = _color_for_match(matchgrad)

    komp_rows = ""
    for k in cv_data.get("top_kompetenser", []):
        icon = "✅" if k.get("har_kandidaten") else "❌"
        bg   = "#f0fff0" if k.get("har_kandidaten") else "#fff5f5"
        komp_rows += f"""
        <tr style="background:{bg};">
          <td style="padding:8px 12px;">{icon} {k['kompetens']}</td>
          <td style="padding:8px 12px; text-align:center; color:#666;">{k.get('frekvens','?')} annonser</td>
        </tr>"""

    luckor_html = ""
    for l in cv_data.get("luckor", []):
        prio   = l.get("prioritet", "medel")
        pcolor = {"hög": "#c0392b", "medel": "#e67e22", "låg": "#27ae60"}.get(prio, "#888")
        luckor_html += f"""
        <div style="border-left:4px solid {pcolor}; padding:10px 14px; margin-bottom:10px; background:#fafafa; border-radius:0 6px 6px 0;">
          <strong>{l['lucka']}</strong>
          <span style="float:right; color:{pcolor}; font-size:12px; font-weight:bold;">{prio.upper()}</span>
          <div style="color:#555; margin-top:4px; font-size:14px;">→ {l.get('aktion','')}</div>
        </div>"""

    rek_html = "".join(
        f"<li style='margin-bottom:6px;'>{r}</li>"
        for r in cv_data.get("cv_rekommendationer", [])
    )
    styrkor_html = "".join(
        f"<span style='background:#e8f5e9; color:#2d7a2d; padding:4px 10px; border-radius:12px; margin:3px; display:inline-block;'>{s}</span>"
        for s in cv_data.get("styrkor", [])
    )

    return f"""
    <section style="border:2px solid {color}; border-radius:10px; padding:20px; margin-bottom:32px;">
      <h2 style="margin-top:0; color:{color};">{cv_label}</h2>

      <div style="background:#f8f8f8; border-radius:10px; padding:16px; margin-bottom:20px; text-align:center;">
        <div style="font-size:42px; font-weight:bold; color:{color};">{matchgrad}%</div>
        <div style="color:#555;">Matchning mot marknaden</div>
      </div>

      <h3>🎯 Mest efterfrågade kompetenser</h3>
      <table style="width:100%; border-collapse:collapse; margin-bottom:20px;">
        <tr style="background:#f0f0f0;">
          <th style="padding:8px 12px; text-align:left;">Kompetens</th>
          <th style="padding:8px 12px; text-align:center;">Efterfrågan</th>
        </tr>
        {komp_rows}
      </table>

      <h3>💪 Dina styrkor</h3>
      <div style="margin-bottom:20px;">{styrkor_html}</div>

      <h3>🔧 Identifierade luckor</h3>
      <div style="margin-bottom:20px;">{luckor_html}</div>

      <h3>✏️ CV-rekommendationer</h3>
      <ul style="margin-bottom:20px;">{rek_html}</ul>
    </section>"""


def build_report(analysis: dict, num_ads: int) -> str:
    """Bygger jämförande HTML-rapport från en analys som innehåller båda CV-perspektiven."""
    date_str = datetime.now(STOCKHOLM_TZ).strftime("%d %b %Y")
    pl_data  = analysis.get("som_pl", {})
    rte_data = analysis.get("som_rte", {})
    pl_mg    = pl_data.get("matchningsgrad", 0)
    rte_mg   = rte_data.get("matchningsgrad", 0)
    winner   = "Projektledare" if pl_mg >= rte_mg else "RTE/Delivery Manager"
    diff     = abs(pl_mg - rte_mg)

    summary = (
        f"Som <strong>{winner}</strong> matchar du marknaden bäst denna vecka "
        f"({max(pl_mg, rte_mg)}% vs {min(pl_mg, rte_mg)}% — skillnad {diff} procentenheter)."
        if diff > 5 else
        f"Jämn matchning denna vecka: {pl_mg}% som PL vs {rte_mg}% som RTE."
    )

    cert_html    = ", ".join(analysis.get("certifieringar_i_trend", [])) or "–"
    verktyg_html = ", ".join(analysis.get("verktyg_i_trend", [])) or "–"

    return f"""<!DOCTYPE html>
<html lang="sv">
<head>
  <meta charset="utf-8">
  <title>Marknadsanalys {date_str}</title>
</head>
<body style="font-family:sans-serif; max-width:780px; margin:auto; padding:24px; color:#333;">

  <h1 style="margin-bottom:4px;">📊 Marknadsanalys – {date_str}</h1>
  <p style="color:#666; margin-top:0;">Baserad på {num_ads} annonser från Jobtech & LinkedIn</p>

  <div style="background:#fffbe6; border:1px solid #ffe58f; border-radius:8px; padding:16px; margin-bottom:24px;">
    <strong>🏆 Sammanfattning</strong>
    <p style="margin:6px 0 0;">{summary}</p>
  </div>

  <div style="background:#e8f4fd; border-radius:8px; padding:16px; margin-bottom:32px;">
    <strong>💡 Marknadsläget just nu</strong>
    <p style="margin:8px 0 0;">{analysis.get('marknadsinsikt','')}</p>
  </div>

  {_render_cv_section(pl_data,  "Som Projektledare")}
  {_render_cv_section(rte_data, "Som RTE/Delivery Manager")}

  <section style="background:#fafafa; border-radius:8px; padding:16px; margin-bottom:24px;">
    <h3 style="margin-top:0;">📈 Trender (gemensamt)</h3>
    <p><strong>Certifieringar:</strong> {cert_html}</p>
    <p><strong>Verktyg & system:</strong> {verktyg_html}</p>
  </section>

  <hr style="margin-top:32px;">
  <p style="color:#999; font-size:12px;">
    Genererad automatiskt av cv-matcher · GitHub Actions · Veckoanalys
  </p>
</body></html>"""


# ── Skicka mejl via Microsoft Graph sendMail ────────────────────────────────
def send_email(html: str, pl_mg: int, rte_mg: int) -> bool:
    """Skickar mejlet via samma Azure-app som match.py använder.
    Returnerar False (utan att krascha) om obligatoriska värden saknas."""
    if not EMAIL_TO or not MAILBOX_UPN:
        print("⚠️  EMAIL_TO eller MAILBOX_UPN saknas — hoppar över mejlutskick.")
        return False

    week = datetime.now(STOCKHOLM_TZ).isocalendar()[1]
    token = get_graph_token()
    send_mail(
        token=token,
        from_upn=MAILBOX_UPN,
        to=EMAIL_TO,
        subject=f"📊 Marknadsanalys v.{week} – PL: {pl_mg}% / RTE: {rte_mg}%",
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
        description="Veckovis marknadsanalys: jämför Johans båda CV-versioner mot marknaden."
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Testläge: hoppar över Jobtech/LinkedIn och använder TEST_ADS. "
             "Sparar alltid rapporten till test_market_report.html.",
    )
    parser.add_argument(
        "--no-email",
        action="store_true",
        help="Säker körning: gör analysen mot riktiga annonser men SKIPPA mejlutskick. "
             "Rapporten sparas till test_market_report.html för manuell granskning.",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    print(f"🕒 Generated: {datetime.now(STOCKHOLM_TZ).strftime('%Y-%m-%d %H:%M %Z')}")

    if args.test:
        print("🧪 Testläge — använder TEST_ADS istället för Jobtech/LinkedIn")
        ads = TEST_ADS
    else:
        print("🔍 Samlar annonser...")
        ads = collect_all_ads()

    if not ads:
        print("⚠️  Inga annonser hittades, avslutar.")
        return

    print(f"🤖 Analyserar {len(ads)} annonser mot båda CV-versionerna (ett anrop)...")
    try:
        analysis = analyze_with_claude(ads)
    except BudgetExceeded as e:
        print(f"🛑 Budgetskydd: {e}")
        print("   Avbryter — ingen rapport genereras.")
        print_run_summary()
        return

    pl_mg  = analysis.get("som_pl",  {}).get("matchningsgrad", 0)
    rte_mg = analysis.get("som_rte", {}).get("matchningsgrad", 0)
    print(f"📊 PL: {pl_mg}% / RTE: {rte_mg}%")

    html = build_report(analysis, len(ads))

    if args.test or args.no_email:
        save_report_to_file(html)

    if args.no_email:
        print("📭 --no-email: hoppar över mejlutskick (rapport sparad lokalt).")
    else:
        send_email(html, pl_mg, rte_mg)
    print_run_summary()


if __name__ == "__main__":
    main()

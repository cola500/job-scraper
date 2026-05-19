"""
Slice 0 av "full description enrichment": bara OBSERVATION.

Extraherar kandidat-länkdomäner från HTML-mailbodies så vi kan se vilka
externa källor som finns i jobbmejl över tid. Inga HTTP-anrop görs, inga
fulla URL:er eller query-strings sparas — endast hostname.

Tracking-, unsubscribe- och mailto-länkar filtreras bort så att summaryn
reflekterar potentiella ANNONSKÄLLOR, inte mail-infrastruktur.
"""

from urllib.parse import urlsplit
from bs4 import BeautifulSoup


# Domän-substring som nästan alltid är mail-tracking/klick-redirect, aldrig en
# äkta annonslänk. Konservativt — bättre att missa en udda än att förorena
# observationsdatan med list-manage-spam.
_TRACKING_DOMAIN_MARKERS = [
    "list-manage",        # Mailchimp
    "click.",             # generisk klick-redirect (click.linkedin.com, click.email.…)
    "links.",             # SendGrid m.fl.
    "email.",             # email.indeed.com, email.brainville.se — redirect-domäner
    "mandrill",
    "sendgrid",
    "mailgun",
    "t.co",               # Twitter wrap
    "bit.ly",             # generisk shortener
    "lnkd.in",            # LinkedIn shortener
    "linkedin.com/comm/", # LinkedIn email-tracking (inte den vanliga jobs-pathen)
    "go.pardot.com",
    "amzn.to",
    "trk.",
    "tracking.",
]

# Markörer i href ELLER anchor-text som indikerar opt-out/unsubscribe.
_UNSUB_MARKERS = [
    "unsubscribe",
    "opt-out", "opt_out", "optout",
    "manage-preferences", "manage_preferences",
    "email-preferences", "email_preferences",
    "avregistrera",
    "avsluta-prenumeration", "avsluta prenumeration",
]


def _is_safe_link(href: str, anchor_text: str) -> bool:
    """True om länken är en kandidat värd att logga som annonskälla."""
    h = (href or "").lower().strip()
    a = (anchor_text or "").lower()

    if not h.startswith(("http://", "https://")):
        return False  # mailto:, tel:, javascript:, #anchor osv.

    for marker in _TRACKING_DOMAIN_MARKERS:
        if marker in h:
            return False

    for marker in _UNSUB_MARKERS:
        if marker in h or marker in a:
            return False

    return True


def extract_candidate_domains(html_body: str) -> list[str]:
    """Plocka unika hostnames från <a href>-länkar i ett HTML-mail.

    Inga fulla URL:er returneras — bara hostname. Tracking/unsubscribe
    filtreras bort. Ordningen är "första förekomsten i mailet"
    så att en eventuell topp-kandidat kommer först.
    """
    if not html_body:
        return []
    # Snabb kortsluten path: ingen anchor → ingen anledning att parsa
    low = html_body.lower()
    if "<a " not in low and "href=" not in low:
        return []

    soup = BeautifulSoup(html_body, "html.parser")
    domains: list[str] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        text = a.get_text(" ", strip=True)
        if not _is_safe_link(href, text):
            continue
        host = (urlsplit(href).hostname or "").lower()
        if not host or host in seen:
            continue
        seen.add(host)
        domains.append(host)
    return domains


def _validate_extract() -> bool:
    """Smoke-test. Kör med:
        PYTHONPATH=src .venv/bin/python -c "import enrich; assert enrich._validate_extract()"
    """
    cases: list[tuple[str, list[str], str]] = [
        ("<a href='https://www.teamtailor.com/jobs/12345'>Apply</a>",
         ["www.teamtailor.com"],
         "enkel jobblänk passerar"),
        ("<a href='https://jobs.cinode.com/abc/123?utm_source=mail'>Läs mer</a>",
         ["jobs.cinode.com"],
         "querystring ignoreras, hostname returneras"),
        ("<a href='https://example.list-manage.com/track/click?u=foo'>click</a>",
         [],
         "Mailchimp tracking filtreras"),
        ("<a href='https://click.email.indeed.com/?r=x'>se jobbet</a>",
         [],
         "click.email.* tracking filtreras"),
        ("<a href='https://example.com/unsubscribe?id=42'>X</a>",
         [],
         "unsubscribe-href filtreras"),
        ("<a href='https://example.com/x'>Unsubscribe here</a>",
         [],
         "unsubscribe-anchor filtreras"),
        ("<a href='https://example.com/x'>Avregistrera</a>",
         [],
         "svensk avregistrera-anchor filtreras"),
        ("<a href='mailto:rekryterare@bolag.se'>maila</a>",
         [],
         "mailto-länk skippas"),
        ("<a href='tel:+46700000000'>ring</a>",
         [],
         "tel-länk skippas"),
        ("<a href='https://www.linkedin.com/comm/jobs/view/123'>view</a>",
         [],
         "linkedin.com/comm tracking-path skippas"),
        ("<a href='https://www.linkedin.com/jobs/view/4321'>View job</a>",
         ["www.linkedin.com"],
         "linkedin.com/jobs (ej comm-path) passerar"),
        ("Body utan länkar alls",
         [],
         "ingen <a>-tagg → tom lista"),
        ("",
         [],
         "tom body → tom lista"),
        ("<a href='https://cinode.com/u/1'>x</a><a href='https://cinode.com/u/2'>y</a>",
         ["cinode.com"],
         "samma domän dedupliceras"),
        ("<a href='https://a.se/1'>a</a><a href='https://b.se/1'>b</a>",
         ["a.se", "b.se"],
         "ordning bevaras"),
        ("<a href='https://arbetsformedlingen.se/platsbanken/annonser/12345'>Visa annonsen</a>",
         ["arbetsformedlingen.se"],
         "AF platsbanken passerar"),
    ]
    fails = 0
    for html, expected, desc in cases:
        got = extract_candidate_domains(html)
        ok = got == expected
        mark = "✓" if ok else "✗ FEL"
        if not ok:
            fails += 1
        print(f"   {mark}  {desc}: got={got} want={expected}")
    print(f"\n{'   ✅ Alla passerade' if fails == 0 else f'   ❌ {fails} fel'}")
    return fails == 0


if __name__ == "__main__":
    import sys
    sys.exit(0 if _validate_extract() else 1)

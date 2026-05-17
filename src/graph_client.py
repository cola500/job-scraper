"""
Wrapper kring Microsoft Graph API för:
- Hämtning av access token via client_credentials (app-only flow)
- Skickande av HTML-mejl via /sendMail-endpointen

Krävs Azure AD app-registrering med:
- Application permission: Mail.Read   (för match.py att läsa mejl)
- Application permission: Mail.Send   (för att skicka rapporter)
- "Grant admin consent" på båda

Env vars (alla obligatoriska för Graph-anrop):
- MS_CLIENT_ID
- MS_TENANT_ID
- MS_CLIENT_SECRET
"""

import os
import requests


def get_graph_token() -> str:
    """Hämtar en access token från Azure AD via client_credentials."""
    client_id     = os.environ.get("MS_CLIENT_ID")
    tenant_id     = os.environ.get("MS_TENANT_ID")
    client_secret = os.environ.get("MS_CLIENT_SECRET")

    missing = [name for name, val in {
        "MS_CLIENT_ID":     client_id,
        "MS_TENANT_ID":     tenant_id,
        "MS_CLIENT_SECRET": client_secret,
    }.items() if not val]
    if missing:
        raise RuntimeError(
            f"Microsoft Graph-secrets saknas: {', '.join(missing)}. "
            "Sätt dem i .env eller GitHub Secrets."
        )

    url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
    resp = requests.post(
        url,
        data={
            "grant_type":    "client_credentials",
            "client_id":     client_id,
            "client_secret": client_secret,
            "scope":         "https://graph.microsoft.com/.default",
        },
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def send_mail(
    *,
    token:     str,
    from_upn:  str,
    to:        str,
    subject:   str,
    html_body: str,
    save_to_sent_items: bool = True,
) -> None:
    """Skickar ett HTML-mejl via Microsoft Graph sendMail.

    Använder client_credentials-flow → URL:en pekar på den specifika
    mailbox vi skickar AS (samma som vår MAILBOX_UPN).

    Höjer requests.HTTPError vid 4xx/5xx. Vid 202 Accepted = OK.
    """
    if not from_upn:
        raise RuntimeError("from_upn saknas — sätt MAILBOX_UPN i .env eller GitHub Secrets.")
    if not to:
        raise RuntimeError("to saknas — sätt EMAIL_TO i .env eller GitHub Secrets.")

    url = f"https://graph.microsoft.com/v1.0/users/{from_upn}/sendMail"
    resp = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type":  "application/json",
        },
        json={
            "message": {
                "subject":      subject,
                "body":         {"contentType": "HTML", "content": html_body},
                "toRecipients": [{"emailAddress": {"address": to}}],
            },
            "saveToSentItems": save_to_sent_items,
        },
        timeout=30,
    )
    resp.raise_for_status()  # 202 Accepted vid lyckad send

"""
Wrapper kring Anthropic Messages API med token-tracking, kostnads-uppskattning
och budgetskydd. Används av match.py och market_analysis.py.

Användning:
    from claude_client import call_claude, print_run_summary, BudgetExceeded

    text, stats = call_claude(model="claude-sonnet-4-20250514", prompt=p, max_tokens=1000)
    print_run_summary()

Budgetskydd:
    Sätts via env vars (defaultar konservativt). Höjer BudgetExceeded innan
    anropet om ackumulerad kostnad eller antal anrop skulle överskrida cap.

Priser:
    USD per miljon tokens (input, output). Uppdatera när Anthropic ändrar.
"""

import os
import requests
from dataclasses import dataclass, field

# ── Priser (USD per 1M tokens) ──────────────────────────────────────────────
PRICING: dict[str, tuple[float, float]] = {
    # Claude 4-generationen — alla Sonnet 4.x har samma prislapp
    "claude-sonnet-4-20250514":  (3.0, 15.0),
    "claude-sonnet-4-6":         (3.0, 15.0),
    "claude-haiku-4-5-20251001": (1.0,  5.0),
    "claude-haiku-4-5":          (1.0,  5.0),
    "claude-opus-4-7":           (5.0, 25.0),
}

# ── Budget-tak (env vars med säkra defaults) ────────────────────────────────
MAX_API_CALLS_PER_RUN          = int(  os.environ.get("MAX_API_CALLS_PER_RUN",          "50"))
MAX_ESTIMATED_COST_USD_PER_RUN = float(os.environ.get("MAX_ESTIMATED_COST_USD_PER_RUN", "0.25"))


class BudgetExceeded(Exception):
    """Höjs INNAN ett anrop skulle överskrida budget eller call-tak."""


@dataclass
class CallStats:
    model:                 str
    input_tokens:          int     # Icke-cachade input-tokens (volle pris)
    output_tokens:         int
    cost_usd:              float
    cache_creation_tokens: int = 0 # Skrevs till cache denna körning (1.25× input-pris)
    cache_read_tokens:     int = 0 # Lästes från cache denna körning (0.1× input-pris)
    estimated:             bool = False  # True om usage saknades i API-svaret


@dataclass
class RunStats:
    calls: list[CallStats] = field(default_factory=list)

    @property
    def total_calls(self) -> int:           return len(self.calls)
    @property
    def total_input(self) -> int:           return sum(c.input_tokens          for c in self.calls)
    @property
    def total_output(self) -> int:          return sum(c.output_tokens         for c in self.calls)
    @property
    def total_cache_write(self) -> int:     return sum(c.cache_creation_tokens for c in self.calls)
    @property
    def total_cache_read(self) -> int:      return sum(c.cache_read_tokens     for c in self.calls)
    @property
    def total_cost_usd(self) -> float:      return sum(c.cost_usd              for c in self.calls)


# Modul-global tracker. Reset via reset_run() om du kör i samma process flera gånger.
_run = RunStats()


def _estimate_cost(
    model:          str,
    input_tokens:   int,
    output_tokens:  int,
    cache_creation: int = 0,
    cache_read:     int = 0,
) -> float:
    """Beräknar kostnad inkl. prompt caching.
    Cache write: 1.25× input-pris. Cache read: 0.1× input-pris."""
    if model not in PRICING:
        return 0.0
    in_rate, out_rate = PRICING[model]
    return (
        input_tokens   * in_rate
        + cache_creation * in_rate * 1.25
        + cache_read     * in_rate * 0.10
        + output_tokens  * out_rate
    ) / 1_000_000


def call_claude(
    *,
    model: str,
    prompt: str,
    max_tokens: int,
    cache_prefix: str | None = None,
    timeout: int = 60,
) -> tuple[str, CallStats]:
    """Anropa Anthropic Messages API. Returnerar (svarstext, statistik).

    Höjer BudgetExceeded INNAN anropet om:
    - Antal anrop denna körning skulle nå MAX_API_CALLS_PER_RUN, eller
    - Ackumulerad kostnad + worst-case för nästa anrop skulle överskrida
      MAX_ESTIMATED_COST_USD_PER_RUN (worst-case = prompt-tokens + max_tokens output).

    cache_prefix: om angiven läggs den först i meddelandet och markeras med
        cache_control={"type": "ephemeral"}. Måste vara ≥1024 tokens för
        Sonnet/Opus, ≥2048 för Haiku, annars ignorerar Anthropic cachen
        (inga fel, men ingen besparing).
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY saknas — sätt den i .env.")

    if _run.total_calls >= MAX_API_CALLS_PER_RUN:
        raise BudgetExceeded(
            f"Anropstak nått ({_run.total_calls}/{MAX_API_CALLS_PER_RUN}). "
            "Höj MAX_API_CALLS_PER_RUN om detta är förväntat."
        )

    # Worst-case kostnad — något konservativ vid caching (vi vet inte om
    # det blir cache hit eller miss innan vi får svaret).
    total_prompt_chars = len(prompt) + (len(cache_prefix) if cache_prefix else 0)
    est_input_tokens   = max(1, total_prompt_chars // 4)
    worst_case_cost    = _estimate_cost(model, est_input_tokens, max_tokens)
    projected_total    = _run.total_cost_usd + worst_case_cost
    if projected_total > MAX_ESTIMATED_COST_USD_PER_RUN:
        raise BudgetExceeded(
            f"Budgettak nått: ackumulerat ${_run.total_cost_usd:.4f} + "
            f"nästa worst-case ${worst_case_cost:.4f} = ${projected_total:.4f} "
            f"> cap ${MAX_ESTIMATED_COST_USD_PER_RUN:.4f}. "
            "Höj MAX_ESTIMATED_COST_USD_PER_RUN om detta är förväntat."
        )

    # Bygg content. Caching kräver att vi använder multi-block content.
    if cache_prefix:
        content = [
            {"type": "text", "text": cache_prefix, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": prompt},
        ]
    else:
        content = prompt

    resp = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key":         api_key,
            "anthropic-version": "2023-06-01",
            "content-type":      "application/json",
        },
        json={
            "model":      model,
            "max_tokens": max_tokens,
            "messages":   [{"role": "user", "content": content}],
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    data  = resp.json()
    text  = data["content"][0]["text"]
    usage = data.get("usage", {})

    in_tok        = usage.get("input_tokens",                est_input_tokens)
    out_tok       = usage.get("output_tokens",               0)
    cache_create  = usage.get("cache_creation_input_tokens", 0)
    cache_read    = usage.get("cache_read_input_tokens",     0)
    estimated     = "input_tokens" not in usage or "output_tokens" not in usage

    stats = CallStats(
        model=model,
        input_tokens=in_tok,
        output_tokens=out_tok,
        cache_creation_tokens=cache_create,
        cache_read_tokens=cache_read,
        cost_usd=_estimate_cost(model, in_tok, out_tok, cache_create, cache_read),
        estimated=estimated,
    )
    _run.calls.append(stats)
    return text, stats


def print_call_summary(stats: CallStats, label: str = "") -> None:
    """Skriv ut kort kostnadsrad efter ett anrop. Kallas valfritt av anroparen."""
    note   = " (estimerad)" if stats.estimated else ""
    prefix = f"{label} " if label else ""
    cache  = ""
    if stats.cache_creation_tokens:
        cache += f" cache_write={stats.cache_creation_tokens}"
    if stats.cache_read_tokens:
        cache += f" cache_read={stats.cache_read_tokens}"
    print(
        f"   💰 {prefix}{stats.model}: "
        f"in={stats.input_tokens} out={stats.output_tokens}{cache} "
        f"≈${stats.cost_usd:.4f}{note}"
    )


def print_run_summary() -> None:
    """Skriv ut sammanställning för hela körningen. Kallas i main() i slutet."""
    if _run.total_calls == 0:
        print("\n📊 API usage: inga anrop denna körning.")
        return
    any_estimated = any(c.estimated for c in _run.calls)
    estimate_note = " (innehåller uppskattningar — usage saknades i något svar)" if any_estimated else ""

    # Projicerad månadskostnad — antar att samma kostnadsnivå upprepas varje
    # dag (30 dagar/månad). Justera om körningsfrekvensen är annorlunda.
    projected_monthly = _run.total_cost_usd * 30

    print("\n📊 API usage (denna körning):")
    print(f"   - Anrop:                  {_run.total_calls}")
    print(f"   - Input tokens (ocachat): {_run.total_input:,}")
    print(f"   - Cache writes:           {_run.total_cache_write:,}  (1.25× input-pris)")
    print(f"   - Cache reads:            {_run.total_cache_read:,}  (0.10× input-pris)")
    print(f"   - Output tokens:          {_run.total_output:,}")
    print(f"   - Total tokens:           {_run.total_input + _run.total_cache_write + _run.total_cache_read + _run.total_output:,}")
    print(f"   - Dagens kostnad:         ${_run.total_cost_usd:.4f} USD{estimate_note}")
    print(f"   - Projicerad månadskost:  ${projected_monthly:.4f} USD  (× 30 dagar)")
    print(f"   - Budget-tak per körning: ${MAX_ESTIMATED_COST_USD_PER_RUN:.4f} USD "
          f"(återstår: ${MAX_ESTIMATED_COST_USD_PER_RUN - _run.total_cost_usd:.4f})")


def reset_run() -> None:
    """Nollställ run-tracking. Användbart för tester och flerstegs-pipelines."""
    global _run
    _run = RunStats()


def get_run_stats() -> RunStats:
    """Returnerar aktuell run-statistik (read-only användning)."""
    return _run

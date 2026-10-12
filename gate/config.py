"""Gate settings, read once from the environment (.env locally, Fly secrets in production).

The gate is the only PitCrew service that holds secrets, so this is the only file that reads
them. Two rules are enforced here, at startup, before the gate accepts a single request:

1. A live Stripe key stops the process (DESIGN §3: "test mode is enforced in code, not
   promised"). A missing key is allowed: checkout simply stays off (`checkout_ready` is False).
   The same goes for the webhook secret and the Turnstile secret (Day 6): each one missing turns
   checkout OFF, never on without its check.
2. A missing DATABASE_URL stops the process. Without the database there is no audit, and an
   action without an audit row must never happen.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


class ConfigError(SystemExit):
    """Raised at startup for a setting that makes the gate unsafe to run."""


@dataclass(frozen=True)
class Settings:
    database_url: str
    stripe_secret_key: str | None
    deposit_usd: int
    run_budget_usd: float
    inventory_csv: Path
    token_secret: str
    dev_owner_key: str | None  # stand-in for the owner's Supabase login until Day 8
    anthropic_api_key: str     # used ONLY by gate/llm_proxy.py and the gate's own reviewers
    vercel_token: str | None   # used ONLY by gate/executors/deploy.py; None → every deploy fails, saying why
    vercel_project: str        # the ONE dealer site project (DESIGN §5: a re-run updates it, never adds one)
    vercel_team_id: str | None
    crew_url: str              # the crew's PRIVATE address (Fly internal network in production)
    stripe_webhook_secret: str | None  # whsec_…: proves a webhook came from Stripe (DESIGN §3)
    turnstile_secret: str | None       # Cloudflare's bot check on POST /checkout (DESIGN §8)
    site_origin: str                   # the dealer site; Stripe sends the shopper back here
    supabase_url: str | None           # staff login (Day 8). None → staff routes answer 503, never open
    supabase_publishable_key: str | None  # public by design: it only lets someone TRY to log in
    email_api_key: str | None          # Resend (Day 9), used ONLY by gate/executors/email.py; None → every email fails, saying why
    test_inbox: str | None             # the ONE address PitCrew may email (DESIGN §3)
    email_from: str                    # onboarding@resend.dev until the dealer has a domain

    @property
    def checkout_ready(self) -> bool:
        """Checkout opens only when every check it depends on can actually run."""
        return bool(self.stripe_secret_key and self.stripe_webhook_secret and self.turnstile_secret)

    @property
    def stripe_mode(self) -> str:
        if not self.stripe_secret_key:
            return "not_configured"
        return "test" if self.stripe_secret_key.startswith("sk_test_") else "unknown"


def load_settings() -> Settings:
    stripe_key = os.getenv("STRIPE_SECRET_KEY") or None
    if stripe_key and stripe_key.startswith(("sk_live_", "rk_live_")):
        raise ConfigError("refusing to start: STRIPE_SECRET_KEY is a LIVE key. PitCrew runs in test mode only.")
    if stripe_key and not stripe_key.startswith("sk_test_"):
        raise ConfigError("refusing to start: STRIPE_SECRET_KEY must start with sk_test_")

    webhook_secret = os.getenv("STRIPE_WEBHOOK_SECRET") or None
    if webhook_secret and not webhook_secret.startswith("whsec_"):
        raise ConfigError("refusing to start: STRIPE_WEBHOOK_SECRET must start with whsec_")

    database_url = os.getenv("DATABASE_URL", "")
    if not database_url.startswith("postgresql://"):
        raise ConfigError("refusing to start: DATABASE_URL is missing (see .env.example)")

    token_secret = os.getenv("TOKEN_SECRET", "")
    if len(token_secret) < 32:
        raise ConfigError("refusing to start: TOKEN_SECRET must be at least 32 characters")

    anthropic_key = os.getenv("ANTHROPIC_API_KEY", "")
    if not anthropic_key.startswith("sk-ant-"):
        raise ConfigError("refusing to start: ANTHROPIC_API_KEY is missing (see .env.example)")

    return Settings(
        database_url=database_url,
        stripe_secret_key=stripe_key,
        deposit_usd=int(os.getenv("DEPOSIT_USD", "250")),
        run_budget_usd=float(os.getenv("RUN_BUDGET_USD", "5.00")),
        inventory_csv=ROOT / "data" / "inventory.csv",
        token_secret=token_secret,
        dev_owner_key=os.getenv("DEV_OWNER_KEY") or None,
        anthropic_api_key=anthropic_key,
        vercel_token=os.getenv("VERCEL_TOKEN") or None,
        vercel_project=os.getenv("VERCEL_PROJECT", "copper-mile-motors"),
        vercel_team_id=os.getenv("VERCEL_TEAM_ID") or None,
        crew_url=os.getenv("CREW_URL", "http://127.0.0.1:8081").rstrip("/"),
        stripe_webhook_secret=webhook_secret,
        turnstile_secret=os.getenv("TURNSTILE_SECRET") or None,
        site_origin=os.getenv("SITE_ORIGIN", "https://copper-mile-motors.vercel.app").rstrip("/"),
        supabase_url=(os.getenv("SUPABASE_URL") or "").rstrip("/") or None,
        supabase_publishable_key=os.getenv("SUPABASE_PUBLISHABLE_KEY") or None,
        email_api_key=os.getenv("EMAIL_API_KEY") or None,
        test_inbox=(os.getenv("TEST_INBOX") or "").strip().lower() or None,
        email_from=os.getenv("EMAIL_FROM", "Copper Mile Motors <onboarding@resend.dev>"),
    )

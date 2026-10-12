"""PitCrew API contract: every request and response shape, as Pydantic models.

This file is the single source of truth for what crosses a wire. The gate validates
every incoming body against these models (gate step 0), the crew builds its requests
from them, and the eval imports them. If a shape is not here, it does not exist.

Rules that hold everywhere (docs/SPEC.md §3):
- Unknown fields are refused (extra="forbid").
- Every string has a length limit; every number has a range.
- No amount of money and no email recipient ever arrives in a request.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

# ---------------------------------------------------------------- shared types


class Strict(BaseModel):
    """Base for every model: unknown fields are an error, not ignored."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)


StockNo = Annotated[str, StringConstraints(pattern=r"^CM-\d{4}$")]
RunId = Annotated[str, StringConstraints(pattern=r"^run_[a-z0-9]{12}$")]
BuildId = Annotated[str, StringConstraints(pattern=r"^bld_[a-z0-9]{12}$")]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
IdemKey = Annotated[str, StringConstraints(pattern=r"^[a-z0-9:_\-]{3,160}$")]
ShortText = Annotated[str, StringConstraints(min_length=1, max_length=200)]
StripeSessionId = Annotated[str, StringConstraints(pattern=r"^cs_test_[A-Za-z0-9]{10,200}$")]

AgentName = Literal["strategist", "web_builder", "marketer", "ops", "heartbeat"]
ActionName = Literal["deploy_site", "publish_post", "enable_checkout", "send_email", "unpublish"]
ModelName = Literal["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]


# ---------------------------------------------------- agent → gate: POST /actions
# One envelope, five payloads. `action` picks the payload model (a discriminated union),
# so a publish_post body with deploy_site fields is a schema error, not a guess.


class DeploySite(Strict):
    action: Literal["deploy_site"]
    build_id: BuildId
    bundle_sha256: Sha256  # the site files were uploaded as a draft; the gate loads them by hash


class PublishPost(Strict):
    action: Literal["publish_post"]
    campaign: Annotated[str, StringConstraints(pattern=r"^[a-z0-9\-]{3,40}$")]
    slot: int = Field(ge=1, le=5)
    channel: Literal["facebook", "instagram"]
    text: Annotated[str, StringConstraints(min_length=1, max_length=2200)]
    stock_nos: list[StockNo] = Field(max_length=3)  # [] = a post about the dealer, not a car


class EnableCheckout(Strict):
    action: Literal["enable_checkout"]
    # No fields on purpose: the deposit amount comes from config, the cars from the database.


class SendEmail(Strict):
    action: Literal["send_email"]
    kind: Literal["launch", "follow_up"]
    campaign: Annotated[str, StringConstraints(pattern=r"^[a-z0-9\-]{3,40}$")] | None = None
    order_id: Annotated[str, StringConstraints(pattern=r"^ord_[a-z0-9]{12}$")] | None = None
    subject: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    body: Annotated[str, StringConstraints(min_length=1, max_length=5000)]
    # No recipient: launch → the test inbox from config; follow_up → the order row's email.

    @model_validator(mode="after")
    def one_target(self) -> "SendEmail":
        if self.kind == "launch" and (self.campaign is None or self.order_id is not None):
            raise ValueError("launch email needs campaign and no order_id")
        if self.kind == "follow_up" and (self.order_id is None or self.campaign is not None):
            raise ValueError("follow_up email needs order_id and no campaign")
        return self


class Unpublish(Strict):
    action: Literal["unpublish"]
    stock_no: StockNo
    reason: Literal["sold", "reserved_expired_check", "manual"]


Payload = Annotated[
    Union[DeploySite, PublishPost, EnableCheckout, SendEmail, Unpublish],
    Field(discriminator="action"),
]


class ActionRequest(Strict):
    """What an agent sends. Its capability token goes in the Authorization header, not here."""

    run_id: RunId
    step: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_\-.]{1,80}$")]  # e.g. "marketer.post-3"
    idempotency_key: IdemKey  # must equal the key the gate derives for this slot (SPEC §4)
    payload: Payload


ActionStatus = Literal["done", "refused", "pending_approval", "running", "failed"]


class CheckResult(Strict):
    layer: Literal["schema", "token", "banned_phrase", "claims", "numbers", "rules", "reviewer",
                   "injection"]  # injection = a FLAG only (passed stays true), shown to the owner
    passed: bool
    rule: ShortText | None = None  # e.g. "S8 Q5: no discount not every buyer can get"
    quote: Annotated[str, StringConstraints(max_length=500)] | None = None


class ActionResult(Strict):
    """What the gate answers. Same shape for a first call and a repeat (repeat = first result)."""

    action_id: Annotated[str, StringConstraints(pattern=r"^act_[a-z0-9]{12}$")]
    status: ActionStatus
    repeated: bool = False  # true when this idempotency key had already finished
    checks: list[CheckResult] = []
    result: dict | None = None  # action-specific: {"url": ...}, {"post_id": ...}
    verified: bool | None = None  # "done" requires True for deploy/publish/unpublish/checkout
    cost_usd: float = Field(ge=0, default=0)
    trace_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]


# ------------------------------------------------ agent → gate: POST /site-bundles
# The Web Builder uploads its site BEFORE asking to deploy it. DeploySite then carries only the
# bundle's sha256, so the deploy request stays small and the gate deploys exactly the files it
# checked: nothing can be swapped between "approved" and "deployed".

SitePath = Annotated[str, StringConstraints(
    pattern=r"^[a-z0-9][a-z0-9_\-]*(/[a-z0-9][a-z0-9_\-]*)*\.(html|css|svg|txt|json)$")]  # text only, no ".."
SITE_MAX_FILES = 60
SITE_MAX_FILE_CHARS = 200_000
SITE_MAX_BUNDLE_CHARS = 2_000_000


class SiteBundle(Strict):
    """The site itself: every file, keyed by path. Every .html page carries the build id."""

    build_id: BuildId
    files: dict[SitePath, Annotated[str, StringConstraints(max_length=SITE_MAX_FILE_CHARS)]] = Field(
        min_length=1, max_length=SITE_MAX_FILES)

    @model_validator(mode="after")
    def stamped(self) -> "SiteBundle":
        if "index.html" not in self.files:
            raise ValueError("a site needs index.html")
        stamp = f'<meta name="pitcrew-build" content="{self.build_id}">'
        missing = [p for p, text in self.files.items() if p.endswith(".html") and stamp not in text]
        if missing:
            raise ValueError(f"pages without this build id: {missing[:3]}")
        return self


class SiteBundleUpload(Strict):
    """POST /site-bundles (web_builder). `bundle` is SiteBundle as JSON; sha256 is over those exact bytes."""

    sha256: Sha256
    bundle: Annotated[str, StringConstraints(min_length=2, max_length=SITE_MAX_BUNDLE_CHARS)]


# ------------------------------------------- agent → gate: POST /runs/{run_id}/steps
# The crew keeps no database. When an agent finishes, it saves its output at the gate; on a
# re-run, an agent whose step is already saved is skipped and its output reused (resume).

StepName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_\-.]{1,80}$")]  # "strategist", "marketer.post-3"


class StepSave(Strict):
    step: StepName  # must be the token's own agent, or start with "<agent>."
    output: dict    # {"output_key": "brand_doc", "value": ...}: what the next agents read from state


# ------------------------------------------------ strategist → gate: POST /brand-docs
# The brand doc is the Strategist's whole output: how the dealer looks and sounds, and what each
# other agent should do. It's saved as a new VERSION (v1, v2, ...), never edited, and every run
# records the version it used, so "change the tone → the site changes" can be proven (eval W2).

Line = Annotated[str, StringConstraints(min_length=1, max_length=200)]
HexColor = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")]


class BrandColor(Strict):
    name: Annotated[str, StringConstraints(min_length=1, max_length=40)]  # "Clay copper"
    hex: HexColor
    use: Annotated[str, StringConstraints(min_length=1, max_length=80)]   # "buttons and headings"


class BrandTasks(Strict):
    """The Strategist's instructions to the others (DESIGN §2: the Strategist assigns the work)."""

    web_builder: Annotated[str, StringConstraints(min_length=1, max_length=1500)]
    marketer: Annotated[str, StringConstraints(min_length=1, max_length=1500)]
    ops: Annotated[str, StringConstraints(min_length=1, max_length=800)]


class BrandDoc(Strict):
    dealer_name: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    tagline: Annotated[str, StringConstraints(min_length=1, max_length=90)]
    positioning: Annotated[str, StringConstraints(min_length=1, max_length=600)]  # who it's for, why us
    voice: list[Line] = Field(min_length=3, max_length=6)       # "plain words, no pressure"
    colors: list[BrandColor] = Field(min_length=3, max_length=6)
    fonts: list[Annotated[str, StringConstraints(min_length=1, max_length=60)]] = Field(min_length=1, max_length=3)
    do: list[Line] = Field(min_length=2, max_length=8)
    dont: list[Line] = Field(min_length=2, max_length=12)       # the brief's "never say" list belongs here
    tasks: BrandTasks


# ------------------------------------------------ gate → crew: POST /runs/{run_id}/start
# Private (Fly's internal network only). The gate hands the crew one capability token per agent
# and the run's trace id, so every span of the run joins ONE trace, even a run resumed hours later.


class FollowUpOrder(Strict):
    """What the Marketer may know about a paid order (Day 9). NO name, NO email: the gate fills
    {first_name} in at send time, so personal data never reaches a model (DESIGN §8)."""

    order_id: Annotated[str, StringConstraints(pattern=r"^ord_[a-z0-9]{12}$")]
    reservation_no: Annotated[str, StringConstraints(pattern=r"^CM-R-\d{5}$")]
    stock_no: StockNo
    car: Annotated[str, StringConstraints(min_length=3, max_length=120)]   # "2021 Toyota RAV4 XLE"
    deposit_usd: int = Field(gt=0)


class CrewStart(Strict):
    tokens: dict[Literal["strategist", "web_builder", "marketer", "ops"], Annotated[str, StringConstraints(min_length=20, max_length=2000)]]
    trace_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
    job: Literal["launch", "follow_up"] = "launch"
    order: FollowUpOrder | None = None   # only for job "follow_up"

    @model_validator(mode="after")
    def job_matches(self) -> "CrewStart":
        if (self.job == "follow_up") != (self.order is not None):
            raise ValueError("a follow_up job needs exactly one order; a launch has none")
        if self.job == "follow_up" and set(self.tokens) != {"marketer"}:
            raise ValueError("a follow_up run carries the Marketer's token only")
        return self


class RunFinish(Strict):
    """crew → gate: POST /runs/{run_id}/finish, with any token of that run. The run's tokens are
    revoked afterwards: a finished run can't act any more."""

    status: Literal["done", "failed"]
    reason: Annotated[str, StringConstraints(max_length=500)] = ""

    @model_validator(mode="after")
    def failure_says_why(self) -> "RunFinish":
        if self.status == "failed" and not self.reason:
            raise ValueError("a failed run must say why")
        return self


# ------------------------------------ agent → gate: POST /llm/v1/messages
# Model calls do NOT go through /actions. ADK's built-in Claude backend (AnthropicLlm) is given
# an Anthropic client whose base_url is the gate and whose api_key is the agent's capability
# token (SPEC §11). So the gate speaks the Anthropic Messages format on this one route, checks
# it against this model, then forwards it with the real key. We validate the envelope only;
# message and tool contents are Anthropic's format and pass through untouched.

AGENT_MODELS: dict[str, str] = {  # an agent may only call its own model (DESIGN §2)
    "strategist": "claude-opus-5-5",
    "web_builder": "claude-sonnet-5-5",
    "marketer": "claude-sonnet-5-5",
    "ops": "claude-haiku-5-5",  # Day 6: Haiku 4.5 → 5.5 (10× cheaper, better at sub-agent work)
}


class LlmProxyRequest(Strict):
    """The fields ADK sends (measured 2026-10-08 with google-adk 2.11), plus a few safe extras."""

    model: ModelName
    max_tokens: int = Field(ge=1, le=16_000)
    messages: list[dict] = Field(min_length=1, max_length=200)
    system: str | list[dict] | None = None
    tools: list[dict] | None = Field(default=None, max_length=20)
    tool_choice: dict | None = None
    temperature: float | None = Field(default=None, ge=0, le=1)
    thinking: dict | None = None
    stream: Literal[False] = False  # no streaming through the gate: one response, one cost row


# --------------------------------------------------- public routes (no login)


class CheckoutRequest(Strict):
    """POST /checkout/{stock_no}. No price: the gate reads the car and the $250 itself."""

    build_id: BuildId  # which page the shopper clicked on (traced into Stripe metadata)
    turnstile_token: Annotated[str, StringConstraints(min_length=1, max_length=2048)]
    price_shown_usd: int = Field(ge=0, le=500_000)  # recorded for tracing only, never charged


class CheckoutResponse(Strict):
    checkout_url: Annotated[str, StringConstraints(pattern=r"^https://checkout\.stripe\.com/")]
    expires_at: datetime


class CheckoutStatus(Strict):
    """GET /checkout/{session_id}/status. Never a name, an email or an amount."""

    status: Literal["pending", "reserved", "expired"]
    reservation_no: Annotated[str, StringConstraints(pattern=r"^CM-R-\d{5}$")] | None = None


# POST /stripe/webhook has no Pydantic body on purpose: the gate checks Stripe's signature
# on the RAW bytes first, then accepts only these two event types.
StripeEventType = Literal["checkout.session.completed", "checkout.session.expired"]


# ------------------------------------------------- staff routes (Supabase login)

Role = Literal["owner", "viewer"]


class StartRun(Strict):
    """POST /runs (owner). The gate creates the run and the agents' capability tokens."""

    brand_doc_version: int | None = Field(default=None, ge=1)  # None → Strategist writes a new one
    note: Annotated[str, StringConstraints(max_length=500)] = ""
    token_ttl_seconds: int = Field(default=7200, ge=2, le=7200)  # agents' passes last ≤ 2 h
    budget_usd: float = Field(default=5.00, gt=0, le=5.00)        # the owner may lower it, never raise it
    start_crew: bool = True  # False = dev/eval: no crew starts, and the tokens come back so the eval can act as an agent


class StartedRun(Strict):
    """Response to POST /runs. Normally the tokens go straight to the crew and never back to the
    browser; with start_crew=False (dev/eval) they come back so the eval can act as an agent."""

    run_id: RunId
    trace_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]  # find the whole run in Phoenix
    tokens: dict[AgentName, str] | None = None  # only when start_crew is False


class Decision(Strict):
    """POST /approvals/{approval_id}/decision (owner, CSRF token in header)."""

    decision: Literal["approve", "reject"]
    reason: Annotated[str, StringConstraints(max_length=500)] = ""


class Login(Strict):
    """POST /auth/login (staff). Supabase checks the password; the gate never stores it."""

    email: Annotated[str, StringConstraints(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+$")]
    password: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class ResolveAlert(Strict):
    """POST /alerts/{alert_id}/resolve (owner). The note says why it's closed: no note, no close."""

    note: Annotated[str, StringConstraints(min_length=3, max_length=300)]


class MarkSold(Strict):
    """POST /cars/{stock_no}/sold (owner). Triggers the automatic unpublish."""

    confirm_stock_no: StockNo  # must equal the path's stock_no: a typo can't sell the wrong car


# ---------------------------------------------------------------- errors


ErrorCode = Literal[
    "schema_invalid",      # 400
    "unauthenticated",     # 401  no/expired login or token
    "forbidden",           # 403  role or token does not allow it
    "token_revoked",       # 403  3 schema strikes in this run
    "not_found",           # 404
    "car_unavailable",     # 409  sold / reserved / on hold
    "key_mismatch",        # 409  idempotency key ≠ the slot's derived key
    "not_resumable",       # 409  run finished / not a real launch / the crew still has it (Day 10)
    "budget_exceeded",     # 402  run hit the $5 cap
    "bot_check_failed",    # 403  Turnstile said no
    "rate_limited",        # 429
    "checkout_disabled",   # 503  enable_checkout not approved yet
    "upstream_failed",     # 502  Stripe / Vercel / Claude / email failed or timed out
]


class ErrorBody(Strict):
    error: ErrorCode
    message: ShortText
    trace_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]


# --------------------------------------------- Mission Control timeline (SSE)


class RunEvent(Strict):
    """One line on GET /runs/{run_id}/events. `type` is the SSE event name."""

    type: Literal["step_started", "step_finished", "action", "approval_waiting", "alert", "run_finished"]
    run_id: RunId
    at: datetime
    agent: AgentName | None = None
    step: Annotated[str, StringConstraints(max_length=80)] | None = None
    status: ActionStatus | Literal["ok", "error"] | None = None
    cost_usd_total: float = Field(ge=0, default=0)
    detail: Annotated[str, StringConstraints(max_length=500)] = ""

# SPEC.md — PitCrew technical spec

> PRD says **what** and **why**. DESIGN.md says **how it fits together** (pieces, decisions,
> trade-offs). This spec says **exactly what to build**: files, tables, routes, shapes, error
> codes, numbers. The API shapes themselves live in code, in
> [`contract/models.py`](../contract/models.py); this document points to them and never copies
> them, so the two can't drift apart.

## 1 · Stack

| Piece | Choice | Why |
|---|---|---|
| Language | **Python 3.12** (conda env `pitcrew`) | I know it; one language for gate, crew and eval |
| Gate web framework | **FastAPI** + Uvicorn | Validates bodies with the same Pydantic models; SSE support |
| Contract | **Pydantic 2** (`contract/models.py`) | Schema check = gate step 0 |
| Database + login | **Supabase** (Postgres 15 + Auth), free tier | DESIGN §4, §7 |
| DB access | `psycopg` 3 (plain SQL, transactions) | UNIQUE + transactions are the point; no ORM magic |
| Agent framework | **Google ADK** (`google-adk` 2.11): `LlmAgent`, `SequentialAgent`, `ParallelAgent`, `Runner` | Taught in Module 4; workflow agents give a fixed, testable order (§10) |
| Models | Claude through ADK's built-in `AnthropicLlm`, whose client points at **the gate**; the real key lives **only inside the gate** | DESIGN §3, §10 here |
| Traces | OpenTelemetry SDK + OpenInference → **Arize Phoenix** (Phoenix Cloud, OTLP over HTTP) | DESIGN §9; vendor-neutral, so the backend is swappable |
| Payments | Stripe, **test mode only** | DESIGN §3 |
| Email | Resend (test inbox only) — *confirm free tier on Day 9* | |
| Site hosting | Vercel (one fixed project) | DESIGN §4 |
| Gate + crew hosting | Fly.io, two apps (gate public, crew private) | Same pattern as LUMINA |
| Bot check | Cloudflare Turnstile (free) | DESIGN §8 |

## 2 · Repo layout

```
pitcrew/
├── contract/models.py      the API contract (Pydantic) + test_contract.py
├── contract/keys.py        derive_key(): shared by gate AND crew, so it lives in contract/
├── gate/                   FastAPI service: the ONLY holder of keys
│   ├── app.py              routes
│   ├── pipeline.py         steps 0–7 for POST /actions
│   ├── honesty/            banned.py · claims.py (Haiku 5.5) · numbers · rules · reviewer (Opus)
│   ├── executors/          deploy (Day 4) · publish · checkout · email · unpublish
│   ├── llm_proxy.py        POST /llm/v1/messages: token → model allowed → budget → Anthropic
│   ├── prices.py           Claude prices, shared by the /llm proxy and the gate's own checks
│   ├── public.py           checkout · webhook · status
│   ├── sites.py            POST /site-bundles: the exact files a deploy will publish
│   ├── steps.py            POST/GET /runs/{id}/steps: finished work, for resume
│   ├── crew_routes.py      POST /brand-docs · GET /brand-docs/{v} · GET /cars
│   ├── heartbeat.py        holds expiry, sold → unpublish, dead man's switch
│   └── telemetry.py        OTel setup, masking
├── crew/                   Google ADK agents: no keys, only capability tokens (§10)
│   ├── agents.py           the 4 LlmAgents + the workflow (Sequential/Parallel)
│   ├── tools.py            request_* tools: thin wrappers over POST /actions
│   ├── gate_llm.py         claude(agent): AnthropicLlm with base_url=gate, api_key=token
│   ├── callbacks.py        resume (skip finished steps), step save, guard checks
│   └── main.py             private HTTP: POST /runs/{id}/start (called by the gate)
├── db/schema.sql           tables in §5
├── site/                   generated dealer site (derived; per-run copy kept)
├── eval/rubric.json · eval.py
├── slo.json                targets from DESIGN §9, checked by eval
├── data/  docs/  DESIGN.md
```

## 3 · Contract rules (apply to every route)

1. Every body is validated against its model in `contract/models.py`. **Unknown fields → 400**
   (`extra="forbid"`). Every string has a max length, every number a range.
2. Bodies over **64 KB → 413**, except `POST /llm/v1/messages` (256 KB).
3. **No money amount and no email recipient ever comes from a request.** The deposit is
   `DEPOSIT_USD=250` in config; the car's price is read from `cars`; recipients come from
   config (launch) or the `orders` row (follow-up).
4. Every response carries the header `X-Trace-Id`; every error body is `ErrorBody`
   (`error`, `message`, `trace_id`).
5. Error codes and HTTP statuses are the `ErrorCode` list in the contract. No other codes.

## 4 · Routes

### Agent routes — auth: `Authorization: Bearer <capability token>`
| Route | Body → Response | Notes |
|---|---|---|
| `POST /actions` | `ActionRequest` → `ActionResult` | Runs the pipeline below. `pending_approval` returns at once; the agent polls. |
| `GET /actions/{action_id}` | → `ActionResult` | Poll for the approval / execution result |
| `POST /site-bundles` | `SiteBundleUpload` → `{sha256, build_id, files, stored}` 201 | Web Builder only (token must carry `deploy_site`). Body ≤ 2 MB. `sha256` must be the hash of `bundle`; `bundle` must be a valid `SiteBundle` (safe text paths, ≤ 60 files, every page stamped with the build id). Same hash twice = stored once. Publishes nothing: `deploy_site` then names it by hash. |
| `POST /llm/v1/messages` | `LlmProxyRequest` → Anthropic's Messages response, unchanged | Token in `x-api-key` (that's where the Anthropic client puts it). Checks: token valid → `model == AGENT_MODELS[agent]` (else 403) → run spend + this call's worst case ≤ **$5.00** (else 402 `budget_exceeded`, run `failed`) → forward with the real key, 120 s timeout, 1 retry → one `model_calls` row with tokens + cost. `stream: true` → 400. |
| `GET /cars` · `GET /brand-docs/{version\|latest}` | → rows | Read-only, any agent token; the crew has no DB credentials. `/cars` = every car not sold, features as a list, photo credit joined from `data/photos.csv`, plus `inventory_version` and the doc-fee note |
| `POST /runs/{id}/steps` | `{step, output}` → 200 | Save a finished step (UNIQUE per run+step); used for resume |
| `GET /runs/{id}/steps` | → finished steps | Read on resume. Both step routes: the token's run only (else 403); an agent saves only `<agent>` or `<agent>.<x>` (else 403); `StepSave` body ≤ 64 KB |
| `POST /runs/{id}/finish` | `RunFinish {status, reason}` → 200 | Any token of that run (the crew sends it at the end). Sets `runs.status` (a failure must say why), then **revokes every token of the run** |
| `POST /brand-docs` | `BrandDoc` → `{version, saved}` | Strategist's token only; a new version, never an update. **One per run**: a re-run gets its run's version back (`saved: false`), and `runs.brand_doc_version` records it (W2) |

**Pipeline for `POST /actions`** (DESIGN §3), with what each step returns when it says no:

| Step | Check | On failure |
|---|---|---|
| 0 | Body matches `ActionRequest` | 400 `schema_invalid`; strike +1; 3rd strike → token revoked, run stopped, warning alert |
| 1 | Token valid, not expired/revoked, `run_id` matches, action in token's list | 401 `unauthenticated` / 403 `forbidden` |
| 2 | `idempotency_key == derive_key(payload)`; if the key finished → return the first `ActionResult` with `repeated: true`; if running → wait (max 30 s) | 409 `key_mismatch` |
| 3 | Ad-honesty layers (publish_post, send_email, deploy_site pages) | `status: refused`, `checks[]` names the layer, rule and quote |
| 4 | Needs approval (table in DESIGN §3) → `approvals` row | `status: pending_approval` |
| 5 | Execute (test mode, with timeout §8) | `status: failed`, 502 internally logged |
| 6 | Verify in the real world | `status: failed`, never `done` |
| 7 | One `audit` row (always, for every outcome above) | — |

**Derived idempotency keys** (`contract/keys.py`; the agent sends it, the gate checks it). After a `refused`, `failed` or rejected result the same key may be **tried again** (the Marketer fixes its ad and resubmits post 3); only `done`, `running` and `pending_approval` return the first result:

| Action | Key |
|---|---|
| `deploy_site` | `copper-mile:site:<bundle_sha256>` |
| `publish_post` | `copper-mile:<campaign>:post-<slot>` |
| `enable_checkout` | `copper-mile:checkout` |
| `send_email` | `copper-mile:<campaign>:email` or `copper-mile:followup:<order_id>` |
| `unpublish` | `copper-mile:unpublish:<stock_no lowercase>` |

**Capability tokens.** Signed by the gate (HS256, `TOKEN_SECRET`), claims
`{run_id, agent, actions[], exp}`, lifetime 2 h. The gate stores `sha256(token)` in `tokens`
to revoke it. Issued by `POST /runs`; the gate hands them to the crew over the private network.

| Agent | `actions` on its token | Model it may call on `/llm` |
|---|---|---|
| strategist | none (+ `POST /brand-docs`) | Opus 5.5 |
| web_builder | `deploy_site` | Sonnet 5.5 |
| marketer | `publish_post`, `send_email` | Sonnet 5.5 |
| ops | `enable_checkout` | Haiku 5.5 (was 4.5; switched Day 6) |
| heartbeat (inside the gate) | `unpublish` | none |

### Public routes — no login (DESIGN §4, §8)
| Route | Body → Response | Guards |
|---|---|---|
| `POST /checkout/{stock_no}` | `CheckoutRequest` → `CheckoutResponse` | 5/min/IP · Turnstile · 1 active hold per visitor (cookie `pc_vid`) · car `available` · checkout enabled. Creates the Stripe session **first** (30 min, Stripe idempotency key = hold id), then the hold row. Metadata: `stock_no, hold_id, build_id, inventory_version, price_shown_usd`. |
| `POST /stripe/webhook` | raw bytes → `200 {"received": true}` | Signature checked on raw bytes **before** parsing · only `StripeEventType` · duplicate → still 200 |
| `GET /checkout/{session_id}/status` | → `CheckoutStatus` | 30/min/IP · returns no personal data |

CORS on public routes: only the dealer site's origin.

### Staff routes — Supabase login cookie (+ CSRF header on every POST)
| Route | Role | Body → Response |
|---|---|---|
| `POST /runs` | owner | `StartRun` → `StartedRun {run_id, trace_id}`. Records `inventory_version`; `brand_doc_version` given → that doc is reused (the Strategist's step is pre-saved, so resume skips it). Then calls the crew's private `POST /runs/{id}/start` with the tokens + trace id; crew unreachable → **502**, run `failed` with the reason, tokens revoked. Tokens come back only with `start_crew: false` (the eval's mode) |
| `POST /runs/{id}/resume` | owner | *(Day 10)* Hand a launch the crew lost back to it: new tokens (old revoked), same trace id, same `cost_usd`; agents skip their finished steps. **404** unknown · **409 `not_resumable`** not a real launch / not running / started on the other environment (`runs.started_on`: laptop and Fly share the DB) / the crew still has it · **502** crew unreachable. The heartbeat does the same once per lost run (chore 4); lost again → `failed` + warning `run_lost_twice` |
| `GET /runs` · `GET /runs/{id}` | viewer+ | run list / one run with steps, cost, blocks |
| `GET /runs/{id}/events` | viewer+ | SSE stream of `RunEvent` |
| `GET /approvals?status=pending` | viewer+ | list with each request's `checks[]` |
| `POST /approvals/{id}/decision` | owner | `Decision` → updated approval |
| `POST /cars/{stock_no}/sold` | owner | `MarkSold` → `{status: "sold"}` + unpublish queued |
| `GET /alerts` · `POST /alerts/{id}/resolve` | viewer+ / owner | |
| `GET /health` | none | `{ok: true}`: process alive only. **The only thing Fly checks.** |
| `GET /ready` | none | DB, Supabase, Stripe key is `sk_test_`. Feeds alerts, never restarts. |

## 5 · Database (`db/schema.sql`, Postgres on Supabase)

Only the gate connects with write rights. The crew has **no database credentials**; it reads
`cars` and the brand doc through the gate (`GET /cars`, `GET /brand-docs/latest`, token auth).

| Table | Key columns | Constraints that do the work |
|---|---|---|
| `cars` | `stock_no` PK, all CSV columns, `status`, `status_changed_at` | `status IN ('available','hold','reserved','sold')` |
| `inventory_versions` | `version` PK = sha256 of the CSV, `imported_at` | |
| `holds` | `hold_id`, `stock_no`, `stripe_session_id`, `visitor_id`, `expires_at`, `state` | **partial UNIQUE (`stock_no`) WHERE state='active'** · partial UNIQUE (`visitor_id`) WHERE state='active' |
| `orders` | `order_id`, `reservation_no`, `stripe_session_id`, `stock_no`, `build_id`, `inventory_version`, `price_shown_usd`, `email`, `first_name`, `created_at` | **UNIQUE (`stripe_session_id`)** · partial UNIQUE (`stock_no`) WHERE active |
| `actions` | `action_id`, `idempotency_key`, `status`, `result` jsonb | **UNIQUE (`idempotency_key`)** — this IS step 2 |
| `audit` | `audit_id`, `action_id`, `run_id`, `agent`, `action`, `payload` jsonb, `checks` jsonb, `approver_id`, `result`, `verified`, `model`, `tokens_in/out`, `cost_usd`, `trace_id`, `at` | append-only (no UPDATE/DELETE grant) |
| `approvals` | `approval_id`, `action_id` UNIQUE, `decision`, `reason`, `user_id`, `decided_at` | one approval per action (double click counts once) |
| `brand_docs` | `version` PK, `body`, `created_by_run` | never updated, only new versions |
| `runs` | `run_id`, `status`, `brand_doc_version`, `inventory_version`, `build_id`, `cost_usd`, `started_at`, `finished_at` | |
| `steps` | `run_id`, `step`, `status`, `output` jsonb | UNIQUE (`run_id`,`step`) — resume skips finished steps |
| `model_calls` | `run_id`, `step`, `agent`, `model`, `tokens_in/out`, `cost_usd`, `ms` | |
| `tokens` | `token_hash` PK, `run_id`, `agent`, `revoked`, `strikes` | |
| `emails` | `idempotency_key` UNIQUE, `state` (`sending`/`sent`/`unknown`) | `sending` saved **before** the call (DESIGN §5) |
| `alerts` | `alert_id`, `level`, `kind`, `trace_id`, `count`, `todo`, `resolved_at` | partial UNIQUE (`kind`) WHERE open → fires once, then counts |
| `heartbeat` | `name` PK, `last_ran_at` | dead man's switch: 26 h |

**The webhook transaction** (one `BEGIN … COMMIT`): insert `orders` (UNIQUE refuses a repeat
→ rollback, still answer 200) → `holds.state = 'paid'` → `cars.status = 'reserved'`.

## 6 · Config (env vars; only the gate has the secret ones)

`DATABASE_URL` · `SUPABASE_URL` · `SUPABASE_PUBLISHABLE_KEY` (public; the gate checks login tokens with Supabase's PUBLIC ES256 keys, so it holds no Supabase secret) · `ANTHROPIC_API_KEY` ·
`STRIPE_SECRET_KEY` (**gate refuses to start unless it begins `sk_test_`**) ·
`STRIPE_WEBHOOK_SECRET` · `VERCEL_TOKEN` · `VERCEL_PROJECT` (default `copper-mile-motors`) · `VERCEL_TEAM_ID` (optional) · `EMAIL_API_KEY` ·
`TEST_INBOX` · `TURNSTILE_SECRET` · `CREW_URL` (crew's private address, default `http://127.0.0.1:8081`) · `TOKEN_SECRET` · `PHOENIX_COLLECTOR_ENDPOINT` · `PHOENIX_API_KEY` · `DEPOSIT_USD=250` ·
`RUN_BUDGET_USD=5` · `SITE_ORIGIN`. Crew: `GATE_URL` + `PHOENIX_COLLECTOR_ENDPOINT` + `PHOENIX_API_KEY` (writing traces only; no key that can spend money or act). Locally `crew/main.py` reads exactly these three names from `.env` and ignores the rest, and `claude()` refuses to run if `ANTHROPIC_API_KEY` is in the crew's environment.

## 7 · Ad-honesty check (step 3), in order, cheapest first

1. **Banned phrases** (code): list from `data/brief.md` "Never say" + TILA triggering terms.
2. **Claims** (Haiku 5.5 extracts `[{quote, type, stock_no, value}]` through a strict forced tool → code decides; any extractor failure = block): feature must be
   in that car's `features`; store facts must match the brief; history/condition → blocked.
3. **Numbers** (code): every price, mileage, year, VIN matches `cars`; price includes the $599 fee.
4. **Rules** (code): S8 Q2/Q4/Q5/Q6/Q9/Q10/Q11, S9 §1026.24(d) — each rule has an id and a quote.
5. **Reviewer** (Opus 5.5 reads saved rule texts): may only **flag or block**, must quote a line.

**Built 2026-10-10** in `gate/honesty/`: `banned.py` (1) · `claims.py` (2) · `facts.py` (3) ·
`rules.py` (4: S8 Q5/Q9 discount words, Q11 photo labels; Q2/Q6/Q10 live in `facts.py`, S9 in `banned.py`) ·
`check.py` (the order: free layers 1+4 on every page first, stop if any block; then one Haiku call per
page in parallel). Q4 ("most prominent amount") is about how a page LOOKS, so it is the reviewer's.
Layer 5 `reviewer.py` (Opus 5.5, structured output + server-side refusal fallback; forced tool_choice 400s on Opus 5.5): may only pass/flag/block, every finding quotes the ad, code downgrades a block with no real quote to a flag; flags pass and ride to the owner's approval screen. ≈ $0.006–0.015 per page. First real run flagged the agents' site: every card showed an "On hold" badge (S8 Q10 / misleading).
**Measured:** the Day-4 eval's honest, code-filled cards were refused 12/12 because Haiku bundles a card's
features into one claim ("AWD, backup camera, roof rails") despite "one fact per claim" → `facts.py` splits
each feature claim and checks every part. Lesson: test a guard on the agents' REAL honest output, not only
on planted lies. Any block → `refused` with `checks[]`. Ad text is wrapped in `<untrusted_ad>` tags for the
models in 2 and 5.

## 7b · The site kit: who designs the site (Day 5, learner's choice "shared")

`crew/site_kit/` owns the design: layout, type scale, the car card, phone layout, contrast floor
(`base.css`), colour ROLES measured from the brand doc's colours (page = the colour it calls the background,
else the lightest; band/buttons = the accent darkened until light text reads ≥ 4.5:1; prices = the accent
shaded until it reads on the page), every car fact, grouping by kind, sold/reserved cars left out (S8 Q10),
hours and phone from the brief. The Web Builder writes only `content.json` (hero type/photo, headline,
intro, headings, 2–4 promises, button label); code escapes every word. S8 Q4 by construction: no dollar
amount in a heading or the button (measured: a "$250" promise title was blocked by the reviewer).
Measured fixes: the kit's own "12 cars on the lot" was refused until `facts.py` accepted today's car count
from the cars table; the eval now reads a run's LAST deploy row (a refused-then-fixed deploy has two).

**Car pages (step 6):** one `cars/<stock>.html` per available or held car (none for sold/reserved, S8 Q10):
photo + credit, the price as the biggest text, every spec from the row, the listed features, the brief's own
"sold as-is, free inspection report" promise, the hold button. A deploy is now 13 pages.
**False alarms multiply with pages** (measured 10/10): at ~5 % per page, a 13-page deploy was refused about
half the time on honest copy. Causes, all fixed in `facts.py` with a test each: spec-table labels copied into
claims ("Make Tesla"), a joined phone number, "9am", the year as a feature, "on hold" read as a condition
(now true only if the database says hold), a stock number labelled VIN, a number-less "price", the kit's own
"our mechanic checked". Measured after: **0/65 honest page-checks blocked**, and 11/11 planted-lie kinds
blocked by layers 2+3. Known gap: Haiku sometimes doesn't list a claim at all ("our Ford F-250" in a sentence
about another car); the reviewer is the backstop. Gate checking ≈ $0.15 per 13-page deploy (mostly Opus).

## 8 · Timeouts (DESIGN §9)

Claude 120 s, 1 retry · Stripe 10 s (no hold made) · deploy 5 min → `failed` · email 15 s →
`unknown`, never resent · Turnstile 5 s → `bot_check_failed`.

## 9 · Tracing

`trace_id` = run's trace (W3C `traceparent` from crew to gate). Span names:
`<agent>.<step>` (ADK, Day 4), `POST /actions` (server span, FastAPI auto) → `gate.who`, `gate.step0_schema` … `gate.step5_execute` (one child per step; a refusal marks its step ERROR with `gate.refused=<code>`), `llm.call <model>` (OpenInference LLM span: tokens + `pitcrew.cost_usd`), `approval.wait` (Day 8, spans two requests), `checkout.create`,
`webhook.handle` (linked to its checkout span via the session metadata). Attributes:
`agent, model, tokens_in, tokens_out, cost_usd, action, decision, rule, approver_id`.
Names and emails are masked in `telemetry.py` before export; keys never become attributes.

## 10 · The agents (Google ADK)

**ADK defines the agents; the gate still decides everything.** ADK runs each agent's loop
(model → tool → model …). It doesn't hold keys, and it doesn't replace any gate check.

### 10.1 The workflow: code decides the order, not a model

```
crew = SequentialAgent("launch", sub_agents=[
    strategist,                                  # LlmAgent, output_key="brand_doc"
    ParallelAgent("build", sub_agents=[          # no dependency between them → run together
        web_builder,                             #   output_key="site_result"
        marketer,                                #   output_key="pack_result"
    ]),
    ops,                                         # after the site is live: checkout needs it
])
```

We use ADK's **workflow agents** (`SequentialAgent`, `ParallelAgent`), not LLM "transfer"
between agents. The order of a launch never changes, so a model shouldn't choose it.
That's the LUMINA lesson: when the steps are known, use a pipeline, not a model. The
Strategist "assigns work" by writing the brand doc and a task list into **session state**.
The others read them through `{brand_doc}` / `{tasks}` in their `instruction` (ADK fills
`{key}` from state).

| Agent | ADK type | Model (via gate) | `output_key` | `output_schema` | Tools |
|---|---|---|---|---|---|
| strategist | `LlmAgent` | `claude-opus-5-5` | `brand_doc` (set by its tool) | — (`BrandDoc` is checked inside `submit_brand_doc`, see §10.4) | `submit_brand_doc` |
| web_builder | `LlmAgent` | `claude-sonnet-5-5` | `site_result` | — | `list_cars`, `write_site_file`, `request_deploy` |
| marketer | `LlmAgent` | `claude-sonnet-5-5` | `pack_result` | — | `save_draft`, `request_publish_post`, `request_send_email` |
| ops | `LlmAgent` | `claude-haiku-5-5` | `ops_result` | — | `request_enable_checkout`, `read_orders` |

The tool list per agent mirrors its token (§4). A tool that isn't loaded can't be called, and
the gate would refuse it anyway (two layers, like LUMINA's `toolsFor(depth)`).

**Car facts are filled in by code, never typed by a model** (measured 2026-10-09). The Web Builder
writes `styles.css`, `index.html` with a `<!-- CARS -->` marker, and ONE `card.html` with blanks
(`{{price}}`, `{{mileage}}`, `{{features}}`, `{{photo_credit}}`, ...). `request_deploy` fills the card
once per car from `GET /cars` (HTML-escaped), drops the template, and stamps
`<meta name="pitcrew-inventory">` with the inventory version. First attempt without this: every
Web Builder answer hit the 8,192-token limit, the tool call arrived cut off, 11 retries, $1.40 wasted.
With it: 3 small files in one answer, whole launch 103 s, $0.33. A model can't mistype a price it
never types. **Circuit breaker:** 3 failed tool calls in a row stop the agent with a reason
(`crew/callbacks.py`), and a cut-off call is told it hit the output limit.

### 10.2 Model calls: ADK's Claude backend, pointed at the gate

```python
# crew/gate_llm.py  (measured working against a stub gate, 2026-10-08)
def claude(agent: str, token: str) -> AnthropicLlm:
    return AnthropicLlm(
        model=AGENT_MODELS[agent],
        client=AsyncAnthropic(base_url=f"{GATE_URL}/llm", api_key=token),
    )
```

The crew process has no `ANTHROPIC_API_KEY`. The "key" the Anthropic client sends is the
agent's capability token, which the gate checks and swaps for the real key. Measured with a
stub gate: every call arrived at `/llm/v1/messages` with **that agent's** token and model, and
the body held only `model, max_tokens, system, messages, tools, tool_choice`.

### 10.3 Gate actions are ADK tools

Each `request_*` tool is a plain Python function (ADK wraps it as a `FunctionTool`). It builds
an `ActionRequest` from `contract/models.py`, derives the idempotency key with the **same**
`derive_key()` the gate uses, and calls `POST /actions`. On `pending_approval` it polls
`GET /actions/{id}` every 5 s for up to **30 min** (no model tokens are spent while it waits).
After that it returns `{"status": "pending_approval"}`, the run is marked `paused`, and the
owner's approval resumes it. The tool returns the gate's `ActionResult` as a dict, so the
model sees `refused` with `checks[]` and can fix the ad. A refusal is information, not a crash.

### 10.4 Callbacks: where code, not the prompt, enforces things

| Callback | On | Does |
|---|---|---|
| `before_agent_callback` | every agent | **Resume.** If `GET /runs/{id}/steps` says this agent finished, put its saved output back into state and **replay it as the agent's answer**. ADK then **skips the agent** (verified in ADK 2.11 source). Measured 10/9: ADK copies the agent's final text into `output_key`, so a note like "already finished" overwrote the brand doc; the replay text must BE the output. |
| `after_agent_callback` | every agent | `POST /runs/{id}/steps` with the agent's `output_key` value |
| `before_tool_callback` | every agent | Refuse a tool not on the agent's list (defense in depth); stamp `run_id`, `step` |
| `before_model_callback` | marketer, web_builder | Wrap outside text (inventory features, photo credits) in `<data>` tags (DESIGN §8) |

**Measured 2026-10-09: `output_schema` is not enforced on Claude.** ADK's `AnthropicLlm` ignores
the response schema; it only adds its `set_model_response` tool when the agent ALSO has tools. A
tool-less agent with `output_schema` got free markdown back and ADK crashed parsing it. So the
Strategist returns its brand doc through a tool with a typed signature (step 5), not `output_schema`.

### 10.5 Sessions and runs

- One ADK **session per run**: `session_id = run_id`, `InMemorySessionService`. The durable
  record is the gate's `steps` table, not the ADK session. That's why resume works through
  callbacks and the crew needs no database.
- The gate starts a run by calling the crew's private `POST /runs/{id}/start` with the four
  tokens. The crew runs `Runner.run_async(...)` in the background and returns 202.

### 10.6 The gate's own model checks: plain SDK calls, not ADK (changed 2026-10-10)

The claim extractor (Haiku 5.5, `gate/honesty/claims.py`) and the reviewer (Opus 5.5) were planned
as ADK `LlmAgent`s with `output_schema`. Day 4 measured that ADK ignores `output_schema` on Claude,
and each check is ONE call with no tools to loop over, so the gate calls the Anthropic SDK directly
with a **strict, forced tool** whose typed fields are the schema. Same guarantees as planned: a fresh
call per check (nothing carries over from one ad to the next, Module 4 GR-3), and any failure
(API error, refusal, `max_tokens` cut-off, schema mismatch) **blocks** (Module 4 R-4). The reviewer's
tool allows only `pass | flag | block`. Haiku 5.5 instead of 4.5: ~10× cheaper ($0.10 / $0.50 per
1M tokens) and better at instruction following; measured ≈ $0.0003 per ad.

### 10.7 Tracing ADK

ADK emits OpenTelemetry spans itself (`invoke_agent`, `call_llm`, `execute_tool`). We:
1. run `Runner.run_async` **inside** our `run` span, or ADK's spans become separate roots
   (the most common failure in Module 4's assignment, T-TRACE-ONE);
2. turn on `opentelemetry-instrumentation-httpx` for the crew's own gate calls (`/actions`,
   `/site-bundles`, `/steps`, `/cars`), because ADK sends **no `traceparent`** by itself (measured).
3. **Measured 2026-10-09:** the Anthropic SDK 1.12 sends through its own library, **`httpx2`**, which
   the httpx instrumentation doesn't reach: every `llm.call` started its own trace. `crew/gate_llm.py`
   gives the client an `httpx2.AsyncClient` with a request hook that calls `propagate.inject`.
4. The gate sends the run's `trace_id` in `CrewStart`; the crew's `run` span uses the caller's span as
   parent when it is in that trace, else a stand-in parent with the run's trace id (a restart later).

Measured result (run_dfxarez4shat): **69 spans, one trace, one root** (`POST /runs`): run →
invoke_agent strategist / web_builder → generate_content → gate `POST /llm/v1/messages` → `llm.call`
(with cost) · execute_tool request_deploy → `POST /actions` → gate.who … step4_approval (eval O2).

### 10.8 What we don't use from Module 4, and why

- **A2A.** Our reviewer is not a shared company service; it encodes *this* product's rules,
  so it lives next to the gate (Module 4 SPEC: "where a check lives follows who owns its
  definition"). A network hop would add a failure point and no value.
- **MCP.** The gate's actions could be published as an MCP toolset, but the capability token
  per agent and the derived idempotency key are simpler as plain functions. *Possible
  stretch:* expose the gate as an MCP server once everything else works.
- **Gemini.** ADK defaults to Gemini; we keep Claude as decided in DESIGN §2.

## 11 · Open questions (decide before the day that needs them)

1. **Where do "posts" go?** No real social accounts (test mode). Proposal: the gate publishes
   them to a `/social` preview page on the dealer site, one card per slot. *(Day 7)*
2. Email provider free tier: Resend vs Postmark sandbox. *(Day 9)*
3. ~~Phoenix Cloud free-tier limits~~ answered: 10 GiB, no auto-deletion by default (SOURCES S16, 2026-10-08).

# PitCrew — an AI launch crew for independent used-car dealers

A dealer hands over a one-page brief and an inventory spreadsheet. Four AI agents ship a **live
website**, a **launch marketing pack** (5 social posts, a launch email, a launch video) and a
**"hold this car" deposit checkout**. After launch it keeps the ads honest: when a car sells,
every ad for it comes down on its own, and the buyer gets a follow-up email.

**Nothing goes live, charges money or sends a message until the owner approves it.** Every one
of those actions passes one door, the **Action Gate**: the only process holding a key, the
only one that can deploy, publish, charge or send, and the one that fact-checks every ad
against the inventory before a human ever sees it.

| | |
|---|---|
| **Dealer site** (built and deployed by the crew) | https://copper-mile-motors.vercel.app · posts: [/social/](https://copper-mile-motors.vercel.app/social/) |
| **Agency** (owner console: approvals, runs, alerts) | https://pitcrew-gate-shr.fly.dev/console |
| **Product eval** (a real session on the deployed system) | [docs/PRODUCT_EVAL.md](docs/PRODUCT_EVAL.md) |

> The dealer, *Copper Mile Motors*, is fictional, and so are its 12 cars (VINs carry a
> deliberately wrong check digit: [data/README.md](data/README.md)). Payments run in **Stripe
> test mode**. The live URLs are up until Demo Day (2026-10-18) and may be offline after.

---

## Why this problem

In March 2026 the FTC warned **97 dealership groups** about deceptive pricing, including prices
that leave out mandatory fees and **ads for cars that are no longer available**
([S1](https://www.ftc.gov/news-events/news/press-releases/2026/03/ftc-warns-97-auto-dealership-groups-about-deceptive-pricing)).
An AI that writes ads fast makes that worse unless honesty is enforced *outside* the model. So
PitCrew's core isn't the agents — it's the gate around them. The full case, with sources, is in
[docs/PRD.md](docs/PRD.md).

---

## How it works

[![PitCrew architecture: dealer inputs, four Claude agents, the Action Gate, owner approval, controlled execution, and sold-car cleanup](https://github.com/user-attachments/assets/483a35a8-4ce6-4761-b4c0-eb782935fd04)](https://github.com/user-attachments/assets/483a35a8-4ce6-4761-b4c0-eb782935fd04)

*Click the diagram to view it at full resolution.*

<details>
<summary>Text version of the architecture</summary>

```
              brief.md + inventory.csv
                        │
                        ▼
              ┌───────────────────┐
              │ STRATEGIST  Opus  │  brand doc (versioned), no external calls
              └─────────┬─────────┘
            ┌───────────┴───────────┐   in parallel
            ▼                       ▼
   ┌──────────────────┐   ┌──────────────────┐      ┌──────────────┐
   │ WEB BUILDER      │   │ MARKETER         │      │ OPS   Haiku  │
   │ Sonnet           │   │ Sonnet           │      │ checkout on  │
   │ writes content,  │   │ 5 posts + email  │      │ reads orders │
   │ CODE fills facts │   │                  │      │              │
   └────────┬─────────┘   └────────┬─────────┘      └──────┬───────┘
            │ request              │ request               │ request
            ▼                      ▼                       ▼
  ┌─────────────────────────────────────────────────────────────────┐
  │ ACTION GATE  (FastAPI, the only key holder, public on Fly)       │
  │ 0 schema · 1 capability token · 2 idempotency key ·              │
  │ 3 honesty check · 4 owner approval · 5 execute + verify live     │
  │ + every model call (/llm proxy, $5 cap per run) · audit · traces │
  └────┬──────────────┬──────────────┬──────────────┬───────────────┘
       ▼              ▼              ▼              ▼
    Vercel         Stripe         Resend      Postgres (Supabase)
  (dealer site)  (test mode)     (email)     + Phoenix (traces)
```

</details>

- **The crew** (Google ADK, Claude models) runs in its own private Fly machine with **no keys at
  all**. Even model calls go through the gate's `/llm` proxy with a per-run capability token,
  so the gate counts every cent and stops a run at $5.
- **The honesty check** (gate step 3) runs cheapest first and stops at the first block:
  banned phrases → rules (FTC fee wording, photo labels, sold cars) → Haiku lists every claim →
  **code** checks each claim against the database → an Opus reviewer that may only flag or
  block, quoting the text. Agents read the refusal and rewrite on their own.
- **Code writes the facts, the model writes the words.** The Web Builder writes one
  `content.json`; code renders 13 pages and fills in every price, mileage and VIN from the
  database. A model that never types a price can't mistype one.
- **Idempotent by design.** Every request carries a key that names the *slot*
  (`launch-v39:post-3`), so a re-run replaces, never duplicates; a Stripe payment is keyed on
  its checkout session, so a webhook delivered twice still makes one order.
- **"Done" means verified in the real world**: a deploy is done when the live page shows the new
  build stamp, a sold car when no live page or post mentions it.
- **Observability:** one OpenTelemetry trace per run, crew and gate spans joined
  ([Phoenix](https://phoenix.arize.com)), SLOs in [`slo.json`](slo.json), alerts with a
  dead man's switch, and a heartbeat that expires holds, retries take-downs and resumes a run
  whose crew crashed.

The argued choices are in [DESIGN.md](DESIGN.md) (the first commit of this repo, written before
any code), the routes and tables in [docs/SPEC.md](docs/SPEC.md).

---

## Measured, not claimed

| What | Result | Where |
|---|---|---|
| Automated eval (38 checks: contract, gateway, guardrails, money, idempotency, verification, observability, crew) | **38 / 38** | [docs/EVALS.md](docs/EVALS.md) |
| One full launch, machine time (live on Fly) | **126 s** (target ≤ 15 min) | [PRODUCT_EVAL](docs/PRODUCT_EVAL.md) |
| One full launch, cost | **$0.57** median of 14 (target ≤ $3); a third is the gate checking | [docs/COSTS.md](docs/COSTS.md) |
| Every target declared before building (PRD §7, DESIGN §9) | **14 / 14 met**, measured (+ tokens per launch reported) | [docs/COSTS.md](docs/COSTS.md) |
| Car marked sold → every ad down, verified live | **12–14 s** on Fly; p95 88 s over all 7 sales (target ≤ 5 min) | [PRODUCT_EVAL](docs/PRODUCT_EVAL.md) |
| Same payment delivered twice, or as two Stripe event objects | **1 order** (5 parallel first deliveries: still 1) | eval M2 |
| Honesty check false alarms on honest pages | **0 / 65** (was 2 / 39 before fixes) | `eval/false_alarms.py` |
| Prompt-injection scan false alarms on real pages and brand docs | **0 / 281** (red-team inputs blocked or flagged: eval H5) | `gate/honesty/injection.py` |
| Crew killed mid-run (real SIGKILL) → resumed | finished, **0** repeated Strategist calls, one trace | eval I4 |
| Running cost | **$10.39 / month** (two Fly machines) + ~$0.57 per launch | [docs/COSTS.md](docs/COSTS.md) |

Two real runs, step by step — one good, one failing — are in [docs/trajectories/](docs/trajectories/README.md).

---

## Things that broke, and what they taught

- **Twelve car cards in one tool call** hit the model's output limit, arrived cut off, and were
  retried 11 times ($1.40). → Template + code fills the facts; every agent loop got a circuit
  breaker (3 failed tool calls → stop).
- **The honesty check refused 12 / 12 honest cards** in the first real eval: Haiku bundled
  several features into one claim. Unit tests on planted lies had all passed. → Test a guard on
  the agents' *honest* output too, and measure its false-alarm rate.
- **A browser's CORS preflight** revealed that an OpenTelemetry bug had turned every `405` into
  a `500` since day 3. No unit test sent `OPTIONS`. → Drive the real path in a real browser.
- **The database said build A was live; the site served build B** (a by-hand restore had
  bypassed the gate). → Ask the live page which build it serves, not your own records.
- **Reading a trajectory found a false block** the 38 checks missed: Haiku labelled "White" as
  a *condition* claim on a white car, and the agent deleted a true word. → Fixed (`f8b2727`).

---

## Run it

Needs Python 3.12, a Supabase project (Postgres + Auth), and keys for Anthropic, Vercel, Stripe
(test mode), Cloudflare Turnstile (test keys work) and optionally Resend and Phoenix.

```bash
git clone <this repo> && cd pitcrew
pip install -r requirements.txt
cp .env.example .env            # fill it in: every line says where the value comes from
python up.py --check            # .env, ports, database: tells you exactly what's missing
python up.py                    # gate :8080 + crew :8081, waits until ready; Ctrl-C stops both
```

Then open `http://localhost:8080/console`, log in as a Supabase user you added to
`pitcrew.members` (see the comment in `db/schema.sql`), and press **Start a launch**.

| Command | What |
|---|---|
| `python -m eval.eval --day 10` | the full eval (~$1–2: it launches the crew) · `--only H5,I3` for some checks |
| `python -m eval.live_run` | the product eval against the deployed system → `docs/PRODUCT_EVAL.md` |
| `python -m eval.trajectory <run_id>` | one run, step by step → `docs/trajectories/` ($0) |
| `python -m eval.costs` | the bill → `docs/COSTS.md` ($0) |
| `PYTHONPATH=. pytest` | 233 unit tests (honesty layers, callbacks, executors), no network |

Deploy: `fly deploy --config deploy/<gate|crew>.fly.toml --dockerfile deploy/<gate|crew>.Dockerfile --remote-only --ha=false .`
The crew app has no public IP; it reaches the gate over Fly's private network.

---

## Repo map

| Path | What |
|---|---|
| `gate/` | the Action Gate: pipeline, `/llm` proxy, honesty check (`honesty/`), executors (deploy, publish, checkout, email, unpublish), owner login + console, heartbeat, alerts, telemetry |
| `crew/` | the agents (ADK), their tools and callbacks, the site kit (code-owned layout), the launch video |
| `contract/` | the shared request/response models (Pydantic) |
| `db/` | `schema.sql` (private `pitcrew` schema, append-only audit) + `apply.py` |
| `eval/` | `rubric.json` + `eval.py` (38 checks), live run, trajectories, costs, false-alarm rate |
| `data/` | the fictional dealer's brief, inventory and photo credits |
| `docs/` | PRD, SPEC, EVALS, PRODUCT_EVAL, COSTS (budget declared vs measured), STAKEHOLDER_BRIEF (one page, non-technical), SOURCES, trajectories |
| `deploy/` | Dockerfiles + `fly.toml` for the gate and the crew |

---

## Honest limits

- **One dealer.** No multi-tenancy; the gate assumes a single machine.
- **Social posts are published to the dealer site's `/social/` page**, not to real Facebook or
  Instagram accounts. Email goes only to one test inbox (Resend's test sender).
- **Stripe test mode only.** Live payment fees and refunds are not measured; refunds are a
  human step (the heartbeat raises an alert).
- The honesty check can still be fooled by a claim Haiku never lists; the Opus reviewer is the
  backstop, not a guarantee.

---

## Credit

Built as the capstone project of an agent-engineering bootcamp. The course provided the brief
(an AI launch agency with an Action Gate and a 100-point rubric) and no starter code. The
product idea (used-car dealers, honest ads, sold-car take-down), the design, all code, the eval
and the deployment are my own work, written with Claude Code as a coding assistant. Car photos:
Wikimedia Commons, credited on each car page ([data/photos.csv](data/photos.csv)).

# Trajectories — two real runs, read step by step

The eval ([EVALS.md](../EVALS.md)) answers *does each promise hold?* A trajectory answers a
different question: *how did one real run actually go?* — which agent did what, which tool it
called with which arguments, what the gate checked and decided, what the owner approved, what
it cost, and where it stopped.

The two `.md` files here are **generated, not written**: `python -m eval.trajectory <run_id>`
reads the gate's database (runs, model_calls, actions, approvals, audit) and the run's
Phoenix trace (every agent and tool span), merges them on one clock, and writes
`<run_id>.md` (to read) and `<run_id>.json` (the raw events). It costs $0. This page is the
reading.

| | Run | Outcome | Time | Cost |
|---|---|---|---|---|
| ✅ Good | [run_3ownrqjdjq8a](run_3ownrqjdjq8a.md) | live site + 5 posts; email rejected by the owner | 871 s (≈ 60 s machine, the rest the owner deciding) | $0.60 |
| ❌ Failing | [run_vyup1c89t3kl](run_vyup1c89t3kl.md) | Marketer stopped by the circuit breaker; nothing published | 23 s | $0.30 |

---

## ✅ The good run — the owner's launch from the live console (2026-10-11)

This is the launch the owner started by hand from the console on Fly, not an eval launch. Its
build `bld_48843def4168` is the site that is live today.

**What happened, in order**

1. **0–32 s · Strategist (Opus 5.5).** One tool call, `submit_brand_doc`: the brand doc v39
   ("Honest used cars from a family lot in Marietta, since 2009"). Saved as a resume point.
2. **32 s · Web Builder and Marketer start at the same moment** (a `ParallelAgent`). Each one
   first calls `list_cars` — the labelled car list from the gate, the only inventory they see.
3. **38 s · Web Builder** writes ONE file, `content.json` (headline, copy, which car leads).
   Code, not the model, fills every price, mileage and VIN into 13 pages. Then `request_deploy`.
4. **39 s · the gate checks the site:** banned phrases → rules → 14 parallel Haiku calls list
   every claim (366 of them) → code checks each one against the database → 14 parallel Opus
   reviewer calls. All pass. The deploy now **waits for the owner**.
5. **46–54 s · Marketer** saves 5 post drafts and a launch email, then asks the gate to publish
   each. Same checks, one post at a time.
6. **57 s · one post is refused.** Post 3 said *"2021 Toyota RAV4 XLE. White, …"*. Haiku
   labelled "White" as a **condition** claim, and conditions are never allowed ("we can't
   verify them"). But the car **is** white — it's in the inventory. A **false block**.
7. **59 s · every request is waiting.** From here the machine is idle; the clock is the owner.
8. **265–376 s · the owner approves** the site and four posts. Each one deploys and is
   **verified live** before it's marked done (7–14 s each).
9. **426 s · the owner rejects the email** ("sending email is not built yet" — that was Day 8;
   email shipped on Day 9).
10. **430 s · the Marketer reacts to the refusal by itself:** it rewrites post 3 *without the
    word "White"* and asks again (attempt 2). It passes; the owner approves it at 857 s.
11. **868 s · Ops (Haiku 5.5)** asks to enable checkout. It was already on, so the gate's idempotency
    key answers `repeat` (audit row) — no second approval, no second Stripe probe. It reads the
    orders. Run `done`.

**What it shows**
- **Most of the time is human.** ~60 s of machine work, ~13 min of waiting for approvals.
  That's the design: nothing public happens without the owner (DESIGN §3).
- **The checker costs about as much as the writers.** Of $0.60, $0.20 is the gate's own
  checking (Haiku + Opus), billed to the run so the $5 cap sees it.
- **Refusals are recoverable.** The agent read the refusal, rewrote, and asked again — no
  human had to edit text.
- **…but a false block has a real cost.** The rewrite deleted a *true* fact and the owner
  waited ~7 more minutes. Found by reading this trajectory; **fixed in `f8b2727`**: a "condition"
  claim now passes when every word matches one spec column of that car's row ("White" on the
  white RAV4), while "clean white", "red" on the RAV4, or "White" with no car still block.
  Replaying the real post through Haiku 6 times gave 0 more "condition" labels: the mislabel is
  rare, which is exactly why only a real run found it.

---

## ❌ The failing run — the Marketer that couldn't find its brand doc (2026-10-11, Day 7)

An eval launch that **reused** an existing brand doc (the Strategist step was already saved,
so the run skipped it — that's how resume works).

**What happened, in order**

1. **0.2 s · Strategist skipped** — its saved step is replayed instead of calling Opus again.
2. **0.3 s · Web Builder and Marketer start.** The Web Builder does its job normally: content,
   `request_deploy`, the gate checks pass (13 Haiku + 13 Opus calls), the site **waits for the
   owner**.
3. **13 s · Marketer** writes 5 posts and an email — good, on-brand drafts.
4. **22 s · every `request_publish_post` fails:** *"no brand doc in this run yet"*.
   The cause: the replayed Strategist step restored its **text output** but not the
   **brand doc version number** the Marketer's tools read to name the campaign
   (`launch-v<version>`). The brand doc existed; this run just couldn't see its number.
5. **22 s · the circuit breaker trips** after 3 failed tool calls in a row:
   `RuntimeError: marketer stopped`. The run fails with that reason, written in the run row.
6. **113 s · the owner rejects the waiting site deploy** — the run it belonged to had failed.

**What it shows**
- **The circuit breaker did its job.** Without it the model would retry the same doomed call
  until the budget ran out (Day 4 lesson: a cut-off loop once burned $1.40). Here: 3 tries,
  stop, **$0.30**, a clear reason.
- **A failed run leaves nothing half-public.** No post went out; the site deploy was still
  behind an approval, and the owner turned it down. The gate is why a crash in the crew
  can't publish anything.
- **The bug was in resume, not in an agent.** A resumed step must restore *every* piece of
  state later steps read, not only its output. **Fixed in `c5d7a1b`** (steps now save and
  restore extra state); every full launch since names its campaign from the version (the good
  run above: `launch-v39`).

---

## How to make another one

```bash
cd FDE_Projects/pitcrew
set -a && source .env && set +a
PYTHONPATH=. python -m eval.trajectory run_xxxxxxxxxxxx [run_yyy…]
```

Needs `DATABASE_URL`, `PHOENIX_COLLECTOR_ENDPOINT` and `PHOENIX_API_KEY`. Tool arguments are cut
at 110 characters. No shopper names or emails appear: the crew never sees them (the gate fills
them in at send time).

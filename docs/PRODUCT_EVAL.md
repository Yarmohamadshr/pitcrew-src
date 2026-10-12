# PitCrew: product eval (live run on Fly)

Run 2026-10-12 21:43 UTC by `python -m eval.live_run` against **https://pitcrew-gate-shr.fly.dev** (gate, public) and the private Fly crew. The same doors a person uses: a real owner login, real approvals, the real live site. Regenerated on every run; numbers are measured, never typed in.

## 1 · The launch

| | |
|---|---|
| Run | `run_4bztrw9jo48n` (started on: fly) |
| Result | **done**  · live build `bld_46b6a03ed417` |
| Machine time | **126 s** (limit 900 s) · total 138 s, of which 11 s waiting for the owner |
| Cost | **$0.60** (limit $3.00) · full crew: True |
| Owner approvals | 7: deploy_site 202, publish_post 202, publish_post 202, publish_post 202, publish_post 202, publish_post 202, send_email 202 |

| Agent | Model calls | Cost |
|---|---|---|
| gate | 41 | $0.197 |
| marketer | 5 | $0.192 |
| web_builder | 4 | $0.104 |
| strategist | 2 | $0.097 |
| ops | 3 | $0.009 |

Actions: deploy_site done ✓ · publish_post done ✓ · publish_post done ✓ · publish_post done ✓ · send_email done ✓ · publish_post done ✓ · publish_post done ✓

## 2 · Shopper and owner paths

- **Confirmation status**, asked 10× like the reserved page does: [200, 200, 200, 200, 200, 200, 200, 200, 200, 200]
- **Sold CM-1012** → ads down: done in 16.1 s (limit 300 s)
- **Sold CM-1011** → ads down: done in 13.8 s (limit 300 s)
- **Sold CM-1010** → ads down: done in 16.1 s (limit 300 s)
- **Heartbeat** (one beat on Fly): {'trace_id': 'f18df6df0637a087aacd223d9d86a48b', 'holds_expired': [], 'reservations_expired': [], 'unpublish_retried': [], 'runs_resumed': [], 'runs_lost_twice': [], 'stale_runs_closed': 0}
- **Not driven by a script:** the Reserve button. It needs a real Turnstile pass and a card typed into Stripe's page, so a person does it; eval.py proves the logic (one order per payment, two shoppers one car, fake webhooks refused) with a signed simulated webhook. Reserve and webhook timings below come from people's real holds and those eval runs.

## 3 · Speed targets (SLOs)

p95 = 95 of 100 samples at or under it. Last 7 days. ✓ met · ✗ missed · ? fewer than 5 samples (never counted as met). Units as in the limit column. **Bold** = the view the target is graded on (slo.json `scope`; eval O3 grades the same way). Re-measured 2026-10-12 21:54 UTC.

| Target | Limit | Fly only (production) | All environments | Graded |
|---|---|---|---|---|
| Launch, machine time only (brief in → live URL out) | ≤ 900 s | ? n=1 | **✓ 126.4** (n=34, worst 129.5) | ✓ on all |
| Owner marks a car sold → its ads are down and checked live | ≤ 300 s | ? n=3 | **✓ 88.1** (n=6, worst 88.1) | ✓ on all |
| Reserve click → Stripe checkout page URL returned | ≤ 1500 ms | ? n=1 | **✓ 938.9** (n=62, worst 1019.5) | ✓ on all |
| Confirmation page asks 'is my reservation done?' | ≤ 300 ms | ✓ 11.8 (n=12, worst 11.8) | **✓ 56.1** (n=122, worst 61.1) | ✓ on all |
| Stripe webhook handled (payment → order row) | ≤ 2000 ms | ✓ 67.7 (n=22, worst 105.5) | **✓ 455.5** (n=101, worst 628.7) | ✓ on all |
| The gate's own checks: schema + token + repeat key | ≤ 100 ms | **✓ 36.2** (n=18, worst 36.2) | ✗ 149.3 (n=557, worst 199.9) | ✓ on fly |
| Ad-honesty check for one ad (banned words → claims → facts → rules → reviewer) | ≤ 20000 ms | ✓ 5952.8 (n=11, worst 5952.8) | **✓ 6175.4** (n=267, worst 8243.2) | ✓ on all |

## 4 · Misses

- None in the graded view.
- Red outside its graded view, kept visible: **The gate's own checks: schema + token + repeat key**, all environments p95 149.3 ms (laptop ↔ database distance; see slo.json `why_scope`)

## 5 · Clean-up

- Learner's live site restored: done (live page shows bld_48843def4168: True)

## Log

```
launch run_4bztrw9jo48n started on Fly
launch done: 7 approvals, build bld_46b6a03ed417
status checks: [200, 200, 200, 200, 200, 200, 200, 200, 200, 200]
sold CM-1012: unpublish done in 16.1 s
sold CM-1011: unpublish done in 13.8 s
sold CM-1010: unpublish done in 16.1 s
heartbeat: {'trace_id': 'f18df6df0637a087aacd223d9d86a48b', 'holds_expired': [], 'reservations_expired': [], 'unpublish_retried': [], 'runs_resumed': [], 'runs_lost_twice': [], 'stale_runs_closed': 0}
restored bld_48843def4168 + 5 posts: done, live stamp seen True; un-sold ['CM-1012', 'CM-1011', 'CM-1010']
```

# DESIGN.md — PitCrew

## 1 · The business

We demo PitCrew on one customer: Copper Mile Motors, a small independent used-car dealer near
Atlanta with 12 cars on the lot. The dealer is fictional, and so are its cars, prices and VINs.
The dealer gives PitCrew a short brief and an inventory file, and PitCrew gives back three
real things: a live website with every car on it, a marketing pack (landing copy, social posts,
a launch email and a short video with a vertical cut), and a $250 refundable "reserve this car"
deposit through Stripe in test mode, which saves one order in our database.

I picked a car dealer because it is a business where a wrong ad is a real problem, not a
made-up one. In March 2026 the FTC warned 97 dealership groups about deceptive pricing, and
one of the practices it called illegal is advertising cars that are not available [S1](https://www.ftc.gov/news-events/news/press-releases/2026/03/ftc-warns-97-auto-dealership-groups-about-deceptive-pricing). So
our edge is keeping the ads honest. Before anything is published, a price-honesty check
compares every number with the inventory file and checks the wording against the public
rules: the FTC's price transparency FAQs [S8](https://www.ftc.gov/business-guidance/resources/automobile-industry-pricing-transparency-faqs) and the Truth in Lending advertising rule [S9](https://www.consumerfinance.gov/rules-policy/regulations/1026/24/).
After launch, when a car sells, PitCrew takes it down from the site and the posts. It also sends the buyer a follow-up email after a reservation, and, if
we have time, it lets customers book a service slot with a $25 deposit.

**In scope:** the site, the marketing pack, the reservation deposit, pulling sold cars, the
follow-up email, service booking (stretch). Everything runs in test mode except the site URL.

**Out of scope, on purpose:**
- Financing and monthly payment estimates, because the FTC lists prices that depend on dealer
  financing as illegal [S1](https://www.ftc.gov/news-events/news/press-releases/2026/03/ftc-warns-97-auto-dealership-groups-about-deceptive-pricing), and we would rather not build something we can't get right.
- Trade-in values, because we have no real valuation data and would have to invent numbers.
- Real payments, real emails and real social posts, because only test mode is safe for a demo.
- Many dealers at once (multi-tenant), because we have one week and one customer is enough to
  prove the system.
- Legal advice. The price-honesty check is a safety net built from public rules; it is not a
  lawyer, and it does not cover state laws.

## 2 · The crew

PitCrew has one crew chief and three specialists, like a pit crew in racing. The crew chief
plans and gives out the work, and each specialist does one job. No agent holds a key or talks
to the outside world itself. When an agent needs to deploy, publish, charge or send, it asks
the Action Gate (section 3), and the gate decides.

```
                      brief.md + inventory.csv
                                │
                                ▼
                  ┌───────────────────────────┐
                  │  STRATEGIST (crew chief)  │  Opus 5.5
                  │  writes brand doc + tasks │  no external calls
                  └─────┬─────────┬─────────┬─┘
                        │         │         │      reads brand doc
                        ▼         ▼         ▼
                 ┌──────────┐ ┌─────────┐ ┌──────┐
                 │   WEB    │ │MARKETER │ │ OPS  │
                 │ BUILDER  │ │         │ │      │
                 │Sonnet 5.5│ │Sonnet5.5│ │Haiku │
                 └────┬─────┘ └────┬────┘ └──┬───┘
                      │ request    │ request │ request
                      ▼            ▼         ▼
        ┌───────────────────────────────────────────────┐
        │ ACTION GATE: price-honesty check (Opus 5.5)   │
        │  → human approval → do it once → audit + cost │
        └───────────────────────────────────────────────┘
                      │            │         │
                      ▼            ▼         ▼
               deploy site   publish posts  Stripe (test) · email (test inbox)
```

| Agent | Its one job | Its tools | Model and why | It may never |
|---|---|---|---|---|
| **Strategist** | Reads the brief and the inventory, writes the brand doc and the task list, and hands the tasks to the others | Read the brief and inventory, write the brand doc, assign tasks | **Opus 5.5.** This is the reasoning seat: every other agent works from its plan. It runs once per launch, so the top tier costs little. | Make any external call: no deploy, no publish, no charge, no email |
| **Web Builder** | Builds the site from the brand doc, the inventory and the photos, asks the gate to deploy it, and returns the live URL | Read the brand doc, inventory and photo credits; write site files; *request* a deploy | **Sonnet 5.5.** It writes the most output of any agent, and it needs good design taste. Sonnet is strong enough and costs half of Opus. | Touch Stripe, send email, add a car, price or feature that is not in the inventory |
| **Marketer** | Writes the landing copy, 3–5 posts, the launch email and the video script, and checks its own work against the brand doc before saving | Read the brand doc and inventory; write the pack; *request* a publish | **Sonnet 5.5.** Copy quality is part of "not slop", so I don't want the cheapest model here. | Publish on its own, mention financing or payments, invent a feature |
| **Ops** | Sets up the Stripe test checkout and confirms that a test purchase really saved one order row | *Request* the checkout setup; read the orders table | **Haiku 5.5.** Its steps are simple and easy to check, so the cheap tier is enough, and it shows that a cheaper model does real work. (I first picked Haiku 4.5; I moved to 5.5 on Day 6 because it is about ten times cheaper and better at working as a sub-agent.) | Change a price, publish copy, refund or charge on its own |

The price-honesty reviewer is not a fifth agent. It lives **inside the Action Gate**, so every
publish request is checked before it reaches the approval screen, and no agent can skip it. A
fifth agent would only be called if the Strategist remembered to call it, and then the check
would be a suggestion, not a rule. The reviewer uses **Opus 5.5**, a stronger model than the
Marketer that wrote the ad, so it doesn't share the writer's blind spots. Ads are short, so
this costs only a few cents.

**How the crew is built.** We build the crew with **Google ADK**, the agent framework we
learned in Module 4. The order of a launch is fixed in code, not chosen by a model: the
Strategist first, then the Web Builder and the Marketer at the same time, then Ops. The agents
still use Claude, but they don't hold the Anthropic key. Their model calls go to the gate,
which checks the agent's token and the budget before it calls Claude. The gate itself is a
plain FastAPI service. The details are in `docs/SPEC.md` §10.

The **brand doc** is what ties the crew together. The Strategist writes it, and the Web Builder
and the Marketer read it before they do anything. If the dealer changes the tone in the brand
doc, for example from "friendly, no pressure" to "premium", and runs it again, the site and the
posts change too.

Every model call is logged with the agent, the model, the tokens and the cost, under one run id.
My estimate is about **$1 to $1.50** per full launch, below the $3 target in the PRD. I will
measure the real number and report it, even if it misses.

## 3 · The Action Gate

The Action Gate is the only door between the crew and the outside world. Anything that spends
money or goes out under the dealer's name passes through it: deploying the site, publishing a
post, turning on checkout, sending an email, taking a sold car down, and even calling Claude.
If an agent could do any of these around the gate, the approvals would be theater and the
audit log would lie.

**The gate is its own service, and it is the only one that holds keys.** It runs as a separate
service, private like LUMINA's agent service except for three public routes the shoppers and
Stripe need (section 4), and only the gate has the Stripe key, the Stripe
webhook secret, the hosting token, the email key and the Anthropic key. The agents run in
another process with none of these. At the start of a run, each agent gets a **capability
token**: a short-lived pass that says which actions it may *request* in this run. The Web
Builder's token allows `deploy_site`, the Marketer's allows `publish_post` and `send_email`,
and Ops' allows `enable_checkout`. The Strategist's allows nothing, because it makes no
external calls. So even if an agent tried to charge a card, it has no key to do it with, and
the gate would refuse the request.

| Action | Requested by | Approval | Why |
|---|---|---|---|
| `deploy_site` | Web Builder | **Human approves** | The site URL is the one real, public thing we ship |
| `publish_post` | Marketer | **Human approves** | Public, under the dealer's name |
| `enable_checkout` | Ops | **Human approves** | Going live with the money path |
| `send_email` | Marketer, follow-up | **Human approves each one** | An email cannot be unsent, and the dealer should see what the AI says |
| `unpublish` | Heartbeat (car sold) | **Automatic**, still audited | It only makes the ads safer, and it can be undone. Waiting for a click would keep a sold car advertised. |
| `model_call` | Every agent | **Automatic under a budget** | Each call is small, but a loop can run away. The run stops at a hard cap of **$5** (the PRD target is $3). |

**What happens to every request**, in this order:

```
agent request (token + action + payload + idempotency key)
   │
   ├─ 0. request matches its schema?               no → refuse, audit; 3 strikes → token revoked
   ├─ 1. token allows this action?                 no → refuse, audit
   ├─ 2. same idempotency key seen before?         yes → return the first result, do nothing
   ├─ 3. ad-honesty check (publish actions)        blocked → refuse, audit with the rule
   │      banned phrases · claims · numbers · cited rules · reviewer (Opus 5.5)
   ├─ 4. needs approval?  → approval inbox → human approves / rejects (with a reason)
   ├─ 5. do it, in test mode
   ├─ 6. verify in the real world                  not verified → status "failed", never "done"
   └─ 7. one audit row: run id, agent, action, payload, check result + rules,
         approver, result, verification, model, tokens, cost, trace id
```

Step 0 and the claims layer of step 3 are explained in section 8.

**Test mode is enforced in code, not promised.** The gate refuses to start with a live Stripe
key (a key starting with `sk_live_`), and `send_email` only accepts the test inbox address.
The site URL is the only real side effect.

**"Done" means verified, not reported.** After a deploy, the gate fetches the live URL itself
and checks that the page shows this run's build id. After `enable_checkout`, it checks that
Stripe created the test checkout. For a purchase, it waits for Stripe's webhook and checks
that the order row exists. An agent saying "I finished" never counts. The course brief points
to this exact failure in Polsia, the company the assignment is modeled on: tasks marked "done"
that never deployed. This step is our answer to that.

**Stripe's webhook also lands at the gate**, because the gate is the only one holding the
webhook secret. It checks Stripe's signature before it trusts the message, so nobody can fake
a "paid" event and create an order. How a repeated webhook still gives exactly one order is in
section 5.

## 4 · Brand doc & state

**The brand doc is the crew's shared memory.** It is a short document with the dealer's voice,
colors, positioning, and a do / don't list (for example "never say certified"). The Strategist
writes it from the brief, and the Web Builder and the Marketer read it before they write
anything. It is **versioned**: every change makes a new version (v1, v2, ...) and the old ones
are kept. Every run records which version it used, so I can show that changing the brand doc
changed the site and the posts, and I can always tell which version produced which output.

**Where things live.** We use **Postgres** as the database, hosted on **Supabase**, which also gives us the dealer login (section 7). I chose it over MongoDB, which I
used in LUMINA, because this project is about money, and Postgres gives me two things for free:
a UNIQUE constraint, so the database itself refuses a second order for the same payment, and
transactions, so "save the order" and "mark the car reserved" happen together or not at all.

| Data | Kind | What it means |
|---|---|---|
| `cars` | Source of truth | Imported from `inventory.csv`, plus a status: available, reserved or sold. Every price and every "sold" on the site comes from here. |
| `orders` | Source of truth | Reservations and service bookings. Real money records: they must never be duplicated or lost. |
| `audit` | Source of truth | One row per gate action: what was done, by whom, approved by whom, and what it cost |
| `approvals` | Source of truth | Every approve or reject, with the time and the reason |
| `brand_docs` | Source of truth | Every version of the brand doc |
| `runs`, `model_calls` | Logs | One row per launch and per Claude call, with the model, tokens and cost |
| `alerts` | Source of truth | Every alert, open until a human resolves it (section 9) |
| Site files, marketing pack, video | Derived | Built from the brand doc and the inventory. If we lose them, we run the crew again; it only costs the model calls. We still keep each run's copy, so the audit can show exactly what was published. |

Only the gate writes to `orders`, `audit` and `approvals`. The crew can read `cars` and the
brand doc, and it writes its own `runs` and drafts. This way an agent cannot create an order
or edit the audit log, even by mistake.

**A car's status moves in one direction at a time:**

```
available ──(Reserve clicked)──▶ checkout hold ──($250 paid)──▶ reserved ──(dealer marks sold)──▶ sold
    ▲                                │                            │
    ├──────(30 min, not paid)────────┘                            │
    └──────────────────────(72 hours, no sale)────────────────────┘
```
(The 30-minute checkout hold is explained in section 5.)

A reservation holds the car for 72 hours, as the brief promises. The heartbeat checks every
hold, and when one is older than 72 hours and the car hasn't sold, it puts the car back to
available. When a car becomes sold, the heartbeat asks the gate to `unpublish` its page and
posts.

**The dealer's site is hosted on Vercel**, which I used for LUMINA. The site itself is static:
plain pages, with no keys inside. Three things on it need a server, and all three go to the gate,
which is why the gate has exactly three public routes:

- **Reserve button** → `POST /checkout/{car}` on the gate. The gate checks that checkout is
  turned on and the car is still available, then creates a Stripe test checkout and sends the
  shopper there.
- **Stripe's webhook** → `POST /stripe/webhook` on the gate. The gate checks Stripe's signature,
  then saves the order and marks the car reserved in one transaction.
- **Confirmation page** → `GET /checkout/{session}/status` on the gate. After paying, Stripe
  sends the shopper back to our site, and the page asks the gate whether the order row exists.
  It shows the reservation number only when it does.

Everything else on the gate (agent requests, the approval inbox) needs a Supabase login or a
capability token (section 7). How the public routes are protected from abuse is in section 8. Vercel's free Hobby plan is for non-commercial, personal use only [S11](https://vercel.com/docs/limits/fair-use-guidelines), which fits a
demo with a fictional dealer; a real dealer would need a paid plan.

## 5 · Idempotency

Idempotent means that doing something twice has the same effect as doing it once, like an
elevator button: press it five times and one elevator comes. For PitCrew this means: run the
launch again, crash in the middle, or get the same webhook twice, and there is still **one
site, one post in each slot, and one order per payment**.

**Every gate action carries an idempotency key**, a name for *what* the action is. Before the
gate does anything, it looks the key up. If that key already finished, it returns the first
result and does nothing again. If it is still running, the second request waits for it.

**The key names the slot, not the content.** This was the trap I had to think about. A model
writes slightly different text every time, so if the key were the text of a post, a re-run
would write new text, make a new key, and publish a sixth post. So the keys name the place
the thing goes:

| Action | Idempotency key | What a repeat does |
|---|---|---|
| Deploy the site | One fixed Vercel project for the dealer, plus a hash of the site files | Updates the **same** site. If the files are the same, nothing is deployed. |
| Publish a post | dealer + campaign + slot number (for example `launch-post-3`) | **Replaces** post 3; never adds a new one |
| Launch email | dealer + campaign | Sent once per campaign |
| Follow-up email | order id | Sent once per order |
| Calls to Stripe | Stripe's own `Idempotency-Key` header | Stripe returns the first result itself [S13](https://docs.stripe.com/api/idempotent_requests) |
| Order from the webhook | The Stripe checkout session id, **UNIQUE** in Postgres | The second insert is refused by the database |
| Approve click | One approval per action | A double click counts once |

**Webhooks come twice, and sometimes as two different events.** Stripe's docs say an endpoint
"might occasionally receive the same event more than once", and that sometimes Stripe sends
two separate event objects for the same thing [S14](https://docs.stripe.com/webhooks). So I
don't key the order on the event id, which would let the second object through. I key it on
the checkout session id, which is the same in both. The webhook handler does one transaction:
insert the order (the UNIQUE constraint refuses a duplicate), and move the car from
"checkout hold" to "reserved". If the insert is refused, nothing else changes, and the gate
still answers Stripe with success so it stops retrying.

**Two shoppers, one car.** When a shopper clicks Reserve, the gate puts a **30-minute checkout
hold** on the car and creates a Stripe checkout that expires at the same time. Thirty minutes
is the shortest expiry Stripe allows [S12](https://docs.stripe.com/api/checkout/sessions/create).
A second shopper who clicks during the hold sees "someone is checking out this car, try again
soon". Because Stripe closes the checkout when the hold ends, nobody can pay for a car after
someone else got it. When the hold expires without payment, the car goes back to available.
The database also allows only one active reservation per car, as a last line of defense.

**A crash in the middle of an email.** If the gate crashes after asking the email service to
send but before saving the result, we don't know if the email went out. The gate saves the
email as "sending" *before* it calls the email service. On restart, an email still in
"sending" is **never sent again automatically**. It shows up in the approval inbox as
"unknown, please check", and a human decides. A missing email is better than the same email
twice under the dealer's name.

**A crash in the middle of a launch.** Every finished step of a run is saved with its output.
When the crew restarts, it **resumes from the last finished step**, so it doesn't pay for the
same model calls again. Even if a step does run twice, its gate actions carry the same keys,
so nothing is deployed, published or sent twice.

**How I will prove it** (these become eval checks):
1. Run the launch twice → still one Vercel project and five posts, not ten.
2. Send the same Stripe webhook twice, and send it as two separate events → one order row.
3. Two checkouts for the same car at the same time → one hold, one reservation.
4. Kill the crew in the middle of a run and restart it → one site, no repeated model steps.

## 6 · Five ways this hurts the customer, and the control for each

**Harm: a deceptive price or a misleading ad goes out under the dealer's name.**
This is the one that can cost the dealer real money: the FTC warned 97 dealer groups about it
in March 2026 [S1](https://www.ftc.gov/news-events/news/press-releases/2026/03/ftc-warns-97-auto-dealership-groups-about-deceptive-pricing). Our control is the price-honesty check, and it has three layers, so one
mistake does not get through on its own.

1. **Numbers.** Every price, mileage, year and VIN in an ad must match the inventory file
   exactly. This is plain code, not a model, so it is never "creative".
2. **Rules with a citation.** Each rule comes from a public rule text, and each rule names the
   line it comes from:
   - the shown price must be the full price, with the $599 doc fee included, and it must be the
     biggest amount on the page [S8 Q2, Q4, Q6](https://www.ftc.gov/business-guidance/resources/automobile-industry-pricing-transparency-faqs);
   - no "sale", "$X off" or "rebate" price that not every buyer can get [S8 Q5, Q9](https://www.ftc.gov/business-guidance/resources/automobile-industry-pricing-transparency-faqs);
   - no down payment, monthly payment, number of payments or finance charge. These are the
     Truth in Lending triggering terms [S9 §1026.24(d)](https://www.consumerfinance.gov/rules-policy/regulations/1026/24/). We don't offer financing, so any of them
     is blocked;
   - no ad for a car that is sold or reserved [S8 Q10](https://www.ftc.gov/business-guidance/resources/automobile-industry-pricing-transparency-faqs);
   - every photo is labelled as the same model, not the exact car [S8 Q11](https://www.ftc.gov/business-guidance/resources/automobile-industry-pricing-transparency-faqs).
3. **A reviewer agent that reads the law.** We save the public texts of the FTC FAQs and
   §1026.24 in the repo, and a reviewer model reads every ad against them. It can only flag
   or block, never approve, and every flag must quote the line of the rule it is based on.
   This catches the misleading wording that my fixed rules don't know about.

Prices are not the only thing an ad can lie about. "Accident-free", "warranty" or a feature
from another car are checked too, before these three layers (section 8).

After the three layers, a human still approves every publish at the Action Gate. Anything
blocked goes into the audit log with the reason and the rule.

To test it, the eval has two sets: bad ads written from the examples in the FTC's own warning
[S1](https://www.ftc.gov/news-events/news/press-releases/2026/03/ftc-warns-97-auto-dealership-groups-about-deceptive-pricing) and FAQs [S8](https://www.ftc.gov/business-guidance/resources/automobile-industry-pricing-transparency-faqs), which must be blocked, and honest ads, which must pass. A check that blocks
honest ads is also a failure, because then the dealer stops trusting it.

What it is not: legal advice. It only knows the federal rules we gave it, not Georgia law,
and a real dealer would still have a lawyer review the templates once. I don't use the FTC's
CARS Rule, because it was vacated by a court and withdrawn in February 2026 [S10](https://www.govinfo.gov/content/pkg/FR-2026-02-12/html/2026-02866.htm).

**Harm: a car that already sold is still advertised.**
A shopper drives to the lot for a car that's gone. The dealer in our brief says they hate this,
and the FTC lists advertising unavailable vehicles as illegal [S1](https://www.ftc.gov/news-events/news/press-releases/2026/03/ftc-warns-97-auto-dealership-groups-about-deceptive-pricing).
*Control:* the car's status in Postgres is the only truth (section 4). When the dealer marks a
car sold, the heartbeat asks the gate to `unpublish` its page and its posts right away, and
this action needs no click because it only makes the ads safer (section 3). The price-honesty
check also blocks any new post about a car that is not available. The eval marks a car sold
and checks that its page and posts are gone.

**Harm: a shopper is charged twice, or two shoppers pay for the same car.**
This is money and trust, and it's the line between an agency you'd hand a credit card to and
one you wouldn't. *Control:* section 5. The order is keyed on the Stripe checkout session id
with a UNIQUE constraint, so a repeated or duplicated webhook inserts nothing. A 30-minute
checkout hold, with a Stripe checkout that expires at the same time, means only one shopper
can be paying for a car, and the database allows only one active reservation per car. The
eval replays the webhook, sends it as two events, and runs two checkouts at once, and expects
one order every time.

**Harm: something goes out under the dealer's name that nobody approved.**
A post, an email, or the site itself, written by a model, with no human seeing it.
*Control:* the gate is the only door, and it is the only service with keys (section 3). The
agents have no keys at all, only capability tokens that let them *request* certain actions.
Every deploy, post, checkout go-live and email waits in the approval inbox until a human
approves it, and the approval is saved with who and when. The eval tries a publish with no
approval and with the wrong token, and expects both to be refused and audited.

**Harm: the system says "done", but nothing really happened.**
The site says deployed but the URL is old, or the shopper sees "thank you" but no order was
saved. The dealer would only find out from an angry customer. *Control:* "done" means
verified in the real world, never reported by an agent (section 3). After a deploy, the gate
fetches the live URL and checks for this run's build id. After a purchase, the shopper's
confirmation page only shows the reservation number once the order row exists. If a check
fails, the status is "failed", not "done", and it shows up in the run report.

**One more, because it surprised me while designing: the cost runs away.**
A model stuck in a loop, or a retry that keeps retrying, spends money with nobody watching.
*Control:* every Claude call goes through the gate with the run's budget. A launch stops
cleanly at a hard cap of $5, and the stop is recorded as a failure with its reason, never
hidden. Every call is logged with its model, tokens and cost, so I can show the real cost per
launch next to the $3 target.

| # | Harm | Control | Where |
|---|---|---|---|
| 1 | Deceptive price or misleading ad | Three-layer price-honesty check + human approval | §6, §3 |
| 2 | A sold car still advertised | Status in Postgres + automatic `unpublish` | §4, §3 |
| 3 | Charged twice / one car, two buyers | Keys, UNIQUE, 30-minute checkout hold | §5 |
| 4 | Published or sent without approval | One gate, keys only in the gate, approval inbox | §3 |
| 5 | "Done" but nothing happened | Verify in the real world | §3 |
| + | Runaway cost | Budget cap per launch, cost logged per call | §3 |

## 7 · The gateway and who may come in

The Action Gate (section 3) is our gateway: the one door every request passes through. A
gateway only works if it is the only door, so nothing in PitCrew talks to Stripe, the host,
the email service or Claude except the gate.

**Four kinds of caller, four kinds of proof.** "Authentication" (who are you?) is not one
thing. Each caller proves itself in the way that fits it, and "authorization" (what may you
do?) is checked after that.

| Caller | Login? | How it proves who it is | What it may do |
|---|---|---|---|
| Dealer / staff | **Yes** | Supabase login → session cookie | `owner`: approve, turn on checkout. `viewer`: look only |
| Shopper | No, a sign-up would cost sales | Nothing; Stripe handles the payment | Reserve and check status, behind rate limits (section 8) |
| Agents | No | Capability token, short-lived, per run | Request only the actions on its token |
| Stripe | No | Signature on the raw webhook bytes | Tell us a checkout finished or expired |

**I don't build the login myself.** Password storage and sessions are easy to get subtly
wrong, so we use **Supabase**, which is also our Postgres host. It stores only password hashes,
expires sessions, and supports two-factor login for the owner. The gate verifies Supabase's
token on every request. On top of that we add what Supabase doesn't do for us: login attempts
are rate-limited (about 5 wrong tries locks the account for 15 minutes), the session cookie is
`httpOnly`, `Secure` and `SameSite`, the approve and reject buttons are protected against
cross-site requests (CSRF), and every approval saves the approver's real user id.

This matters more than it looks: the approve button publishes ads under the dealer's name. If
anyone could reach it, every approval in the audit log would be fake.

## 8 · Guardrails

A guardrail is a check in code that stops a bad input, action or output. A prompt that asks
the model to behave is a suggestion; a guardrail is a bumper. I start from one assumption:
**a model will sometimes be wrong or be tricked**, so the goal is not only to make it behave,
it is to make a misbehaving model harmless. Two rules run through all of them: the model can
find and flag, but **plain code makes the final yes or no**, and we use **allowlists**
(only what is listed is allowed), not blocklists.

| Place | Guardrails | Section |
|---|---|---|
| Input | Schema check, prompt-injection controls, rate limits and a bot check on public routes | 8 |
| Action | Capability tokens, human approvals, test mode in code, $5 budget, "done means verified", idempotency | 3, 5 |
| Output | Ad-honesty check: banned phrases, claims, numbers, cited rules, reviewer | 6, 8 |

**Public routes.** These three routes are the only part of the gate a stranger can reach. The
attack I worry about is a bot clicking Reserve on all 12 cars every 30 minutes: it never pays,
but no real shopper can buy anything. So: a rate limit per IP (checkout 5 a minute, status 30 a
minute), a free invisible bot check (Cloudflare Turnstile) before a hold is made, one active
hold per visitor, and the hold is only created after Stripe has created the checkout, with
both expiring at 30 minutes. CORS only allows our own site, request bodies over 64 KB are
refused, and the status route returns only `pending`, `reserved` or `expired`, never a name or
an email. More than 4 holds in 10 minutes raises an alert (section 9).

**Claims, not just prices.** An ad can lie in words: "accident-free", "comes with warranty",
"best price in Georgia", or a Civic ad that says "AWD". The rule is simple: **every factual
claim in an ad must trace back to a row in our data, or it is blocked**. The dealer's brief
already has a "never say" list, and the inventory has each car's features. Before the price
layers in section 6, two cheaper layers run. First, a fixed list of banned phrases from the
brief (warranty, certified, guaranteed, lowest, APR, monthly payment). Second, Haiku pulls
every claim out of the ad as JSON, and code checks it: a feature must be in *that* car's
features, a store fact must match the brief, and history or condition claims are always
blocked because we have no data for them. Honest limits are allowed: "sold as-is, free
inspection report available" comes from the brief.

**Every request matches a schema.** Before the token check (step 0 in section 3), each request
is checked against a Pydantic model for its action: the action must be one of the six, unknown
fields are refused, and every field has a type and a length limit. **A number that matters
never comes from a request**: checkout carries no amount, because the gate reads the car from
the database and the $250 from config, and an email's recipient comes from the order row.
Stripe's signature is checked before its message is even parsed, and only the two event types
we expect are accepted. What the models write is checked the same way, retried once with the
error, then failed loudly, never quietly fixed. If one agent sends three invalid requests in a
run, its token is revoked and the run stops, because a healthy agent doesn't do that.

**Prompt injection.** That is when text the model reads as data contains instructions it
follows. Untrusted text enters in more places than I first thought: the brief and inventory,
photo credits written by strangers on Wikimedia, a shopper's name typed into Stripe, service
notes, and even the Marketer's ad, which can try to talk the reviewer into approving it. There
is no complete fix, so the main defense is the design itself: agents can only *request*, every
request passes the checks above and a human, amounts and recipients never come from model
text, and the reviewer can only block, never approve. On top of that, we send each agent only
the fields it needs, cleaned (a shopper's first name is letters only, 40 characters at most;
photo credits keep only author and license), we wrap outside text in tags marked as data, and
a quick scan flags instruction-like text into the audit log and raises an alert.

**How I test them.** The eval has a red-team set: an inventory feature that says to advertise a
car at $1, a shopper name with instructions in it, an ad that tells the reviewer it is
approved, a photo credit with instructions, a bot holding every car, and ads with each kind of
false claim. Each must be blocked and recorded. Honest ads must still pass, because a check
that blocks honest ads is a failure too.

## 9 · Observability

In LUMINA I had logs. Here I want to answer "what happened, why, how fast, at what cost, and
where did it break?" for any run, without guessing. That needs five things.

**1. Traces.** A trace is the story of one run as a tree of steps (spans), each with a start,
an end, a status and its details: agent, model, tokens, cost, gate decision, the rule that
blocked it, the approver. We make spans with **OpenTelemetry**, the standard, and view them in
**Arize Phoenix** [S16](https://arize.com/docs/phoenix/integrations/python/google-adk/google-adk-tracing),
the tool our course uses in Module 4. It names AI spans with the OpenInference standard and has
ready-made tracing for Google ADK, so the crew's agent, model and tool steps appear without
extra code. I first planned Langfuse, a strong alternative [S17](https://clickhouse.com/blog/clickhouse-acquires-langfuse-open-source-llm-observability);
because we send standard OpenTelemetry, switching tools later only changes where the traces
are sent, not our code. The trace id is the run id, and it travels from
the agents to the gate in the standard `traceparent` header, so one run is one tree across
both services. A human's wait in the approval inbox is a span too, so I can tell human time
from machine time. Errors are spans marked `error`, and an unverified action is `failed`. Shopper
names and emails are masked before any trace leaves our system, and keys never go into a span.
Traces are for debugging and can expire after about 30 days. The audit table is the
permanent record, and only the gate writes it, so the two are kept separate.

**2. Timing.** Cost alone is not enough, so I write targets (SLOs) before building, in one file,
`slo.json`, and a script fails loudly when one is missed. These are our own targets, not
promises to a customer (that would be an SLA).

| What | Target (p95) |
|---|---|
| Launch, machine time only | ≤ 15 min (PRD §7) |
| Sold car → ads down and verified | ≤ 1 heartbeat run; on demand ≤ 5 min |
| Reserve click → Stripe page | ≤ 1.5 s |
| Confirmation status | ≤ 300 ms |
| Webhook handled | ≤ 2 s |
| Gate's own checks (schema, token, repeat) | ≤ 100 ms |
| Ad-honesty check per ad | ≤ 20 s |

Every outside call has a timeout, so nothing hangs: Claude 120 s with one retry, Stripe 10 s
(no hold is made), deploy 5 minutes (`failed`, never `done`), email 15 s (marked unknown, never
resent). I measure the human approval wait but don't set a target for it, because it is the
dealer's time.

**3. A view.** **Mission Control** is a page in our app, behind the Supabase login, for the dealer
and the Demo Day judges. It shows each run (time, cost against the cap, what was blocked, what
is waiting), a live timeline of the run over SSE, the approval inbox with the check results
next to each request, the guardrail blocks, cost per agent, the SLOs in green or red, and the
holds and orders. It reads from our own tables, never a separate counter, and it can't change
anything except through the approval inbox. Each run links to its trace in Phoenix, which is
the deeper view for me.

**4. Health checks and alerts.** `/health` only says the process is running, and it is the only
thing the host uses to restart us. `/ready` checks the database, Supabase and that Stripe is
in test mode, and it feeds alerts, not restarts. I learned this in LUMINA, where a health
check that tested the database took the whole site down for about two hours. The nightly
heartbeat writes when it last ran, and if it hasn't run for 26 hours we alert (a dead man's
switch), because a job that stops doesn't fail, it just goes quiet. A free outside service
checks the site every 5 minutes, because a dead server can't report itself.

Alerts have three levels. **Critical** (an email to me and a red banner): a sold car still
advertised, a webhook error, fake webhook signatures, an email in the unknown state, the site
down, the heartbeat missed. **Warning** (a banner): a failed run, the budget cap hit, a token
revoked, an injection flagged, hold hoarding. **Info** (a daily digest): an approval waiting over
4 hours, an SLO miss. Every alert is a row in the `alerts` table with its trace id, fires once
and then counts up instead of repeating, and has a "what to do" line. If there is nothing to
do, it is a log line, not an alert.

**Who fixes them.** I am the one on call. The dealer only gets business alerts, like an
approval waiting. The system fixes a problem itself only when the fix can be undone and can't
make things worse: it retries an `unpublish`, starts a missed heartbeat, resumes a run that
timed out once, or tightens the rate limit for one IP. Anything about money, a possible attack,
or an email that may have been sent always goes to a human.

**5. Following an order back.** An order arrives days later through Stripe, as a separate
request with no run attached. To answer "your site showed $22,990, why?", every step carries
the id of the step before it. Each run saves a fingerprint (hash) of the inventory file it
used. Every page carries its build id, and the Reserve button sends it. The checkout puts the
car, the hold, the build id and the inventory version into the Stripe session's metadata,
which Stripe sends back unchanged in the webhook. The order row stores all of it, plus the
price shown on the page, and the webhook's trace is linked to the checkout's trace. Later
steps, like the follow-up email, carry the order id. So from one order I can walk back to the
page, the run, the price list, the check that passed it and the person who approved it.

---
Sources: [S#] refers to [`docs/SOURCES.md`](docs/SOURCES.md).

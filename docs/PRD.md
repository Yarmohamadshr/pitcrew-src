# PitCrew — Product Requirements Document (PRD)

> **What this is:** the *what* and *why* of PitCrew, from the customer's point of view.
> No technology choices here; those belong in `DESIGN.md`.
> Every claim about a real company or market cites a row in [`SOURCES.md`](SOURCES.md) as `[S#]`.
> Anything we could not source is marked **[assumption]**.
>
> Status: draft v1 · 2026-10-06 · Demo Day 2026-10-18

---

## 1 · One-line summary

**PitCrew is an AI launch crew for independent used-car dealers.** A dealer hands over a short
brief and their inventory list. PitCrew's agents ship a live, on-brand website, a launch
marketing pack and an online "reserve this car" deposit. Afterwards it keeps the ads honest:
when a car sells, every ad for it comes down. Nothing goes live, charges money or sends a
message until a human approves it.

---

## 2 · The problem

### 2.1 For the dealer
- **Ads that don't match the lot are a legal risk, not just an annoyance.** In March 2026 the
  FTC warned **97 auto dealership groups** about deceptive pricing. Among the practices it
  called illegal: advertising prices that don't include all mandatory fees, discounts not
  available to everyone, and **"advertising unavailable or non-existent vehicles"** [S1](https://www.ftc.gov/news-events/news/press-releases/2026/03/ftc-warns-97-auto-dealership-groups-about-deceptive-pricing).
- **Dealers are squeezed on cost.** In Cox Automotive's Q3 2026 survey of 929 U.S. dealers
  (428 of them independent), the market index sat at **41** (below 50 = weak), and **33%**
  named expenses as a factor holding their business back [S4](https://www.coxautoinc.com/press-releases/q3-2026-cadsi-dealer-sentiment-weakens-as-new-vehicle-sales-outlook-slips/).
- **[assumption]** A small independent dealer has no marketing team. Launching a site,
  writing posts and keeping listings in sync with a lot that changes every week is manual
  work they do late at night, or don't do at all.

### 2.2 For the car shopper (the dealer's customer)
- Shoppers research online but mostly finish in person: **63%** say a mix of online and
  in-person is ideal, while only **7%** actually bought fully online [S3](https://www.coxautoinc.com/wp-content/uploads/2026/03/2025-Cox-Automotive-Car-Buyer-Journey-Study-Summary.pdf).
- Used-car buyers spend about **7 h 45 min** researching and shopping online [S3](https://www.coxautoinc.com/wp-content/uploads/2026/03/2025-Cox-Automotive-Car-Buyer-Journey-Study-Summary.pdf).
- **[assumption]** A shopper who finds the right car online wants to *hold* it before driving
  to the lot, and is frustrated to arrive and find it already sold.

### 2.3 Why now
- The industry is moving to agentic AI: Cox Automotive launched "agentic AI" virtual
  assistants for dealers in January 2026 [S5](https://www.coxautoinc.com/press-releases/cox-automotive-advances-dealer-workflows-with-unified-inventory-sourcing-and-ai-automation/) and bought Fullpath, an AI marketing platform,
  describing a shift "from manual, campaign-based marketing toward always-on, data-driven
  retailing" [S6](https://www.coxautoinc.com/press-releases/cox-automotive-to-acquire-fullpath-bringing-ai-native-data-and-marketing-infrastructure-to-the-industrys-largest-dealer-network/).
- **The hard part is no longer generating text. It's letting an agent *act* (publish, charge,
  send) without doing something a dealer would be fined or embarrassed for.** That is
  PitCrew's focus.

---

## 3 · Who it's for

| User | Who they are | What they need from PitCrew |
|---|---|---|
| **Dealer owner** (PitCrew's customer) | Runs a small independent used-car lot. Not technical. | Get online fast, look like a real brand, never advertise a wrong price or a sold car, stay in control |
| **Car shopper** (the dealer's customer) | Browsing on a phone | See real cars with real prices, reserve one online, get a clear confirmation |
| **Operator / reviewer** (us, Demo Day judges) | Watches the system run | See every action, its approval, its cost, and proof it happened |

**Demo customer:** *Copper Mile Motors*, a **fictional** independent used-car dealer in the
Atlanta area, with ~12 cars. Not a real business; no real dealer's data is used.

---

## 4 · What PitCrew delivers (the outcomes)

For one dealer brief + inventory file, PitCrew produces:

1. **A live website** on a public URL, in the dealer's brand: home page, inventory list, one
   page per car, a reserve button, and a service-booking page (stretch).
2. **A marketing pack** in one brand voice: landing copy, 3–5 social posts, a launch email,
   and a short **launch video** in landscape plus a **vertical (9:16) cut**.
3. **An online "reserve this car" deposit**: a refundable **$250** deposit through Stripe in
   **test mode**. A completed payment creates exactly **one** reservation for that car.
4. **Honest ads over time:** when a car is marked sold, its page, posts and listings are taken
   down **automatically** (no approval click, because waiting would keep a sold car advertised),
   and every take-down is still written to the audit log.
5. **Buyer follow-up:** after a reservation, an AI-drafted, on-brand email to the buyer, sent
   to a **test inbox**, never a real stranger.
6. **(Stretch) Service booking:** a **$25** refundable deposit to book a service slot, same
   checkout path.

---

## 5 · User stories

**Dealer owner**
- D1. I describe my business in a few sentences and upload my inventory, and I get a live
  site without touching code.
- D2. I see **every** action before it goes out (publish site, publish post, send email,
  charge) and approve or reject it.
- D3. I change my brand doc (e.g. tone "friendly, no pressure" → "premium") and re-run, and
  the site and posts visibly change.
- D4. When I mark a car sold, it disappears from my site and my posts on its own, and I can see
  in the audit log when it came down.
- D5. I can see what each launch cost me (AI cost per step) and what each agent did.
- D6. If I press "launch" twice or the system crashes halfway, I still have **one** site and
  no duplicate posts.

**Car shopper**
- S1. I see each car's real price, mileage and photos, the same numbers as on the lot.
- S2. I reserve a car with a test card and get a confirmation with my reservation number.
- S3. If someone else already reserved that car, I'm told it's on hold, not charged.
- S4. (Stretch) I book a service slot with a small deposit.

---

## 6 · Requirements

### 6.1 Must have (the graded core)
| # | Requirement | How we'll prove it |
|---|---|---|
| R1 | Brief + inventory → **live public URL** | URL answers 200; eval checks it |
| R2 | Site reads like a real brand, not an AI template | Side-by-side with a generic template; peer review on Demo Day |
| R3 | **Every price, mileage, year and VIN on the site and in the pack matches the inventory file** | Claim checker: 0 unmatched claims; a planted wrong price is **blocked** |
| R4 | Marketing pack: copy + 3–5 posts + email + video (landscape + vertical) | Files exist; video is real motion, not a still |
| R5 | Stripe test checkout → webhook → **order row in a real database** | Test card 4242… → row exists |
| R6 | **One order per payment and one reservation per car**, even with duplicate webhooks or a re-run | Replay the webhook → still 1 row; re-run launch → still 1 site |
| R7 | **Every publish / charge / send goes through one gate**; nothing irreversible without human approval | Audit log: every irreversible action has an approval, automatic take-downs are marked `auto`; no agent holds keys |
| R8 | One run id ties brief → each agent → each action, with model tier and cost per call | Run report |
| R9 | The agency itself is deployed with login; starts from a clean clone with one command | Live agency URL; `.env.example` |

### 6.2 Should have (our edge)
| # | Requirement | Why |
|---|---|---|
| E1 | **Car sold → its ads come down** (nightly heartbeat + on demand) | Directly answers the FTC's "unavailable or non-existent vehicles" [S1](https://www.ftc.gov/news-events/news/press-releases/2026/03/ftc-warns-97-auto-dealership-groups-about-deceptive-pricing) |
| E2 | AI follow-up email to the buyer after a reservation (test inbox) | Shows a gated "send" action, end to end |

### 6.3 Nice to have (stretch)
| # | Requirement |
|---|---|
| N1 | Service booking with a $25 deposit, same gate and order path |

### 6.4 Out of scope (on purpose)
- Real payments, real refunds (refunds are done by hand in the Stripe test dashboard).
- Financing, monthly-payment estimates, trade-in values. *(Advertising a price conditioned on
  dealer financing is one of the practices the FTC lists [S1](https://www.ftc.gov/news-events/news/press-releases/2026/03/ftc-warns-97-auto-dealership-groups-about-deceptive-pricing); we don't build what we can't
  get right.)*
- Many dealers at once (multi-tenant), live feeds from dealer management systems, SEO
  campaigns, paid ads, a CRM.
- Sending to real inboxes or posting to real social accounts. Posts are produced and
  "published" to the dealer's site / a test feed only.
- Legal compliance review. PitCrew reduces one risk (ads not matching inventory); it is not
  legal advice.

---

## 7 · Success metrics (declared **before** building)

Demo Day asks for budget numbers against what we declared up front. These are those numbers.

| Metric | Target |
|---|---|
| Brief → live site (wall clock, excluding human approval wait) | ≤ 15 min |
| AI cost per full launch run | ≤ $3.00 |
| Ungrounded claims shipped (price / mileage / year / VIN not in inventory) | **0** |
| Duplicate orders under replayed webhooks | **0** |
| Duplicate sites / posts after re-run or crash | **0** |
| Sold car removed from site + posts (automatic, audited) | ≤ 1 heartbeat run; on demand ≤ 5 min |
| Actions without an audit row | **0** |
| Video render cost | $0 (rendered locally from HTML) |

*(Targets are our own estimates [assumption]; we'll report the measured values honestly,
including misses, the way LUMINA's report did.)*

---

## 8 · Risks: how this could hurt the dealer or shopper

Detailed controls go in `DESIGN.md` §6. The PRD names the harms:

1. An ad shows a **wrong price** or a feature the car doesn't have.
2. An ad keeps running for a **car that already sold** [S1](https://www.ftc.gov/news-events/news/press-releases/2026/03/ftc-warns-97-auto-dealership-groups-about-deceptive-pricing).
3. A shopper is **charged twice**, or two shoppers reserve the **same car**.
4. The agent **publishes or emails** something the dealer never approved.
5. The agent says "done" but the site **never actually deployed** (verify the URL, not the
   status field).
6. Costs run away (a loop of AI calls or video renders).

---

## 9 · How we'll talk about it (positioning rules)

- PitCrew is **a prototype**, built on public information only.
- It is **not affiliated** with, or endorsed by, Cox Automotive or any of its brands. No Cox
  names, logos or assets appear in the product or demo.
- We say what PitCrew does and cite why it matters. We **never** claim it's better than, or
  compare features with, any named commercial product.

---

## 10 · Open questions (resolve in DESIGN.md)
- Where the generated dealer site is hosted.
- Which database stores orders and the audit log.
- Car photos: free-license stock (e.g. Unsplash license) vs. generated images, so that no real
  dealer's photos are used.
- Fake VIN format that cannot collide with a real vehicle.
- Which models do which job (top tier for the Strategist, cheaper for drafting).

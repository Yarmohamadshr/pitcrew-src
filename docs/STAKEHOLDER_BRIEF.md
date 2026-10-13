# PitCrew — a one-page brief for the dealership owner

*For: the owner or general manager of an independent used-car lot. No technical background needed.*

## What it does

PitCrew is a small team of AI assistants that does a marketing agency's launch work for a used-car
lot. You give it a one-page description of your business and your inventory list. About two minutes
later it has ready, **for you to approve**: a website with a page for every car, five social posts,
and a launch email. Shoppers can **hold a car online with a $250 refundable deposit**. When you mark
a car sold, its ads come down by themselves, usually within 15 seconds, and the buyer gets a
thank-you email that you approve first.

**It never acts on its own.** Nothing goes public, charges a card or sends an email until you click
Approve. You review each item the way you'd review an agency's draft.

## What it costs

| | |
|---|---|
| One full launch (site + posts + email) | **about $0.57** in AI costs (our limit: $3) |
| One thank-you email to a buyer | about $0.06 |
| Keeping it running | about **$10 a month** |
| An example month (4 launches, 20 cars sold) | **about $14**, plus normal card fees on deposits |
| Your time | reading and approving: about 13 minutes for one launch in our test |

A third of each launch's cost is spent **checking the AI's own work** before you see it. That's on
purpose (see the next section).

## What could go wrong, and what stops it

| Risk | What PitCrew does about it |
|---|---|
| An ad shows a **wrong price**, mileage or feature | Every ad is checked against your inventory list before you see it. Prices are copied from your list by the system, never typed by the AI. Wrong ads are refused and rewritten. |
| An ad stays up for a **car you already sold** (the FTC warned 97 dealer groups about this in March 2026) | Mark it sold → its ads are removed and checked within seconds. A background check every 15 minutes catches anything missed. |
| **Two shoppers** hold the same car, or a card is **charged twice** | The system allows exactly one hold per car and one order per payment, even if a payment message arrives twice. |
| The AI promises something you can't stand behind ("one owner", "no accidents") | Claims about history or condition are refused, because they can't be verified. |
| Costs run away | Each launch has a hard spending cap of $5. |
| The checker is too strict | Sometimes it refuses a true statement. Then the AI rewrites the ad, and you wait a few extra minutes. |

**What it can't promise:** the checker is strong but not perfect, so you're still the final reader.

## The policy we'd run it under

1. **The owner approves** every website change, post and email. Taking down ads for a sold car is
   the only automatic action, because it can only make your ads safer.
2. **Prices come only from the inventory list.** The AI never sets, rounds or discounts a price.
3. **No claims about history or condition** beyond what the dealer states ("sold as-is, free
   inspection report").
4. **Refunds are done by a person.** The system flags when one is due.
5. **Monthly review:** the owner looks at what was refused and why. That shows where the AI and the
   rules disagree.

## The one number to watch

**Online holds per month, and how many turn into sales.** That shows whether PitCrew brings buyers
in. Alongside it we keep one safety count that must always be **zero**: ads still live for a car
that's already sold.

*Measured on 44 live launches in a test setting: [COSTS.md](COSTS.md) · [PRODUCT_EVAL.md](PRODUCT_EVAL.md).*

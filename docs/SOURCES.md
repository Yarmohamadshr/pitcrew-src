# PitCrew · Sources

**Rule:** every claim about a real company or market in the PRD / DESIGN / README / slides /
LinkedIn post must point to a row in this table. If it isn't here, it's labelled
**[our assumption]**. All sources accessed **2026-10-06**. Public sources only; nothing from
the learner's past job.

| # | Source (publisher, date) | URL | What we may cite (exact) |
|---|---|---|---|
| S1 | FTC press release, **2026-03-13**: "FTC Warns 97 Auto Dealership Groups About Deceptive Pricing" | https://www.ftc.gov/news-events/news/press-releases/2026/03/ftc-warns-97-auto-dealership-groups-about-deceptive-pricing | FTC warned **97 auto groups** that advertised prices must be the total price incl. mandatory fees. Illegal practices listed include advertising prices with discounts not available to all, and **"advertising unavailable or non-existent vehicles."** |
| S2 | FTC press release, 2026-09: "FTC Publishes Price Transparency FAQs for Auto Dealers" | https://www.ftc.gov/news-events/news/press-releases/2026/09/ftc-publishes-price-transparency-faqs-auto-dealers | Press release (2026-09-15) announcing the FAQs. Cite **S8** for content. |
| S3 | Cox Automotive, *2025 Car Buyer Journey Study: Report Summary* (released **Jan 2026**) | https://www.coxautoinc.com/wp-content/uploads/2026/03/2025-Cox-Automotive-Car-Buyer-Journey-Study-Summary.pdf | Survey of **2,344** buyers (1,574 new, 770 used), Aug 6–Sep 5 2025. **63%** of shoppers intend an online+offline mix, **7%** actually bought all online, **53%** all in-person (p.18). **19%** used AI tools (used buyers 17%) (p.14). Mostly-digital AI users: **84% vs 71%** satisfied with shopping (p.14). Used buyers spend **7:45** hours researching online (p.15). Buyers visit **4.6** sites on average; **59%** visit dealership sites (p.22). **62%** say owning/leasing is too expensive (p.4, from the 2025 Consumer Market Update). |
| S4 | Cox Automotive press release, **2026-09-08**: Q3 2026 Dealer Sentiment Index | https://www.coxautoinc.com/press-releases/q3-2026-cadsi-dealer-sentiment-weakens-as-new-vehicle-sales-outlook-slips/ | **929** U.S. dealers surveyed (501 franchised, **428 independent**). Market index **41** (below 50 = weak). Top factors holding business back: economy 54%, market conditions 42%, interest rates 34%, **expenses 33%**. |
| S5 | Cox Automotive press release, **2026-01-28**: dealer workflows, unified inventory sourcing and AI automation | https://www.coxautoinc.com/press-releases/cox-automotive-advances-dealer-workflows-with-unified-inventory-sourcing-and-ai-automation/ | Cox Automotive introduced **"agentic AI"** Virtual Assistants (VinSolutions, vAuto) that "autonomously" handle leads via text and email. → Cox is already investing in agentic AI for dealers. |
| S6 | Cox Automotive press release, **2026-04-23** (deal completed **2026-06-01**): acquisition of Fullpath | https://www.coxautoinc.com/press-releases/cox-automotive-to-acquire-fullpath-bringing-ai-native-data-and-marketing-infrastructure-to-the-industrys-largest-dealer-network/ | Fullpath = AI customer-data and marketing-automation platform for dealers. Cox describes a shift "from manual, campaign-based marketing toward always-on, data-driven retailing"; **40,000+** dealer relationships. |


## Legal rule texts (public, primary) — read 2026-10-06

| # | Source (publisher, date) | URL | What we may cite (exact) |
|---|---|---|---|
| S8 | FTC staff, *Automobile Industry Pricing Transparency: FAQs* (press release **2026-09-15**) | https://www.ftc.gov/business-guidance/resources/automobile-industry-pricing-transparency-faqs | Advertised price = "the actual price any consumer can walk in and pay", excluding only government charges (Q2). Applies to websites, **social media**, print, signs, phone (Q3). On a page stating any amount, "the actual price must be listed as the most prominent amount" (Q4). Price "must include any mandatory fee, including the full document fee" (Q6). Sold vehicles can't be advertised to draw people in (Q10). **Representative photos are OK** if "a reasonable consumer would understand that the picture is illustrative rather than the exact car" (Q11). **Status: "views of FTC staff and is not binding"** = guidance, not a rule. |
| S9 | CFPB, Regulation Z, **12 CFR §1026.24** (Truth in Lending: advertising) | https://www.consumerfinance.gov/rules-policy/regulations/1026/24/ | §1026.24(d)(1) **triggering terms**: down payment amount/percent, number of payments or repayment period, payment amount, finance charge amount. If any appears, §1026.24(d)(2) requires down payment, repayment terms and **APR**. §1026.24(a): state only credit terms actually available. |
| S10 | Federal Register, **2026-02-12**, FTC withdraws the CARS Rule (16 CFR part 463) | https://www.govinfo.gov/content/pkg/FR-2026-02-12/html/2026-02866.htm | The CARS Rule was vacated by the 5th Circuit (2025-01-27) and **withdrawn** effective 2026-02-12. → **Never cite the CARS Rule as current law.** The FTC Act (via S1, S8) still applies. |

| S11 | Vercel docs, *Fair Use Guidelines* (read 2026-10-06) | https://vercel.com/docs/limits/fair-use-guidelines | Hobby plan = non-commercial, personal use only; commercial use needs Pro or Enterprise. |
| S12 | Stripe API docs, *Create a Checkout Session* (read 2026-10-06) | https://docs.stripe.com/api/checkout/sessions/create | `expires_at` "can be anywhere from 30 minutes to 24 hours after Checkout Session creation" (default 24 h). |
| S13 | Stripe API docs, *Idempotent requests* (read 2026-10-06) | https://docs.stripe.com/api/idempotent_requests | Stripe saves the first result for an idempotency key and returns it for repeats; keys can be pruned after 24 h; all POST requests accept keys. |
| S14 | Stripe docs, *Receive Stripe events in your webhook endpoint* (read 2026-10-06) | https://docs.stripe.com/webhooks | "Webhook endpoints might occasionally receive the same event more than once"; "In some cases, two separate Event objects are generated" → identify duplicates with the object ID in `data.object` + `event.type`. Order of events is not guaranteed. Verify the `Stripe-Signature` header. Sandbox events are retried 3 times over a few hours. |

S2 is now read: it is the press release for S8.

## Photo sources (S7)

**S7 · Wikimedia Commons**, https://commons.wikimedia.org, found via the public Commons API and checked by eye on **2026-10-06**.
Real photos by volunteer photographers, **not AI-generated**. Each shows the **same make and model, not the
listed car**. CC BY-SA requires crediting the author and linking the license; CC0 requires nothing, but we credit anyway.

| Photo | Used for (fictional listing) | Commons file | Author | License |
|---|---|---|---|---|
| S7.1 | CM-1001 · 2021 Toyota RAV4 XLE | [2021 Toyota RAV4 XLE AWD, front right.jpg](https://commons.wikimedia.org/wiki/File:2021_Toyota_RAV4_XLE_AWD,_front_right.jpg) | MercurySable99 | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0) |
| S7.2 | CM-1002 · 2022 Honda Civic LX | [2022 Honda Civic LX Sedan, front right, 11-02-2022.jpg](https://commons.wikimedia.org/wiki/File:2022_Honda_Civic_LX_Sedan,_front_right,_11-02-2022.jpg) | MercurySable99 | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0) |
| S7.3 | CM-1003 · 2019 Ford F-150 XLT SuperCrew | [2019 Ford F-150 XLT 4X4 Supercrew in Ruby Red Metallic, front left, 2026-06-12.jpg](https://commons.wikimedia.org/wiki/File:2019_Ford_F-150_XLT_4X4_Supercrew_in_Ruby_Red_Metallic,_front_left,_2026-06-12.jpg) | Elise240SX | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0) |
| S7.4 | CM-1004 · 2022 Hyundai Tucson SEL | [2022 Hyundai Tucson SEL with HTRAC All Wheel Drive.jpg](https://commons.wikimedia.org/wiki/File:2022_Hyundai_Tucson_SEL_with_HTRAC_All_Wheel_Drive.jpg) | MercurySable99 | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0) |
| S7.5 | CM-1005 · 2018 Subaru Outback 2.5i Premium | [2018 Subaru Outback SE Premium Symmetrical AWD 2.5 Front.jpg](https://commons.wikimedia.org/wiki/File:2018_Subaru_Outback_SE_Premium_Symmetrical_AWD_2.5_Front.jpg) | Vauxford | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0) |
| S7.6 | CM-1006 · 2019 Tesla Model 3 Long Range | [2019 Tesla Model 3 Long Range Dual Motor in Red Multi-Coat, front left, 2021-05-30.jpg](https://commons.wikimedia.org/wiki/File:2019_Tesla_Model_3_Long_Range_Dual_Motor_in_Red_Multi-Coat,_front_left,_2021-05-30.jpg) | Elise240SX | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0) |
| S7.7 | CM-1007 · 2020 Jeep Wrangler Unlimited Rubicon | [2020 Jeep Wrangler Rubicon Unlimited Automatic.jpg](https://commons.wikimedia.org/wiki/File:2020_Jeep_Wrangler_Rubicon_Unlimited_Automatic.jpg) | Calreyn88 | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0) |
| S7.8 | CM-1008 · 2019 Mazda CX-5 Grand Touring | [2019 Mazda CX-5 Grand Touring.jpg](https://commons.wikimedia.org/wiki/File:2019_Mazda_CX-5_Grand_Touring.jpg) | DestinationFearFan | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0) |
| S7.9 | CM-1009 · 2017 Toyota Camry SE | [2017 Toyota Camry SE, front right.jpg](https://commons.wikimedia.org/wiki/File:2017_Toyota_Camry_SE,_front_right.jpg) | MercurySable99 | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0) |
| S7.10 | CM-1010 · 2022 Kia Telluride EX | [22 Kia Telluride EX.jpg](https://commons.wikimedia.org/wiki/File:22_Kia_Telluride_EX.jpg) | HJUdall | [CC0](http://creativecommons.org/publicdomain/zero/1.0/deed.en) |
| S7.11 | CM-1011 · 2018 Chevrolet Silverado 1500 LT Double Cab | [18 Chevrolet Silverado 1500 LT.jpg](https://commons.wikimedia.org/wiki/File:18_Chevrolet_Silverado_1500_LT.jpg) | HJUdall | [CC0](http://creativecommons.org/publicdomain/zero/1.0/deed.en) |
| S7.12 | CM-1012 · 2016 Honda CR-V EX-L | [Honda CRV 2016 EX-L AWD Front view.jpg](https://commons.wikimedia.org/wiki/File:Honda_CRV_2016_EX-L_AWD_Front_view.jpg) | NavinS | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0) |

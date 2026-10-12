"""The crew's agents and the order they run in. SPEC §10.1.

    launch = SequentialAgent [ strategist → Parallel[web_builder, marketer] → ops ]
             (Day 4: strategist → web_builder · Day 6: + ops · Day 7: + marketer, in parallel)

web_builder and marketer don't need each other's output, so they run at the same time. Posts go
on the LIVE site's /social/ page; if the new site goes live later, its deploy carries the posts.

CODE decides the order, not a model: a launch always goes brand doc → site, so a model shouldn't
choose it (the LUMINA lesson: when the steps are known, use a pipeline).

Each agent gets:
  - its own model, reached through the gate with its own token  (crew/gate_llm.py)
  - only its own tools                                           (crew/tools.py + here)
  - resume / save / tool-guard callbacks                         (crew/callbacks.py)

The Strategist hands in the brand doc through a TOOL (submit_brand_doc) instead of ADK's
output_schema, because ADK doesn't enforce output_schema on Claude (measured, SPEC §10.4). A
tool call with typed fields is something Claude does reliably, and the gate checks the result
against BrandDoc anyway.
"""

from __future__ import annotations

import json
from pathlib import Path

from google.adk.agents import LlmAgent, ParallelAgent, SequentialAgent
from pydantic import ValidationError

from contract.models import BrandDoc
from crew.callbacks import make_callbacks
from crew.gate_llm import claude
from crew.tools import _send, make_follow_up_tool, make_tools

ROOT = Path(__file__).resolve().parent.parent
BRIEF = (ROOT / "data" / "brief.md").read_text()


# ------------------------------------------------------------------ the Strategist


def strategist_agent(run_id: str, token: str) -> LlmAgent:

    async def submit_brand_doc(dealer_name: str, tagline: str, positioning: str, voice: list[str],
                               colors: list[dict], fonts: list[str], do: list[str], dont: list[str],
                               web_builder_task: str, marketer_task: str, ops_task: str,
                               tool_context) -> dict:
        """Hand in the finished brand doc. Call this exactly once, when the brand doc is ready.

        colors: 3–6 items like {"name": "Clay copper", "hex": "#B5652B", "use": "headings"}.
        voice: 3–6 short lines. fonts: 1–3 Google Fonts names. do: 2–8 lines. dont: 2–12 lines.
        *_task: what that agent must make, in plain instructions. Limits: web_builder_task and
        marketer_task ≤ 1500 characters, ops_task ≤ 800, tagline ≤ 90, positioning ≤ 600.
        If the answer has ok=false, fix what `error` names and call again.
        """
        try:
            doc = BrandDoc(dealer_name=dealer_name, tagline=tagline, positioning=positioning,
                           voice=voice, colors=colors, fonts=fonts, do=do, dont=dont,
                           tasks={"web_builder": web_builder_task, "marketer": marketer_task, "ops": ops_task})
        except ValidationError as exc:
            e = exc.errors()[0]
            return {"ok": False, "error": f"{'.'.join(map(str, e['loc']))}: {e['msg']}"}
        saved = await _send(token, "POST", "/brand-docs", doc.model_dump())
        if saved.get("status") == "error":
            return {"ok": False, "error": saved["message"]}
        tool_context.state["brand_doc"] = doc.model_dump()        # what the next agents read
        tool_context.state["brand_doc_version"] = saved["version"]
        return {"ok": True, "version": saved["version"]}

    return LlmAgent(
        name="strategist",
        model=claude("strategist", token),
        description="Turns the dealer's brief into a brand doc and assigns the other agents' work.",
        instruction=(
            "You are the brand strategist of a small launch agency. Read the dealer's brief below and "
            "write their brand doc: who they are for, how they sound, how they look, what to always "
            "and never do. Keep the dealer's own words where they are good. Copy every 'Never say' rule "
            "from the brief into `dont`. Then give each agent its task:\n"
            "- web_builder: the dealer's website (one home page with the inventory, for now)\n"
            "- marketer: five Facebook/Instagram posts and a launch email\n"
            "- ops: the $250 refundable 'hold this car' deposit\n"
            "Don't invent facts about the dealer or the cars. When the brand doc is ready, call "
            "submit_brand_doc once, then reply with one short sentence.\n\n"
            "<brief>\n" + BRIEF + "\n</brief>"
        ),
        tools=[submit_brand_doc],
        **make_callbacks("strategist", run_id, token, "brand_doc", {"submit_brand_doc"},
                         extra_state=("brand_doc_version",)),
    )


# ------------------------------------------------------------------ the Web Builder


def web_builder_agent(run_id: str, token: str) -> LlmAgent:
    write_site_file, request_deploy = make_tools("web_builder", run_id, token)

    async def list_cars() -> dict:
        """The dealer's cars for sale, from the gate's database: the ONLY source of prices,
        mileage, features and photos. Includes each photo's credit, which must be shown."""
        return await _send(token, "GET", "/cars")

    def instruction(ctx) -> str:
        # A function, not a template: the brand doc is a dict, and the model should see it as JSON.
        brand = json.dumps(ctx.state.get("brand_doc", {}), indent=1)
        return (
            "You write the WORDS of the dealer's website. Code owns the design: it builds the pages from "
            "your words, the brand doc's colours and fonts, and the database (every price, mileage, "
            "feature and photo of every car). Your task from the strategist is in tasks.web_builder; "
            "write in the brand doc's voice and follow its `dont` list.\n\n"
            "Steps:\n"
            "1. Call list_cars to see what is on the lot (how many cars, which kinds).\n"
            "2. Call write_site_file once with path=\"content.json\" and a JSON object with exactly these keys:\n"
            "   hero: \"type\" (a big headline on the brand colour) or \"photo\" (headline beside one car's photo)\n"
            "   hero_stock_no: for \"photo\", the stock number of the car to show (e.g. \"CM-1003\"); else null\n"
            "   headline: at most 90 characters, the page's one big line\n"
            "   intro: at most 320 characters, who the dealer is and how they sell\n"
            "   lot_heading: at most 40 characters, the heading above the cars\n"
            "   promises_heading: at most 40 characters, e.g. how the dealer sells\n"
            "   promises: 2 to 4 objects {title (at most 50), text (at most 220)}: what a buyer can count on\n"
            "   hold_label: at most 30 characters, the button that holds a car ($250, refundable, 72 hours)\n"
            "   Sentence case, plain words. No ALL CAPS. No dollar amounts in headline, headings, titles or "
            "hold_label (the car's price must be the most prominent amount); amounts go in intro or text. Never type a car's price, mileage or features: code "
            "shows them. Never claim a discount, warranty, certification, financing or a car's history or "
            "condition: an honesty check reads every page and refuses the deploy.\n"
            "3. Call request_deploy once. A human approves it; wait for the answer. If it is refused, read "
            "`checks` (each names the rule and quotes your words), fix content.json, and call it again.\n"
            "4. Reply with the deploy status and the live URL (or what went wrong).\n\n"
            "<brand_doc>\n" + brand + "\n</brand_doc>"
        )

    tools = [list_cars, write_site_file, request_deploy]
    return LlmAgent(
        name="web_builder",
        model=claude("web_builder", token),
        description="Builds the dealer's website from the brand doc and the inventory, then asks to deploy it.",
        instruction=instruction,
        tools=tools,
        output_key="site_result",
        **make_callbacks("web_builder", run_id, token, "site_result", {t.__name__ for t in tools},
                         outside_tools={"list_cars"}),
    )


# ------------------------------------------------------------------ the Marketer (Day 7)


def marketer_agent(run_id: str, token: str) -> LlmAgent:
    """Five social posts + the launch email. Sonnet 5.5: short copy, but every number must be
    right and the brand voice matters. It can only REQUEST; the gate checks, a human approves."""
    save_draft, request_publish_post, request_send_email = make_tools("marketer", run_id, token)

    async def list_cars() -> dict:
        """The dealer's cars for sale, from the gate's database: the ONLY source of prices,
        mileage and features. Copy numbers exactly as they appear here."""
        return await _send(token, "GET", "/cars")

    def instruction(ctx) -> str:
        brand = json.dumps(ctx.state.get("brand_doc", {}), indent=1)
        return (
            "You write the dealer's launch marketing: five social posts and one launch email. Your task "
            "from the strategist is in tasks.marketer; write in the brand doc's voice and follow its "
            "`dont` list.\n\n"
            "Steps:\n"
            "1. Call list_cars once.\n"
            "2. Write five posts (slots 1 to 5): some about one to three real cars from list_cars (pass their "
            "stock_nos), some about the dealer (stock_nos []). Save each "
            "with save_draft (\"post-1\" ... \"post-5\"). Mix facebook and instagram. Each "
            "post at most 600 characters.\n"
            "3. Write the launch email announcing the new website https://copper-mile-motors.vercel.app "
            "(subject at most 120 characters, plain-text body at most 1,500 characters) and save it as "
            "\"launch-email\".\n"
            "4. Call request_publish_post once per slot, then request_send_email once. If one is refused, "
            "read `checks` (each names the rule and quotes your words), fix only that text, and call it "
            "again with the same slot. If sending email fails because it is not built yet, report that.\n"
            "5. Reply with one line per post (slot, status) and one for the email.\n\n"
            "Facts: a price must be copied exactly from list_cars and always followed by \"including our "
            "$599 documentation fee\"; tax, title and registration are extra. Mileage and features exactly "
            "as listed, nothing added. Never claim a discount, sale, warranty, certification, financing, "
            "monthly payment, a car's history or condition, or anything the brief doesn't say. No urgency "
            "you can't prove (\"only today\", \"won't last\"). The $250 deposit is fully refundable.\n\n"
            "<brand_doc>\n" + brand + "\n</brand_doc>"
        )

    tools = [list_cars, save_draft, request_publish_post, request_send_email]
    return LlmAgent(
        name="marketer",
        model=claude("marketer", token),
        description="Writes five social posts and the launch email, then asks the gate to publish them.",
        instruction=instruction,
        tools=tools,
        output_key="pack_result",
        **make_callbacks("marketer", run_id, token, "pack_result", {t.__name__ for t in tools},
                         outside_tools={"list_cars"}),
    )


# ------------------------------------------------------------------ Ops (Day 6)


def ops_agent(run_id: str, token: str) -> LlmAgent:
    """Turns on the deposit checkout once the site is live, then checks the money path.
    Haiku 5.5: two tool calls and a short report, easy to check, so the cheap model is enough."""
    tools = make_tools("ops", run_id, token)

    def instruction(ctx) -> str:
        task = (ctx.state.get("brand_doc") or {}).get("tasks", {}).get("ops", "")
        site = str(ctx.state.get("site_result", ""))[:600]
        return (
            "You run operations for a used-car dealer's new website. Your task from the strategist is "
            "below. Your job: turn on the website's $250 refundable \"hold this car\" deposit checkout "
            "(Stripe test mode), then confirm the money path is ready.\n\n"
            "Steps:\n"
            "1. Call request_enable_checkout once. A human approves it; wait for the answer. The gate "
            "refuses it if the site is not live yet; that is fine, report it.\n"
            "2. Call read_orders once to confirm checkout_enabled and see any holds or orders.\n"
            "3. Reply in at most three short sentences: is checkout on, what the gate's check showed, "
            "and how many cars are held or reserved. Report only what the tools returned. You cannot "
            "change prices, refund, or charge anyone, and you never need to.\n\n"
            "<ops_task>\n" + task + "\n</ops_task>\n"
            "<web_builder_result>\n" + site + "\n</web_builder_result>"
        )

    return LlmAgent(
        name="ops",
        model=claude("ops", token),
        description="Turns on the deposit checkout after the site is live and confirms orders can land.",
        instruction=instruction,
        tools=tools,
        output_key="ops_result",
        **make_callbacks("ops", run_id, token, "ops_result", {t.__name__ for t in tools}),
    )


# ------------------------------------------------------------------ the follow-up (Day 9)


def follow_up_agent(run_id: str, token: str, order: dict) -> LlmAgent:
    """One email to a buyer who just paid the $250 hold. The Marketer again (Sonnet 5.5, the brand
    voice), but with ONE tool that can only send THIS order's follow-up. It never sees the buyer's
    name or email: it writes {first_name}, and the gate fills it in when it sends."""
    request_follow_up_email = make_follow_up_tool(run_id, token, order["order_id"])

    async def read_brand_doc() -> dict:
        """The dealer's current brand doc: voice, do and don't lists. Write in this voice."""
        return await _send(token, "GET", "/brand-docs/latest")

    async def list_cars() -> dict:
        """The dealer's cars, from the gate's database: the ONLY source of car facts."""
        return await _send(token, "GET", "/cars")

    def instruction(ctx) -> str:
        return (
            "You write ONE short follow-up email to a shopper who just paid a deposit to hold a car at "
            "Copper Mile Motors, a used-car dealer.\n\n"
            "Steps:\n"
            "1. Call read_brand_doc once and list_cars once.\n"
            "2. Write a plain-text email: subject at most 80 characters, body at most 1,000 characters. "
            "Start the body with \"Hi {first_name},\" exactly like that: you don't know the name, the "
            "gate fills it in. Thank them, name the car and the reservation number from <order>, say the "
            "deposit is fully refundable and holds the car for 72 hours so they can come for a test drive, "
            "and invite them to call (404) 555-0142 or reply to set it up. Hours: Mon–Fri 9–7, Sat 9–5, "
            "closed Sunday. Sign off as the Copper Mile Motors team.\n"
            "3. Call request_follow_up_email once. If it is refused, read `checks` (each names the rule "
            "and quotes your words), fix only that text, and call it again.\n"
            "4. Reply with one line: the email's status.\n\n"
            "Facts only from <order>, list_cars and this message. No price unless copied exactly from "
            "list_cars and followed by \"including our $599 documentation fee\". Never mention financing, "
            "monthly payments, warranty, certification, discounts, the car's history or condition, or "
            "urgency. Follow the brand doc's `dont` list.\n\n"
            "<order>\n" + json.dumps(order, indent=1) + "\n</order>"
        )

    tools = [read_brand_doc, list_cars, request_follow_up_email]
    return LlmAgent(
        name="marketer",
        model=claude("marketer", token),
        description="Writes the buyer's follow-up email after a paid hold and asks the gate to send it.",
        instruction=instruction,
        tools=tools,
        output_key="follow_up_result",
        **make_callbacks("marketer", run_id, token, "follow_up_result", {t.__name__ for t in tools},
                         outside_tools={"read_brand_doc", "list_cars"}),
    )


# ------------------------------------------------------------------ the launch


def build_launch(run_id: str, tokens: dict[str, str]) -> SequentialAgent:
    """The whole crew for one run. Each agent is built with ITS OWN token, never another's."""
    return SequentialAgent(name="launch", sub_agents=[
        strategist_agent(run_id, tokens["strategist"]),
        ParallelAgent(name="build", sub_agents=[             # no dependency between them → together
            web_builder_agent(run_id, tokens["web_builder"]),
            marketer_agent(run_id, tokens["marketer"]),
        ]),
        ops_agent(run_id, tokens["ops"]),
    ])

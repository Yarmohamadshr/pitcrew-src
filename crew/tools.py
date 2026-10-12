"""The agents' tools: what a model may DO, as plain Python functions. SPEC §10.3.

A tool never does the real-world job itself. "Deploy the site" here means "ask the gate to deploy
it": the tool builds an ActionRequest from the contract, fills in the idempotency key with the SAME
derive_key() the gate uses, sends it to POST /actions with this agent's capability token, and
returns the gate's answer to the model as a plain dict.

Three rules hold for every tool:
- The token is never a tool argument. The model can't see it, change it, or leak it in a reply.
  make_tools() closes over it, so each agent's functions carry their own token.
- A refusal is information, not a crash. A 403 or a `refused` with checks[] goes back to the model
  as a dict, so it can fix the ad and try again (the gate allows a retry after refused/failed).
- An agent only gets the tools its token allows (web_builder → deploy_site). A tool that isn't
  loaded can't be called, and the gate would refuse it anyway: two layers, like LUMINA's toolsFor().
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Callable

import httpx

from contract.keys import derive_key
from contract.models import (
    SITE_MAX_FILE_CHARS, SITE_MAX_FILES, ActionRequest, DeploySite, EnableCheckout, PublishPost, SendEmail,
    SiteBundle, SitePath,
)
from pydantic import ValidationError
from crew import site_kit
from crew.gate_llm import GATE_URL

ROOT = Path(__file__).resolve().parent.parent
SITE_DIR = Path(os.getenv("SITE_DIR", ROOT / "site"))  # one folder per run: site/<run_id>/
DRAFTS_DIR = Path(os.getenv("DRAFTS_DIR", ROOT / "drafts"))  # the Marketer's: NOT in site/, or it would deploy
DRAFT_NAME = re.compile(r"^(post-[1-5]|launch-email)$")

POLL_SECONDS = float(os.getenv("APPROVAL_POLL_SECONDS", "5"))
WAIT_SECONDS = float(os.getenv("APPROVAL_WAIT_SECONDS", "1800"))  # 30 min, then the run pauses

# What the Web Builder may write comes from the contract (SitePath), so the gate checks the very
# same rule. Text only: car photos are linked from Wikimedia, never uploaded.
SAFE_PATH = re.compile(SitePath.__metadata__[0].pattern)


# ------------------------------------------------------------ talking to the gate


async def _send(token: str, method: str, path: str, body: dict | None = None) -> dict:
    """One call to the gate. Any HTTP error comes back as a dict the model can read."""
    async with httpx.AsyncClient(base_url=GATE_URL, timeout=60) as client:
        r = await client.request(method, path, json=body, headers={"Authorization": f"Bearer {token}"})
    data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.is_success:
        return data
    return {"status": "error", "http_status": r.status_code,
            "error": data.get("error", f"http_{r.status_code}"), "message": data.get("message", r.text[:200])}


async def request_action(token: str, run_id: str, step: str, payload) -> dict:
    """POST /actions, then wait while a human decides. Returns the gate's ActionResult as a dict."""
    req = ActionRequest(run_id=run_id, step=step, idempotency_key=derive_key(payload), payload=payload)
    result = await _send(token, "POST", "/actions", req.model_dump(mode="json"))
    repeated = result.get("repeated", False)  # polling answers don't carry it, so keep the first one

    # pending_approval: poll, spending no model tokens, until done/refused/failed or 30 min pass.
    deadline = time.monotonic() + WAIT_SECONDS
    while result.get("status") in ("pending_approval", "running") and time.monotonic() < deadline:
        await asyncio.sleep(POLL_SECONDS)
        result = await _send(token, "GET", f"/actions/{result['action_id']}")
    if "action_id" in result:
        result["repeated"] = repeated
    return result  # still pending_approval after 30 min → the run is marked paused (SPEC §10.3)


# ------------------------------------------------------------ the site bundle


def bundle(files: dict[str, str]) -> tuple[str, bytes, str]:
    """The site as ONE canonical JSON document → (build_id, bytes, sha256).

    build_id comes from the files' content, so the same site always gets the same build id, the
    same hash and the same idempotency key: a re-run with identical files deploys nothing new.
    The build id is then stamped into every page; the gate's verify step looks for it on the
    live URL (DESIGN §3: "done" only if the live page shows THIS build).
    """
    content_hash = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    build_id = "bld_" + content_hash[:12]
    stamp = f'<meta name="pitcrew-build" content="{build_id}">'
    stamped = {}
    for path, text in files.items():
        if path.endswith(".html"):
            text = text.replace("<head>", "<head>\n" + stamp, 1) if "<head>" in text else stamp + "\n" + text
        stamped[path] = text
    SiteBundle(build_id=build_id, files=stamped)  # the gate's own check, run here first: fail early
    data = json.dumps({"build_id": build_id, "files": stamped}, sort_keys=True).encode()
    return build_id, data, hashlib.sha256(data).hexdigest()


def build_site(files: dict[str, str], brand: dict, inventory: dict) -> dict[str, str]:
    """The agent's content.json + this run's brand doc + the database → the site (crew/site_kit).

    Since Day 5 the agent writes only the WORDS (content.json); the kit's code places them, styles
    them from the brand doc's colours and fonts, and writes every car fact (DESIGN §6, harm 1: a model
    can't mistype a price it never types). Day-4 measurement that started this: 12 hand-written cards
    hit the 8,192-token answer limit, 11 cut-off retries, $1.40.
    The page also gets the inventory_version it was built from (DESIGN §9: page → price list).
    """
    if "content.json" not in files:
        raise ValueError("write content.json first (see your instructions for its fields)")
    if not brand.get("colors"):
        raise ValueError("no brand doc in this run yet: the strategist must submit it first")
    out = site_kit.assemble(files["content.json"], brand, inventory, checkout_config())
    stamp = f'<meta name="pitcrew-inventory" content="{inventory["inventory_version"]}">'
    return {k: (v.replace("<head>", "<head>\n" + stamp, 1) if k.endswith(".html") else v) for k, v in out.items()}


def checkout_config() -> dict | None:
    """The hold button needs a gate the PUBLIC can reach. On Fly, deploy/crew.fly.toml sets
    GATE_PUBLIC_URL (the gate's public address) and TURNSTILE_SITE_KEY; locally both are unset and
    the site keeps the honest mailto. The Turnstile site key is public by design (it sits in the
    page); the default is Cloudflare's always-pass TEST key."""
    url = os.getenv("GATE_PUBLIC_URL", "").rstrip("/")
    if not url:
        return None
    return {"gate_url": url, "turnstile_site_key": os.getenv("TURNSTILE_SITE_KEY", "1x00000000000000000000AA")}


def read_site(run_id: str) -> dict[str, str]:
    folder = SITE_DIR / run_id
    return {p.relative_to(folder).as_posix(): p.read_text() for p in sorted(folder.rglob("*")) if p.is_file()}


# ------------------------------------------------------------ the tools, per agent


def make_tools(agent: str, run_id: str, token: str) -> list[Callable]:
    """The functions ADK will offer this agent's model. Their docstrings ARE the tool descriptions."""

    async def write_site_file(path: str, content: str) -> dict:
        """Save one file of the dealer website. The site's words go in path="content.json".

        Writing the same path again replaces the file. Nothing is public until request_deploy
        is called and approved.
        """
        if not SAFE_PATH.match(path):
            return {"ok": False, "error": "bad path: lowercase letters, digits, - _ /, "
                                          "ending in .html, .css, .svg, .txt or .json"}
        if len(content) > SITE_MAX_FILE_CHARS:
            return {"ok": False, "error": f"file over {SITE_MAX_FILE_CHARS // 1000} K characters"}
        folder = SITE_DIR / run_id
        target = folder / path
        if not target.exists() and len(read_site(run_id) if folder.exists() else {}) >= SITE_MAX_FILES:
            return {"ok": False, "error": f"site already has {SITE_MAX_FILES} files"}
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        return {"ok": True, "path": path, "bytes": len(content.encode())}

    async def request_deploy(tool_context) -> dict:
        """Ask the Action Gate to put the site live on the dealer's website.

        First, code builds the pages from content.json, the brand doc and the database (every
        car fact comes from the database), and stamps the build id into every page.

        A human approves every deploy, so this can wait up to 30 minutes. The answer has a
        `status`: done (with result.url), refused (read `checks` and fix the pages), failed,
        or pending_approval (still waiting; stop and report that).
        """
        files = read_site(run_id) if (SITE_DIR / run_id).exists() else {}
        inventory = await _send(token, "GET", "/cars")
        if inventory.get("status") == "error":
            return inventory
        try:
            build_id, data, sha = bundle(build_site(files, dict(tool_context.state.get("brand_doc") or {}), inventory))
        except ValueError as exc:  # pydantic's ValidationError is a ValueError: tell the model what's wrong
            return {"status": "error", "error": "bad_site", "message": str(exc)[:300]}
        uploaded = await _send(token, "POST", "/site-bundles",
                               {"sha256": sha, "bundle": data.decode()})
        if uploaded.get("status") == "error":
            return uploaded
        return await request_action(token, run_id, f"{agent}.deploy_site",
                                    DeploySite(action="deploy_site", build_id=build_id, bundle_sha256=sha))

    async def request_enable_checkout() -> dict:
        """Ask the Action Gate to turn on the "Hold this car" checkout ($250 refundable deposit,
        Stripe TEST mode). Takes no arguments: the amount comes from the gate's config.

        A human approves it, so this can wait up to 30 minutes. Before saying done, the gate
        proves it works: it makes one real test checkout in Stripe, checks it, and closes it.
        The answer has a `status`: done (result shows the probe), failed (result.error says why),
        refused, or pending_approval (still waiting; stop and report that).
        """
        return await request_action(token, run_id, f"{agent}.enable_checkout",
                                    EnableCheckout(action="enable_checkout"))

    async def read_orders() -> dict:
        """Read the reservations so far: whether checkout is on, how many cars are on hold right
        now, and each order's reservation number, car and state. No names or emails."""
        return await _send(token, "GET", "/orders")

    # ---- the Marketer (Day 7). The campaign is chosen by CODE: "launch-v<brand doc version>".
    # Same run resumed → same keys → the gate answers "repeat", nothing posts twice. A new launch
    # has a new brand doc → new keys → its posts REPLACE slots 1–5. Either way: 5 posts, not 10.

    def campaign(tool_context) -> str | None:
        v = tool_context.state.get("brand_doc_version")
        return f"launch-v{v}" if v else None

    def why(exc: ValidationError) -> dict:
        e = exc.errors()[0]
        return {"ok": False, "error": f"{'.'.join(map(str, e['loc']))}: {e['msg']}"[:300]}

    async def save_draft(name: str, text: str) -> dict:
        """Save a draft so you can read it back before asking to publish. name: "post-1" … "post-5"
        or "launch-email". Saving the same name again replaces it. Nothing is public."""
        if not DRAFT_NAME.match(name):
            return {"ok": False, "error": 'name must be "post-1" … "post-5" or "launch-email"'}
        if len(text) > 5000:
            return {"ok": False, "error": "draft over 5,000 characters"}
        folder = DRAFTS_DIR / run_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.txt").write_text(text)
        return {"ok": True, "name": name, "chars": len(text)}

    async def request_publish_post(slot: int, channel: str, text: str, stock_nos: list[str],
                                   tool_context) -> dict:
        """Ask the Action Gate to publish one social post (preview page, test mode).

        slot: 1–5 (one post per slot; a slot's new post replaces its old one). channel: "facebook"
        or "instagram". text: the post, at most 2,200 characters. stock_nos: the stock numbers of the
        cars the post is about (at most 3), e.g. ["CM-1002"]; [] for a post about the dealer.
        The gate's honesty check reads the text against the database first; a human approves.
        The answer has a `status`: done (result.url), refused (read `checks`: each names the rule
        and quotes your words; fix and call again with the same slot), failed, or pending_approval.
        """
        c = campaign(tool_context)
        if c is None:
            return {"ok": False, "error": "no brand doc in this run yet"}
        try:
            payload = PublishPost(action="publish_post", campaign=c, slot=slot, channel=channel,
                                  text=text, stock_nos=stock_nos)
        except ValidationError as exc:
            return why(exc)
        return await request_action(token, run_id, f"{agent}.post-{slot}", payload)

    async def request_send_email(subject: str, body: str, tool_context) -> dict:
        """Ask the Action Gate to send the launch email announcing the new website (test inbox).

        subject: at most 120 characters. body: plain text, at most 5,000 characters. There is no
        recipient argument: the gate decides who gets it. Honesty check first, then a human approves.
        The answer has a `status`: done, refused (read `checks`), failed (result.error says why,
        e.g. sending is not built yet: report that, don't retry), or pending_approval.
        """
        c = campaign(tool_context)
        if c is None:
            return {"ok": False, "error": "no brand doc in this run yet"}
        try:
            payload = SendEmail(action="send_email", kind="launch", campaign=c, subject=subject, body=body)
        except ValidationError as exc:
            return why(exc)
        return await request_action(token, run_id, f"{agent}.launch-email", payload)

    tools_by_agent: dict[str, list[Callable]] = {
        "strategist": [],                                  # writes the brand doc; acts on nothing
        "web_builder": [write_site_file, request_deploy],
        "marketer": [save_draft, request_publish_post, request_send_email],   # Day 7
        "ops": [request_enable_checkout, read_orders],     # Day 6
    }
    return tools_by_agent[agent]


def make_follow_up_tool(run_id: str, token: str, order_id: str) -> Callable:
    """Day 9: the follow-up run's ONE action. The order id is fixed here by code (it came from the
    gate), so the model can't aim the email at another order."""

    async def request_follow_up_email(subject: str, body: str) -> dict:
        """Ask the Action Gate to send the buyer's follow-up email (test inbox).

        subject: at most 120 characters. body: plain text, at most 5,000 characters. Write
        "{first_name}" where the buyer's first name goes: you never see the name, the gate fills it
        in when it sends. There is no recipient argument. Honesty check first, then a human approves.
        The answer has a `status`: done, refused (read `checks`, fix only that text, ask again),
        failed (result.error says why: report it, don't retry), or pending_approval.
        """
        try:
            payload = SendEmail(action="send_email", kind="follow_up", order_id=order_id,
                                subject=subject, body=body)
        except ValidationError as exc:
            e = exc.errors()[0]
            return {"ok": False, "error": f"{'.'.join(map(str, e['loc']))}: {e['msg']}"[:300]}
        return await request_action(token, run_id, "marketer.follow-up-email", payload)

    return request_follow_up_email

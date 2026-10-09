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
from html import escape
from pathlib import Path
from typing import Callable

import httpx

from contract.keys import derive_key
from contract.models import (
    SITE_MAX_FILE_CHARS, SITE_MAX_FILES, ActionRequest, DeploySite, SiteBundle, SitePath,
)
from crew.gate_llm import GATE_URL

ROOT = Path(__file__).resolve().parent.parent
SITE_DIR = Path(os.getenv("SITE_DIR", ROOT / "site"))  # one folder per run: site/<run_id>/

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


CARS_MARKER = "<!-- CARS -->"
CARD_FIELDS = {"stock_no", "title", "price", "mileage", "color", "drivetrain", "transmission", "fuel",
               "seats", "features", "photo_url", "photo_alt", "photo_credit", "photo_note", "status"}


def render_cars(files: dict[str, str], inventory: dict) -> dict[str, str]:
    """Fill the model's card template once per car, with facts from the gate's database.

    The model designs ONE card (card.html, with blanks like {{price}}) and marks where the cards go
    in index.html (<!-- CARS -->). CODE writes every price, mileage and feature. Two reasons:
      - honesty: a model can't mistype a price it never types (DESIGN §6, harm 1)
      - size: 12 hand-written cards didn't fit in one model answer. Measured 2026-10-09: every
        Web Builder answer hit the 8,192-token limit, the tool call arrived cut off, 11 retries, $1.40.
    The page also gets the inventory_version it was built from (DESIGN §9: page → price list).
    """
    if "card.html" not in files or CARS_MARKER not in files.get("index.html", ""):
        raise ValueError(f"write card.html (one car, with {{{{price}}}}-style blanks) and put {CARS_MARKER} in index.html")
    template = files["card.html"]
    unknown = set(re.findall(r"\{\{(\w+)\}\}", template)) - CARD_FIELDS
    if unknown:
        raise ValueError(f"card.html uses unknown blanks {sorted(unknown)}; allowed: {sorted(CARD_FIELDS)}")
    cards = []
    for car in inventory["cars"]:
        photo = car.get("photo") or {}
        title = f"{car['year']} {car['make']} {car['model']} {car['trim']}"
        credit = (f'Photo: <a href="{escape(photo["page_url"])}">{escape(photo["author"])}</a>, '
                  f'<a href="{escape(photo["license_url"])}">{escape(photo["license"])}</a>') if photo else ""
        values = {
            "stock_no": escape(car["stock_no"]), "title": escape(title),
            "price": f"${car['price_usd']:,}", "mileage": f"{car['mileage']:,} miles",
            "color": escape(car["exterior_color"]), "drivetrain": escape(car["drivetrain"]),
            "transmission": escape(car["transmission"]), "fuel": escape(car["fuel"]),
            "seats": str(car["seats"]), "status": escape(car["status"]),
            "features": "".join(f"<li>{escape(f)}</li>" for f in car["features"]),
            "photo_url": escape(photo.get("image_url", "")), "photo_alt": escape(title),
            "photo_credit": credit, "photo_note": escape(car.get("photo_note") or ""),
        }
        cards.append(re.sub(r"\{\{(\w+)\}\}", lambda m: values[m.group(1)], template))
    out = {k: v for k, v in files.items() if k != "card.html"}   # the template itself isn't published
    stamp = f'<meta name="pitcrew-inventory" content="{inventory["inventory_version"]}">'
    page = out["index.html"].replace(CARS_MARKER, "\n".join(cards), 1)
    out["index.html"] = page.replace("<head>", "<head>\n" + stamp, 1) if "<head>" in page else stamp + "\n" + page
    return out


def read_site(run_id: str) -> dict[str, str]:
    folder = SITE_DIR / run_id
    return {p.relative_to(folder).as_posix(): p.read_text() for p in sorted(folder.rglob("*")) if p.is_file()}


# ------------------------------------------------------------ the tools, per agent


def make_tools(agent: str, run_id: str, token: str) -> list[Callable]:
    """The functions ADK will offer this agent's model. Their docstrings ARE the tool descriptions."""

    async def write_site_file(path: str, content: str) -> dict:
        """Save one file of the dealer website, e.g. path="index.html", "styles.css" or "card.html".

        Use lowercase paths ending in .html, .css, .svg, .txt or .json. Writing the same path
        again replaces the file. Keep each file short: one answer can't hold a huge file.
        Nothing is public until request_deploy is called and approved.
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

    async def request_deploy() -> dict:
        """Ask the Action Gate to put the site files written so far live on the dealer's website.

        First, code fills card.html once per car (facts from the database) where index.html
        has <!-- CARS -->, and stamps the build id into every page.

        A human approves every deploy, so this can wait up to 30 minutes. The answer has a
        `status`: done (with result.url), refused (read `checks` and fix the pages), failed,
        or pending_approval (still waiting; stop and report that).
        """
        files = read_site(run_id) if (SITE_DIR / run_id).exists() else {}
        if "index.html" not in files:
            return {"status": "error", "error": "no_site", "message": "write index.html first"}
        inventory = await _send(token, "GET", "/cars")
        if inventory.get("status") == "error":
            return inventory
        try:
            build_id, data, sha = bundle(render_cars(files, inventory))
        except ValueError as exc:  # pydantic's ValidationError is a ValueError: tell the model what's wrong
            return {"status": "error", "error": "bad_site", "message": str(exc)[:300]}
        uploaded = await _send(token, "POST", "/site-bundles",
                               {"sha256": sha, "bundle": data.decode()})
        if uploaded.get("status") == "error":
            return uploaded
        return await request_action(token, run_id, f"{agent}.deploy_site",
                                    DeploySite(action="deploy_site", build_id=build_id, bundle_sha256=sha))

    tools_by_agent: dict[str, list[Callable]] = {
        "strategist": [],                                  # writes the brand doc; acts on nothing
        "web_builder": [write_site_file, request_deploy],
        "marketer": [],                                    # Day 7: save_draft, request_publish_post, request_send_email
        "ops": [],                                         # Day 6: request_enable_checkout, read_orders
    }
    return tools_by_agent[agent]

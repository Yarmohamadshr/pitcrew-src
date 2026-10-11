"""The crew's other doors into the gate (besides /actions and /llm). SPEC §4.

The crew has no database credentials, so whatever it needs to READ or remember comes through
here, always with a capability token:

    POST /brand-docs          the Strategist saves its brand doc → a new version (v1, v2, ...)
    GET  /brand-docs/{v}      any agent of a run reads a version ("latest" = newest)
    GET  /cars                any agent reads the inventory: the gate's copy, with photo credits
    GET  /orders              Ops only: reservations so far, WITHOUT names or emails (Day 6)

Facts come from the gate, never from a model's memory: prices, mileage and features in
GET /cars are the database's (imported from data/inventory.csv), and the response says which
inventory_version they came from, so a page can be traced back to its price list (DESIGN §9).

Prompt injection, part 1: clean at the door (DESIGN §8). Feature lists and photo credits are text
written by people we don't control (a dealer's spreadsheet, strangers on Wikimedia), and every agent
that reads GET /cars puts them in its prompt. So each field must look like what it is:
    a feature        letters, digits, spaces and - / . , ' & +, at most 40 characters
    a photo credit   only author + licence (+ the image, page and licence URLs the site needs);
                     author = a plain user name, licence = one we know, URLs = Wikimedia / CC only
Anything else is DROPPED, never repaired: "$1 down payment" with the $ cut out would be a new, false
claim. A dropped credit drops the photo (no photo beats an uncredited one: CC requires the credit).
The response lists WHERE something was dropped, never the dropped text itself, so the text can't
reach a model this way. (A shopper's first name is cleaned where it enters: the Stripe webhook.)
The RAW values are also scanned for instruction-like text (gate/honesty/injection.py): cleaning
protects the agents, the flag tells a human someone tried.
"""

from __future__ import annotations

import csv
import logging
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from contract.models import BrandDoc
from gate.auth import bearer
from gate.errors import GateError
from gate.honesty.injection import Hit, flag, scan
from gate.pipeline import many, one
from gate.tokens import verify_token

router = APIRouter()
log = logging.getLogger("pitcrew.gate")

MAX_BODY = 64 * 1024
PHOTOS_CSV = Path(__file__).resolve().parent.parent / "data" / "photos.csv"


def photo_credits() -> dict[str, dict]:
    """photo_id → where the picture lives and whom to credit (CC licences require the credit).
    Re-read when the file changes (its mtime is the cache key): a fixed credit applies at once."""
    return _read_credits(PHOTOS_CSV.stat().st_mtime_ns)


@lru_cache(maxsize=1)
def _read_credits(mtime_ns: int) -> dict[str, dict]:
    with PHOTOS_CSV.open() as f:
        return {r["photo_id"]: {"image_url": r["image_url"], "page_url": r["page_url"],
                                "author": r["author"], "license": r["license"],
                                "license_url": r["license_url"]} for r in csv.DictReader(f)}


FEATURE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 \-/.,'&+]{0,39}")
AUTHOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._\-']{0,59}")
LICENSES = {"CC0", "CC BY 4.0", "CC BY-SA 4.0", "CC BY-SA 3.0", "CC BY 3.0", "CC BY-SA 2.0", "CC BY 2.0"}
URL_HOSTS = {"image_url": {"upload.wikimedia.org", "thumb.wikimedia.org"},
             "page_url": {"commons.wikimedia.org"},
             "license_url": {"creativecommons.org"}}
MAX_FEATURES = 12


def clean_features(raw: str) -> tuple[list[str], int]:
    """'AWD; backup camera; ...' → the features that look like features, and how many were dropped."""
    parts = [f.strip() for f in (raw or "").split(";") if f.strip()]
    kept = [f for f in parts if FEATURE.fullmatch(f)][:MAX_FEATURES]
    return kept, len(parts) - len(kept)


def clean_credit(credit: dict | None) -> dict | None:
    """Only the five fields the site prints, each checked; None if any of them doesn't pass."""
    if not credit:
        return None
    author, lic = (credit.get("author") or "").strip(), (credit.get("license") or "").strip()
    if not AUTHOR.fullmatch(author) or lic not in LICENSES:
        return None
    urls = {}
    for field, hosts in URL_HOSTS.items():
        u = urlsplit(credit.get(field) or "")
        if u.scheme != "https" or u.hostname not in hosts or any(c in credit[field] for c in "\"<> \n"):
            return None
        urls[field] = credit[field]
    return {**urls, "author": author, "license": lic}


@router.post("/brand-docs", status_code=201)
async def save_brand_doc(request: Request, token: str | None = Depends(bearer)) -> dict:
    """One brand doc per run: a re-run gets its run's existing version back, not a new one."""
    body = await request.body()
    async with request.app.state.pool.connection() as conn:
        info = await verify_token(conn, request.app.state.settings.token_secret, token)
        if info.agent != "strategist":
            raise GateError(403, "forbidden", "only the strategist writes brand docs")
        if len(body) > MAX_BODY:
            raise GateError(413, "schema_invalid", "brand doc over 64 KB")
        try:
            doc = BrandDoc.model_validate_json(body)
        except ValidationError as exc:
            e = exc.errors()[0]
            raise GateError(400, "schema_invalid", f"{'.'.join(map(str, e['loc']))}: {e['msg']}"[:200])
        async with conn.transaction():
            run = await one(conn, "select brand_doc_version from pitcrew.runs where run_id = %s for update",
                            (info.run_id,))
            if run["brand_doc_version"] is not None:
                return {"version": run["brand_doc_version"], "saved": False}
            row = await one(conn, "insert into pitcrew.brand_docs (body, created_by_run) values (%s,%s) "
                                  "returning version", (Jsonb(doc.model_dump()), info.run_id))
            await conn.execute("update pitcrew.runs set brand_doc_version = %s where run_id = %s",
                               (row["version"], info.run_id))
    return {"version": row["version"], "saved": True}


@router.get("/brand-docs/{version}")
async def get_brand_doc(version: str, request: Request, token: str | None = Depends(bearer)) -> dict:
    async with request.app.state.pool.connection() as conn:
        await verify_token(conn, request.app.state.settings.token_secret, token)
        if version == "latest":
            row = await one(conn, "select version, body from pitcrew.brand_docs order by version desc limit 1")
        elif version.isdigit():
            row = await one(conn, "select version, body from pitcrew.brand_docs where version = %s", (int(version),))
        else:
            raise GateError(400, "schema_invalid", "version must be a number or 'latest'")
    if row is None:
        raise GateError(404, "not_found", "no such brand doc")
    return row


@router.get("/cars")
async def list_cars(request: Request, token: str | None = Depends(bearer)) -> dict:
    """Every car that isn't sold, with its photo credit. Sold cars are never offered to an agent."""
    async with request.app.state.pool.connection() as conn:
        info = await verify_token(conn, request.app.state.settings.token_secret, token)
        rows = await many(conn,
            "select stock_no, year, make, model, trim, body, drivetrain, transmission, fuel, mileage, "
            "price_usd, exterior_color, seats, features, status, photo_id, photo_note, inventory_version "
            "from pitcrew.cars where status <> 'sold' order by stock_no")
        credits = photo_credits()
        hits = [h for r in rows for h in scan(r["features"], f"{r['stock_no']} features")]
        hits += [h for r in rows for h in scan(" | ".join((credits.get(r["photo_id"] or "") or {}).values()),
                                                 f"{r['stock_no']} photo credit")]
        # A field that fails cleaning is suspicious too, even with no instruction in it ("$1 down"):
        # it's dropped below, and flagged here so a human fixes the source.
        hits += [Hit("failed_cleaning", f"{r['stock_no']} features", f)
                 for r in rows for f in r["features"].split(";") if f.strip() and not FEATURE.fullmatch(f.strip())]
        hits += [Hit("failed_cleaning", f"{r['stock_no']} photo credit", " | ".join(credits[r["photo_id"]].values())[:300])
                 for r in rows if r["photo_id"] in credits and clean_credit(credits[r["photo_id"]]) is None]
        await flag(conn, hits, source="GET /cars", trace_id=request.state.trace_id,
                   run_id=info.run_id, agent=info.agent)
    versions = {r.pop("inventory_version") for r in rows}
    cars, dropped = [], []
    for r in rows:
        features, n_bad = clean_features(r.pop("features"))
        photo_id = r.pop("photo_id") or ""
        photo = clean_credit(credits.get(photo_id))
        if n_bad:
            dropped.append({"stock_no": r["stock_no"], "field": "features", "count": n_bad})
        if photo_id in credits and photo is None:
            dropped.append({"stock_no": r["stock_no"], "field": "photo", "count": 1})
        cars.append({**r, "features": features, "photo": photo})
    if dropped:
        log.warning("GET /cars dropped fields that failed cleaning: %s", dropped)
    return {"inventory_version": versions.pop() if len(versions) == 1 else sorted(versions),
            "price_note": "price_usd already includes the $599 documentation fee; tax, title and registration are extra",
            "cars": cars, "dropped": dropped}


@router.get("/orders")
async def list_orders(request: Request, token: str | None = Depends(bearer)) -> dict:
    """Ops checks that the money path works: is checkout on, which cars are held or reserved.
    Never a name or an email: a model that never sees personal data can't leak it (DESIGN §8)."""
    async with request.app.state.pool.connection() as conn:
        info = await verify_token(conn, request.app.state.settings.token_secret, token)
        if info.agent != "ops":
            raise GateError(403, "forbidden", "only ops reads orders")
        orders = await many(conn,
            "select reservation_no, stock_no, state, deposit_usd, created_at::text as created_at "
            "from pitcrew.orders order by created_at desc limit 50")
        holds = await one(conn, "select count(*) as n from pitcrew.holds where state = 'active' and expires_at > now()")
        from gate.public import checkout_enabled  # the same switch POST /checkout reads
        enabled = await checkout_enabled(conn)
    return {"checkout_enabled": enabled, "active_holds": holds["n"], "orders": orders}

"""publish_post: put an approved post live, then PROVE it's live. SPEC §11 Q1 (decided Day 7).

There are no real Facebook or Instagram accounts (test mode), so a post goes to a PREVIEW page of
the dealer site, /social/, one card per slot (1–5):

    step 5 (execute)  the LIVE site's files (the build stamped on the public page) + a freshly
                      rendered social/index.html → one Vercel deploy. A Vercel deploy replaces every
                      file, so the page is rebuilt each time from the newest DONE post per slot plus
                      this one. A new post in a slot REPLACES the old one: re-running a launch leaves
                      5 posts, not 10 (eval I3).
    step 6 (verify)   fetch /social/ until it shows THIS post's stamp
                      <article data-post="act_...-<attempt>">. Only then "done" (the Polsia failure).

Rules code keeps, not a prompt:
    - every word on the page is either the post text (already through the gate's honesty check)
      or this file's fixed wording; all of it is HTML-escaped
    - a post about a car that is now SOLD is left off the page (FTC: don't advertise a car you
      can't sell, DESIGN §2); the next deploy of any kind drops it. "About a car" = in stock_nos OR
      named in the text ("Honda Civic", or its stock number): code reads the text, so an empty stock_nos can't hide one
    - one Vercel deploy at a time (a Postgres advisory lock): five approve clicks in a row must not
      race and drop each other's posts
"""

from __future__ import annotations

import json
import re
from html import escape

import httpx

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from gate.executors.deploy import deploy_files

SOCIAL_PATH = "social/index.html"
DEPLOY_LOCK = 7_001_1001  # any fixed number: pg_advisory_lock(DEPLOY_LOCK) = "a deploy is running"
CHANNEL = {"facebook": "Facebook", "instagram": "Instagram"}


async def many(conn: AsyncConnection, sql: str, params: tuple = ()) -> list[dict]:
    async with conn.cursor(row_factory=dict_row) as cur:   # (gate.pipeline has these too, but it
        await cur.execute(sql, params)                      #  imports this file: no circle)
        return await cur.fetchall()


async def one(conn: AsyncConnection, sql: str, params: tuple = ()) -> dict | None:
    rows = await many(conn, sql, params)
    return rows[0] if rows else None


async def live_bundle(conn: AsyncConnection, project: str) -> dict | None:
    """The bundle that is ACTUALLY live: read the build stamp off the public page, load that bundle.
    Not "the newest done deploy_site row": a site put back by hand (Day 6) never passes through
    the gate, so the database can be wrong about what's live. The page can't (measured 10/12:
    trusting the rows redeployed an eval build over the copper site)."""
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as web:
            page = await web.get(f"https://{project}.vercel.app/", headers={"Cache-Control": "no-cache"},
                                 params={"pc_live": "1"})
    except httpx.HTTPError:
        return None
    m = re.search(r'<meta name="pitcrew-build" content="(bld_[a-z0-9]{12})"', page.text)
    if page.status_code != 200 or m is None:
        return None
    return await one(conn, "select build_id, bundle from pitcrew.site_bundles where build_id = %s limit 1",
                     (m.group(1),))


async def live_posts(conn: AsyncConnection, extra: dict | None = None) -> list[dict]:
    """Newest done post per slot (+ `extra`, the one being published, which wins its slot),
    minus any post that names a sold car."""
    rows = await many(conn,
        "select distinct on ((payload->>'slot')::int) action_id, attempt, payload, finished_at::text as at "
        "from pitcrew.actions where action = 'publish_post' and status = 'done' and verified "
        "order by (payload->>'slot')::int, finished_at desc")
    by_slot = {r["payload"]["slot"]: r for r in rows}
    if extra:
        by_slot[extra["payload"]["slot"]] = extra
    sold = await many(conn, "select stock_no, year, make, model from pitcrew.cars where status = 'sold'")
    return [p for _, p in sorted(by_slot.items()) if not cars_in(p["payload"], sold)]


def cars_in(payload: dict, cars: list[dict]) -> set[str]:
    """Which of `cars` the post is about: listed in stock_nos, or named in the text."""
    text = " ".join(payload["text"].lower().split())
    named = {c["stock_no"] for c in cars
             if f"{c['make']} {c['model']}".lower() in text or c["stock_no"].lower() in text}
    return named | (set(payload["stock_nos"]) & {c["stock_no"] for c in cars})


def stamp(post: dict) -> str:
    return f'{post["action_id"]}-{post["attempt"]}'


def social_page(posts: list[dict]) -> str:
    cards = "".join(
        f'<article class="post" data-post="{escape(stamp(p))}">'
        f'<p class="where">Slot {p["payload"]["slot"]} · {CHANNEL[p["payload"]["channel"]]} · '
        f'{escape(", ".join(p["payload"]["stock_nos"]) or "about the dealer")}</p>'
        f'<p class="text">{escape(p["payload"]["text"]).replace(chr(10), "<br>")}</p></article>'
        for p in posts) or '<p>No posts yet.</p>'
    return ('<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '<meta name="robots" content="noindex">\n'
            '<title>Social posts preview: Copper Mile Motors</title>\n'
            '<link rel="stylesheet" href="/styles.css">\n'
            '<style>.post{border:1px solid var(--line);border-radius:.5rem;padding:1rem 1.25rem;margin-block:1rem}'
            '.post .where{font-size:.9rem;opacity:.8;margin:0 0 .5rem}.post .text{margin:0}</style>\n'
            '</head>\n<body>\n<main class="wrap">\n'
            '<p><a href="/">Back to the cars</a></p>\n<h1>Social posts preview</h1>\n'
            '<p>These are the posts the dealer approved for Facebook and Instagram. This is a demo: '
            'nothing was posted to a real account. Every price includes our $599 documentation fee; '
            'tax, title and registration are extra.</p>\n'
            f'{cards}\n</main>\n</body>\n</html>\n')


async def social_files(conn: AsyncConnection, extra: dict | None = None) -> dict[str, str]:
    """What every deploy adds to the site's own files (deploy_site uses it too, so posts survive)."""
    return {SOCIAL_PATH: social_page(await live_posts(conn, extra))}


async def publish_post(conn: AsyncConnection, row: dict, settings) -> tuple[str, dict, bool]:
    if not settings.vercel_token:
        return "failed", {"error": "VERCEL_TOKEN is not configured on the gate"}, False
    live = await live_bundle(conn, settings.vercel_project)
    if live is None:
        return "failed", {"error": "can't tell which site build is live (no pitcrew-build stamp on the "
                                   "public page, or an unknown build): deploy the site first"}, False
    sold = cars_in(row["payload"], await many(conn, "select stock_no, year, make, model from pitcrew.cars "
                                                    "where status = 'sold'"))
    if sold:
        return "failed", {"error": f"{', '.join(sorted(sold))} is sold: a post can't advertise it"}, False
    from gate.executors.unpublish import without_sold  # here, not at the top: unpublish imports this file
    files = {**await without_sold(conn, json.loads(live["bundle"])["files"]), **await social_files(conn, extra=row)}
    status, result, verified = await deploy_files(
        files, path="social/", stamp=f'data-post="{stamp(row)}"', label=stamp(row),
        meta={"pitcrew_build_id": live["build_id"], "pitcrew_post": stamp(row)},
        token=settings.vercel_token, project=settings.vercel_project, team_id=settings.vercel_team_id,
        result={"post_id": row["action_id"], "slot": row["payload"]["slot"], "build_id": live["build_id"]})
    return status, result, verified

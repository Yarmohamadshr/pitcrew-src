"""unpublish: a sold car comes OFF the live site and the /social posts, automatically. DESIGN §3–4, §8.

No approval (DESIGN §3 table): taking an ad down only makes the site safer, it can be undone, and
waiting for a click would keep a sold car advertised (FTC S8 Q10). Still audited, still verified.

How: the live site is a bundle of files the CODE built (crew/site_kit), so the gate can edit it
exactly, the same way every time:
  index.html           the car's card <li class="car" id="cm-1001">…</li> is cut out; an emptied
                       "kind" section goes too; "12 cars on the lot" is recounted from the cards left
  cars/cm-1001.html    replaced by a short "this car has been sold" page (no price, no photo, no ad)
  social/index.html    the LIVE /social page, minus every post (<article class="post">) that names a
                       sold car. Read from the public site, not rebuilt from the database: the
                       database's "newest post per slot" can be an eval's, not what is live (lesson 21)
Then a last look (`leftovers`): if ANY page still names the car (stock number, or make + model,
e.g. in text a model wrote), the deploy does not happen and a CRITICAL alert asks a human. Code
never guesses how to rewrite a sentence.

Verify like a shopper: the home page carries the new pitcrew-sold stamp and no card for the car,
and the car's own page says it has been sold.

strip_sold() also runs inside EVERY deploy (pipeline._deploy, publish_post), so an old bundle
redeployed later can never bring a sold car back.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re

import httpx
from psycopg import AsyncConnection
from psycopg.rows import dict_row

from gate.executors.deploy import deploy_files
from gate.executors.publish import live_bundle, social_files

SOLD_COLUMNS = "stock_no, year, make, model"
VERIFY_TRIES, VERIFY_PAUSE_SECONDS = 20, 3   # up to ~1 min for every page to switch


async def sold_cars(conn: AsyncConnection) -> list[dict]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(f"select {SOLD_COLUMNS} from pitcrew.cars where status = 'sold' order by stock_no")
        return await cur.fetchall()


def sold_stamp(sold: list[dict]) -> str:
    """Changes whenever the set of sold cars changes: the verify step looks for it on the live page."""
    return hashlib.sha256(",".join(c["stock_no"] for c in sold).encode()).hexdigest()[:12]


def sold_page() -> str:
    return ('<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '<meta name="robots" content="noindex">\n'
            '<title>This car has been sold: Copper Mile Motors</title>\n'
            '<link rel="stylesheet" href="/styles.css">\n</head>\n<body>\n<main class="wrap">\n'
            '<h1>This car has been sold.</h1>\n'
            '<p><a href="/">See the cars on the lot right now</a></p>\n'
            '</main>\n</body>\n</html>\n')


def strip_sold(files: dict[str, str], sold: list[dict]) -> dict[str, str]:
    """The site's files without the sold cars. Pure: no database, no network (unit-tested)."""
    files = dict(files)
    index = files.get("index.html")
    for car in sold:
        sid = car["stock_no"].lower()
        if f"cars/{sid}.html" in files:
            files[f"cars/{sid}.html"] = sold_page()
        if index is not None:
            index = re.sub(rf'<li class="car" id="{sid}">.*?</li>', "", index, flags=re.S)
    if index is not None:
        # a kind heading whose list is now empty ("Trucks" with no trucks) goes too
        index = re.sub(r'<h3 class="kind">[^<]*</h3><ul class="cars"></ul>', "", index)
        left = index.count('<li class="car" ')
        index = re.sub(r"\b\d+ cars? on the lot", f"{left} car{'' if left == 1 else 's'} on the lot", index)
        stamp = f'<meta name="pitcrew-sold" content="{sold_stamp(sold)}">'
        index = re.sub(r'<meta name="pitcrew-sold" content="[^"]*">\n?', "", index)
        index = index.replace("<head>\n", "<head>\n" + stamp + "\n", 1)
        files["index.html"] = index
    return files


def leftovers(files: dict[str, str], sold: list[dict]) -> list[str]:
    """'path: what' for every page that still names a sold car (its own sold page excepted).
    Two cars of the same make + model would also match: then a human looks. The safe side."""
    found = []
    for car in sold:
        sid = car["stock_no"].lower()
        names = [sid, f'{car["make"]} {car["model"]}'.lower()]
        for path, text in files.items():
            if path == f"cars/{sid}.html" or not path.endswith(".html"):
                continue
            low = " ".join(text.lower().split())
            found += [f"{path}: {n}" for n in names if n in low]
    return found


def cut_posts(social_html: str, sold: list[dict]) -> str:
    """Drop each post that names a sold car (stock number in its header, or make + model in its text)."""
    def names_sold(article: str) -> bool:
        low = " ".join(article.lower().split())
        return any(c["stock_no"].lower() in low or f'{c["make"]} {c["model"]}'.lower() in low for c in sold)
    return re.sub(r'<article class="post".*?</article>', lambda m: "" if names_sold(m.group()) else m.group(),
                  social_html, flags=re.S)


async def live_social(project: str, sold: list[dict]) -> dict[str, str] | None:
    """The /social page as it is live now, cut. None if it can't be read (then the database's posts are used)."""
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as web:
            page = await web.get(f"https://{project}.vercel.app/social/", params={"pc_live": "1"},
                                 headers={"Cache-Control": "no-cache"})
    except httpx.HTTPError:
        return None
    if page.status_code != 200 or '<article class="post"' not in page.text:
        return None
    return {"social/index.html": cut_posts(page.text, sold)}


async def without_sold(conn: AsyncConnection, files: dict[str, str]) -> dict[str, str]:
    """For every deploy: whatever bundle goes live, sold cars are already cut out of it."""
    sold = await sold_cars(conn)
    return strip_sold(files, sold) if sold else files


async def unpublish(conn: AsyncConnection, row: dict, settings) -> tuple[str, dict, bool]:
    stock_no = row["payload"]["stock_no"]
    if not settings.vercel_token:
        return "failed", {"error": "VERCEL_TOKEN is not configured on the gate"}, False
    sold = await sold_cars(conn)
    if stock_no not in {c["stock_no"] for c in sold}:
        return "failed", {"error": f"{stock_no} is not sold: nothing to take down"}, False
    live = await live_bundle(conn, settings.vercel_project)
    if live is None:
        return "failed", {"error": "can't tell which site build is live (no pitcrew-build stamp on the "
                                   "public page, or an unknown build)"}, False

    social = await live_social(settings.vercel_project, sold) or await social_files(conn)
    files = {**strip_sold(json.loads(live["bundle"])["files"], sold), **social}
    still = leftovers(files, sold)
    if still:  # code won't rewrite a model's sentence: a human must
        await conn.execute(
            "insert into pitcrew.alerts (level, kind, todo, trace_id) values ('critical', 'sold_car_still_advertised', %s, %s) "
            "on conflict (kind) where resolved_at is null do update set count = pitcrew.alerts.count + 1, last_at = now()",
            (f"{stock_no} is sold but the site still names it ({'; '.join(still)[:200]}). Nothing was deployed. "
             "Start a new launch (the crew leaves sold cars out) or edit the page.", row.get("run_id")))
        return "failed", {"error": "the site still names a sold car after the cut", "where": still[:10]}, False

    stamp = sold_stamp(sold)
    status, result, verified = await deploy_files(
        files, path="", stamp=f'content="{stamp}"', label=f"sold-{stamp}",
        meta={"pitcrew_build_id": live["build_id"], "pitcrew_unpublish": stock_no},
        token=settings.vercel_token, project=settings.vercel_project, team_id=settings.vercel_team_id,
        result={"stock_no": stock_no, "build_id": live["build_id"], "sold_now": [c["stock_no"] for c in sold]})
    if not verified:
        return status, result, False

    # Look like a shopper: no card on the home page, and the car's page says sold.
    sid = stock_no.lower()
    base = f"https://{settings.vercel_project}.vercel.app"
    # Retried like deploy_files' own check: measured 10/12, one look right after the deploy still got
    # the car page's OLD copy (the home page had already switched).
    async with httpx.AsyncClient(timeout=15, follow_redirects=True) as web:
        for attempt in range(VERIFY_TRIES):
            home = await web.get(f"{base}/", params={"pc_verify": f"{stamp}-{attempt}"}, headers={"Cache-Control": "no-cache"})
            page = await web.get(f"{base}/cars/{sid}.html", params={"pc_verify": f"{stamp}-{attempt}"},
                                 headers={"Cache-Control": "no-cache"})
            ok = f'id="{sid}"' not in home.text and "has been sold" in page.text
            if ok:
                break
            await asyncio.sleep(VERIFY_PAUSE_SECONDS)
    result.update(home_card_gone=f'id="{sid}"' not in home.text, car_page_says_sold="has been sold" in page.text)
    return ("done" if ok else "failed"), result, ok

"""The ~20-second launch video, made from the LIVE site. Local, no model, $0. Day 7.

Why from the live site: a video is an ad too, and every word a shopper sees must have passed the
gate. There is no publish_video action, so the video invents nothing. It takes its words from
the page the owner approved and the gate checked: the dealer's name, the headline, and the car
cards whose facts code wrote from the database. Its colours and fonts come from the same page.
Before rendering, a self-check proves every sentence in the video appears on the live page.

    1  read   https://<project>.vercel.app/ (+ styles.css): headline, colours, fonts, car cards
    2  build  one HTML "stage" with 5 scenes on a CSS timeline (0-20 s): the dealer, 3 cars, the close
    3  shoot  headless Chromium: for each frame, move every animation to t and take a screenshot
           (deterministic: no screen recording, no dropped frames)
    4  join   ffmpeg → H.264 MP4 (plays everywhere, uploads to Facebook and Instagram)

    python -m crew.video.make_video                 # landscape 1920x1080 + vertical 1080x1920
    python -m crew.video.make_video --only landscape

Out: crew/video/out/launch-<format>.mp4 + a poster PNG (git-ignored: rebuild any time).
"""

from __future__ import annotations

import argparse
import html
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

SITE = f"https://{os.getenv('VERCEL_PROJECT', 'copper-mile-motors')}.vercel.app"
OUT = Path(__file__).resolve().parent / "out"
FPS, SECONDS = 24, 20
FORMATS = {"landscape": (1920, 1080), "vertical": (1080, 1920)}
CHROMIUM = Path.home() / "Library/Caches/ms-playwright/chromium_headless_shell-1223/chrome-headless-shell-mac-arm64/chrome-headless-shell"
SCENES = [(0, 4), (4, 8), (8, 12), (12, 16), (16, 20)]   # seconds: dealer · car · car · car · close


# ------------------------------------------------------------------ 1 read the live site


def text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def read_site() -> dict:
    with httpx.Client(timeout=20, follow_redirects=True) as web:
        page = web.get(SITE + "/", params={"video": int(time.time())}).text
        css = web.get(SITE + "/styles.css").text
    build = re.search(r'<meta name="pitcrew-build" content="(bld_[a-z0-9]{12})"', page)
    root = re.search(r":root\s*\{(.*?)\}", css, re.S).group(1)
    cars = []
    for kind, block in re.findall(r'<h3 class="kind">(.*?)</h3><ul class="cars">(.*?)</ul>', page, re.S):
        li = re.search(r'<li class="car" id="[^"]+">(.*?)</li>', block, re.S)   # the first car of each kind
        if li:
            c = li.group(1)
            cars.append({"kind": text(kind),
                         "img": html.unescape(re.search(r'<img src="([^"]+)"', c).group(1)),
                         "title": text(re.search(r"<h3>(.*?)</h3>", c, re.S).group(1)),
                         "price": text(re.search(r'<p class="price">(.*?)</p>', c, re.S).group(1)),
                         "fee": text(re.search(r'<p class="fee">(.*?)</p>', c, re.S).group(1)),
                         "specs": text(re.search(r'<p class="specs">(.*?)</p>', c, re.S).group(1)),
                         "credit": text(re.search(r'<p class="credit">(.*?)</p>', c, re.S).group(1))})
    sign = re.search(r'<header class="sign">(.*?)</header>', page, re.S).group(1)
    return {
        "page": page, "build_id": build.group(1) if build else None,
        "root": root, "fonts": "\n".join(re.findall(r'<link[^>]+fonts\.(?:googleapis|gstatic)[^>]*>', page)),
        "name": text(re.search(r'<a class="name"[^>]*>(.*?)</a>', sign, re.S).group(1)),
        "phone": text(re.search(r'<a href="tel:[^"]*">(.*?)</a>', sign, re.S).group(1)),
        "headline": text(re.search(r"<h1>(.*?)</h1>", page, re.S).group(1)),
        "count": text(re.search(r'<p class="count">(.*?)</p>', page, re.S).group(1)),
        "extras": "Tax, title and registration are extra.",   # the footer's sentence ("below" in the
                                                              # price rule would be wrong in a video)
        "fictional": "This is a demo site: Copper Mile Motors is a fictional dealer.",
        "cars": cars[:3],
    }


def words_on_screen(site: dict) -> list[str]:
    return [site["name"], site["headline"], site["count"], site["extras"], site["phone"], site["fictional"],
            *[c[k] for c in site["cars"] for k in ("kind", "title", "price", "fee", "specs", "credit")]]


def self_check(site: dict) -> None:
    """Every sentence in the video must be on the live page (the site's own address aside)."""
    page = text(site["page"])
    missing = [w for w in words_on_screen(site) if w not in page]
    if missing or len(site["cars"]) < 3 or not site["build_id"]:
        raise SystemExit(f"refusing to render: not on the live page {missing} · cars {len(site['cars'])} · "
                         f"build {site['build_id']}")


# ------------------------------------------------------------------ 2 build the stage


def stage(site: dict, w: int, h: int) -> str:
    tall = h > w
    e = html.escape
    u = min(w, h) / 1080          # 1 unit = 1 px at 1080 on the short side
    cars = "".join(f'''
<section class="scene car" style="--in:{a}s;--out:{b}s">
  <div class="photo"><img src="{e(c["img"])}" alt=""></div>
  <div class="facts">
    <p class="kind">{e(c["kind"])}</p>
    <h2>{e(c["title"])}</h2>
    <p class="price">{e(c["price"])}</p>
    <p class="fee">{e(c["fee"])}</p>
    <p class="specs">{e(c["specs"])}</p>
  </div>
  <p class="credit">{e(c["credit"])}</p>
</section>''' for c, (a, b) in zip(site["cars"], SCENES[1:4]))
    a0, b0 = SCENES[0]
    a4, b4 = SCENES[4]
    return f'''<!doctype html><html><head><meta charset="utf-8">{site["fonts"]}
<style>
:root {{{site["root"]}}}
* {{ box-sizing: border-box; margin: 0; }}
html, body {{ width: {w}px; height: {h}px; overflow: hidden; background: var(--bg); color: var(--ink);
  font-family: var(--body), system-ui, sans-serif; }}
.scene {{ position: absolute; inset: 0; opacity: 0;
  animation: show calc(var(--out) - var(--in)) linear var(--in) both; }}
@keyframes show {{ 0% {{ opacity: 0 }} 8% {{ opacity: 1 }} 92% {{ opacity: 1 }} 100% {{ opacity: 0 }} }}
.rise {{ animation: rise .9s cubic-bezier(.2,.7,.2,1) both; }}
@keyframes rise {{ from {{ transform: translateY({40*u}px); opacity: 0 }} to {{ transform: none; opacity: 1 }} }}
h1, h2, .name {{ font-family: var(--display), Georgia, serif; font-weight: 700; letter-spacing: -.01em; }}

.open {{ display: grid; place-content: center; padding: {120*u}px; text-align: {"left" if not tall else "left"}; }}
.open .name {{ font-size: {64*u}px; color: var(--clay); animation-delay: calc(var(--in) + .2s); }}
.open .rule {{ height: {8*u}px; background: var(--deep); margin: {36*u}px 0; transform-origin: left;
  animation: grow 1.2s cubic-bezier(.2,.7,.2,1) calc(var(--in) + .5s) both; width: {360*u}px; }}
@keyframes grow {{ from {{ transform: scaleX(0) }} to {{ transform: scaleX(1) }} }}
.open h1 {{ font-size: {(96 if not tall else 104)*u}px; line-height: 1.04; max-width: {1500*u}px;
  animation-delay: calc(var(--in) + .8s); }}

.car {{ display: grid; {"grid-template-rows: 58% 1fr" if tall else "grid-template-columns: 56% 1fr"}; }}
.car .photo {{ overflow: hidden; background: var(--line); }}
.car img {{ width: 100%; height: 100%; object-fit: cover;
  animation: drift 4s linear var(--in) both; }}
@keyframes drift {{ from {{ transform: scale(1.04) }} to {{ transform: scale(1.12) }} }}
.car .facts {{ display: flex; flex-direction: column; justify-content: center; padding: {72*u}px {80*u}px; gap: {14*u}px; }}
.car .facts > * {{ animation: rise .8s cubic-bezier(.2,.7,.2,1) both; }}
.car .kind {{ text-transform: uppercase; letter-spacing: .14em; font-size: {26*u}px; font-weight: 700; color: var(--deep);
  animation-delay: calc(var(--in) + .15s) !important; }}
.car h2 {{ font-size: {64*u}px; line-height: 1.08; animation-delay: calc(var(--in) + .3s) !important; }}
.car .price {{ font-family: var(--display), Georgia, serif; font-size: {112*u}px; font-weight: 700; color: var(--price);
  line-height: 1; margin-top: {12*u}px; animation-delay: calc(var(--in) + .5s) !important; }}
.car .fee {{ font-size: {30*u}px; animation-delay: calc(var(--in) + .65s) !important; }}
.car .specs {{ font-size: {32*u}px; color: var(--muted); animation-delay: calc(var(--in) + .8s) !important; }}
.car .credit {{ position: absolute; {"left" if not tall else "left"}: {20*u}px; bottom: {16*u}px;
  {"max-width: 54%;" if not tall else f"right: {20*u}px; top: calc(58% - {56*u}px); bottom: auto;"}
  font-size: {17*u}px; color: #fff; background: rgb(0 0 0 / .55); padding: {6*u}px {12*u}px; border-radius: {6*u}px; }}

.close {{ background: var(--clay); color: var(--on-clay); display: flex; flex-direction: column; justify-content: center;
  padding: {120*u}px; gap: {28*u}px; }}
.close .name {{ font-size: {56*u}px; animation-delay: calc(var(--in) + .2s); }}
.close h2 {{ font-size: {(88 if not tall else 96)*u}px; line-height: 1.05; animation-delay: calc(var(--in) + .4s); }}
.close .url {{ font-size: {48*u}px; font-weight: 700; animation-delay: calc(var(--in) + .6s); }}
.close .url span {{ white-space: nowrap; }}
.close .small {{ font-size: {28*u}px; max-width: {1300*u}px; opacity: .92; animation-delay: calc(var(--in) + .8s); }}
</style></head><body>
<section class="scene open" style="--in:{a0}s;--out:{b0}s">
  <p class="name rise">{e(site["name"])}</p><div class="rule"></div><h1 class="rise">{e(site["headline"])}</h1>
</section>{cars}
<section class="scene close" style="--in:{a4}s;--out:{b4 + 0.4}s">
  <p class="name rise">{e(site["name"])}</p>
  <h2 class="rise">{e(site["count"])}</h2>
  <p class="url rise"><span>{e(SITE.removeprefix("https://"))}</span>{"<br>" if tall else " · "}<span>{e(site["phone"])}</span></p>
  <p class="small rise">{e(site["extras"])}<br>{e(site["fictional"])}</p>
</section>
</body></html>'''


# ------------------------------------------------------------------ 3 shoot + 4 join


def render(site: dict, fmt: str) -> Path:
    w, h = FORMATS[fmt]
    OUT.mkdir(exist_ok=True)
    frames = Path(tempfile.mkdtemp(prefix=f"pitcrew-video-{fmt}-"))
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=str(CHROMIUM) if CHROMIUM.exists() else None)
            page = browser.new_page(viewport={"width": w, "height": h})
            page.set_content(stage(site, w, h), wait_until="networkidle")
            page.wait_for_function("[...document.images].every(i => i.complete && i.naturalWidth > 0)", timeout=30000)
            page.evaluate("document.fonts.ready")
            page.evaluate("document.getAnimations().forEach(a => a.pause())")
            for i in range(FPS * SECONDS):
                page.evaluate("ms => document.getAnimations().forEach(a => a.currentTime = ms)", i * 1000 / FPS)
                page.screenshot(path=frames / f"f{i:04d}.png")
            browser.close()
        mp4 = OUT / f"launch-{fmt}.mp4"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", str(frames / "f%04d.png"),
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-movflags", "+faststart", str(mp4)],
                       check=True)
        shutil.copy(frames / f"f{FPS * 10:04d}.png", OUT / f"launch-{fmt}-poster.png")   # a car scene
        return mp4
    finally:
        shutil.rmtree(frames, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="Make the launch video from the live site.")
    ap.add_argument("--only", choices=sorted(FORMATS))
    args = ap.parse_args()
    site = read_site()
    self_check(site)
    print(f"live build {site['build_id']} · cars {[c['title'] for c in site['cars']]} · every word found on the page")
    for fmt in [args.only] if args.only else FORMATS:
        t = time.monotonic()
        mp4 = render(site, fmt)
        print(f"{fmt}: {mp4.relative_to(Path.cwd()) if mp4.is_relative_to(Path.cwd()) else mp4} · "
              f"{mp4.stat().st_size / 1e6:.1f} MB · {time.monotonic() - t:.0f} s to render")


if __name__ == "__main__":
    main()

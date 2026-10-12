"""The site kit: the dealer site's design, shared between CODE and the Web Builder (Day 5).

Who owns what (the learner's choice, 2026-10-10: "shared: code base + agent"):

    code (this package)                        the Web Builder agent (content.json)
    ----------------------------------------   ---------------------------------------
    layout, type scale, card, phone layout,    the words: headline, intro, the lot's heading,
    focus/contrast floor (base.css)            the "how we sell" promises, the hold button label
    colour ROLES from the brand doc's colours  which hero: big type, or one car's photo
    every car fact, grouping, hold badges      ─
    hours, phone, email (from the brief)       ─

Why: when the agent invented the whole design each run, quality changed from run to run and the
live site ended up dark + red with an ALL-CAPS headline. A brand change still changes the site
(colours, fonts and words all come from the brand doc), which is what eval W2 checks.

Everything the agent writes is escaped here, so content.json can't inject HTML or scripts.
"""

from __future__ import annotations

import colorsys
import json
import re
from html import escape
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

KIT = Path(__file__).resolve().parent
BASE_CSS = (KIT / "base.css").read_text()

# The dealer's fixed facts. From data/brief.md (the brief is the source; these are its exact values).
DEALER = {"name": "Copper Mile Motors", "phone": "(404) 555-0142", "tel": "+14045550142",
          "email": "hello@coppermile.example", "place": "Marietta, Georgia",
          "hours": [("Monday to Friday", "9 am to 7 pm"), ("Saturday", "9 am to 5 pm"), ("Sunday", "closed")]}
KINDS = [("SUVs", {"SUV"}), ("Trucks", {"Pickup"}), ("Cars", set())]  # anything else → "Cars"

Text = lambda n: Annotated[str, StringConstraints(min_length=1, max_length=n, strip_whitespace=True)]  # noqa: E731


class Promise(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Text(50)
    text: Text(220)


class Content(BaseModel):
    """content.json, written by the Web Builder. The only part of the site a model writes."""
    model_config = ConfigDict(extra="forbid")
    hero: Literal["type", "photo"]
    hero_stock_no: Annotated[str, StringConstraints(pattern=r"^CM-\d{4}$")] | None = None
    headline: Text(90)
    intro: Text(320)
    lot_heading: Text(40)
    promises_heading: Text(40)
    promises: list[Promise] = Field(min_length=2, max_length=4)
    hold_label: Text(30)

    @model_validator(mode="after")
    def no_amounts_in_headings(self) -> "Content":
        """S8 Q4 by construction: the car's full price must be the most prominent amount, so no dollar
        amount may sit in a heading or the button (measured 10/10: a "$250" promise title made the
        deposit outrank every price, and the reviewer blocked the deploy)."""
        headings = [self.headline, self.lot_heading, self.promises_heading, self.hold_label,
                    *(p.title for p in self.promises)]
        bad = [h for h in headings if re.search(r"\$\s?\d", h)]
        if bad:
            raise ValueError(f"no dollar amounts in headings or the button (S8 Q4: the car's price must be "
                             f"the most prominent amount); move it to the text: {bad[0]!r}")
        return self

    @model_validator(mode="after")
    def photo_needs_car(self) -> "Content":
        if self.hero == "photo" and not self.hero_stock_no:
            raise ValueError("hero 'photo' needs hero_stock_no (the car whose photo leads the page)")
        return self


# ------------------------------------------------------------------ colour roles


def _rgb(hex_: str) -> tuple[float, float, float]:
    h = hex_.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def luminance(hex_: str) -> float:
    """WCAG relative luminance."""
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in _rgb(hex_)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _saturation(hex_: str) -> float:
    return colorsys.rgb_to_hls(*_rgb(hex_))[2]


def shade_for(color: str, against: str, target: float = 4.5) -> str:
    """The same hue, darkened (or lightened, on a dark page) just enough to reach `target` contrast
    against `against`. So copper stays copper, but text on it and over it stays readable."""
    r, g, b = _rgb(color)
    toward = 0.0 if luminance(against) > 0.18 else 1.0
    for step in range(0, 101, 2):
        t = step / 100
        mixed = "#" + "".join(f"{round(255 * (c + (toward - c) * t)):02x}" for c in (r, g, b))
        if contrast(mixed, against) >= target:
            return mixed
    return "#000000" if toward == 0.0 else "#ffffff"


def roles(colors: list[str], background: str | None = None) -> dict[str, str]:
    """Brand colours → page roles, mostly by measurement: page = the colour the brand doc calls the
    background (else the lightest), text = the colour furthest from it in lightness,
    accent = the most saturated of the rest, deep = the next one. Text on any colour is whichever
    of page/ink reads better on it. If page and text contrast below 7:1 (WCAG AAA), text falls
    back to near-black or white so the site stays readable whatever the brand doc says."""
    bg = background if background in colors else max(colors, key=luminance)
    ink = max((c for c in colors if c != bg), key=lambda c: contrast(c, bg))
    rest = [c for c in colors if c not in (bg, ink)] or [ink]
    accent, *others = sorted(rest, key=_saturation, reverse=True)
    deep = others[0] if others else ink
    if contrast(bg, ink) < 7:
        ink = "#1a1a1a" if luminance(bg) > 0.18 else "#ffffff"
    on = lambda c: bg if contrast(c, bg) >= contrast(c, ink) else ink  # noqa: E731
    # band = a FILL (hero, buttons): the brand hue darkened until the light colour reads on it, so
    # copper stays copper and red stays red on light and dark pages alike.
    light = max(bg, ink, key=luminance)
    clay = shade_for(accent, light)
    # price = TEXT on the page: the accent shaded until it reads on the page colour (S8 Q4: legible).
    return {"bg": bg, "ink": ink, "accent": accent, "on-accent": on(accent), "clay": clay,
            "on-clay": light, "deep": deep, "on-deep": on(deep), "price": shade_for(accent, bg)}


def background_of(brand: dict) -> str | None:
    """The colour whose `use` says it is the page background, if the brand doc names one."""
    return next((c["hex"].lower() for c in brand["colors"]
                 if re.search(r"\b(page )?background\b", c["use"], re.I) and "button" not in c["use"].lower()), None)


def theme_css(brand: dict) -> str:
    hexes = [c["hex"].lower() for c in brand["colors"]]
    r = roles(hexes, background_of(brand))
    fonts = [f for f in brand.get("fonts", []) if re.fullmatch(r"[A-Za-z0-9 ]{1,60}", f)] or ["Georgia"]
    display, body = fonts[0], (fonts[1] if len(fonts) > 1 else fonts[0])
    lines = [f"  --{k}: {v};" for k, v in r.items()]
    lines += [f"  --brand-{i + 1}: {h}; /* {escape(c['name'])} */" for i, (h, c) in enumerate(zip(hexes, brand["colors"]))]
    lines += [f'  --display: "{display}";', f'  --body: "{body}";',
              "  --muted: color-mix(in srgb, var(--ink) 72%, var(--bg));",
              "  --line: color-mix(in srgb, var(--ink) 16%, var(--bg));"]
    return ":root {\n" + "\n".join(lines) + "\n}\n\n" + BASE_CSS


def fonts_link(brand: dict) -> str:
    fonts = [f for f in brand.get("fonts", []) if re.fullmatch(r"[A-Za-z0-9 ]{1,60}", f)][:2]
    if not fonts:
        return ""
    fam = "&".join(f"family={f.replace(' ', '+')}:wght@400;600;700" for f in fonts)
    return ('<link rel="preconnect" href="https://fonts.googleapis.com">\n'
            '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>\n'
            f'<link rel="stylesheet" href="https://fonts.googleapis.com/css2?{fam}&display=swap">')


# ------------------------------------------------------------------ pages


def _head(title: str, description: str, brand: dict, css_path: str = "styles.css") -> str:
    return (f'<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f"<title>{escape(title)}</title>\n"
            f'<meta name="description" content="{escape(description)}">\n'
            f'<link rel="icon" href="/favicon.svg" type="image/svg+xml">\n'
            f"{fonts_link(brand)}\n<link rel=\"stylesheet\" href=\"{css_path}\">\n</head>\n")


def _sign(home: str = "/") -> str:
    d = DEALER
    return (f'<header class="sign"><div class="wrap">'
            f'<a class="name" href="{home}">{escape(d["name"])}</a>'
            f'<span class="reach"><a href="tel:{d["tel"]}">{escape(d["phone"])}</a>'
            f'<span>Mon to Fri 9 to 7, Sat 9 to 5</span></span></div></header>')


def _footer(cars: list[dict]) -> str:
    return ('<footer><div class="wrap">'
            f'<p>{escape(DEALER["name"])}, {escape(DEALER["place"])}. Every price includes our $599 '
            "documentation fee. Tax, title and registration are extra.</p>"
            "<p>Car photos show the same model, not the exact car, and are used under their Creative "
            "Commons licences; each photo's author and licence are linked under it.</p>"
            "<p>This is a demo site: Copper Mile Motors is a fictional dealer.</p>"
            "</div></footer>")


def car_title(car: dict) -> str:
    return f"{car['year']} {car['make']} {car['model']} {car['trim']}"


def photo_credit(car: dict) -> str:
    p = car.get("photo") or {}
    if not p:
        return ""
    return (f'Photo: <a href="{escape(p["page_url"])}">{escape(p["author"])}</a>, '
            f'<a href="{escape(p["license_url"])}">{escape(p["license"])}</a>. {escape(car.get("photo_note") or "")}')


def specs_line(car: dict) -> str:
    return (f"{car['mileage']:,} miles, {escape(car['drivetrain'])}, {escape(car['transmission']).lower()}, "
            f"{escape(car['exterior_color']).lower()}, seats {car['seats']}")


def car_href(car: dict) -> str:
    return f"/cars/{car['stock_no'].lower()}.html"


def hold_link(car: dict, label: str, checkout: dict | None = None) -> str:
    """'Hold this car'. With `checkout` (the gate's public URL is known, Day 6): a button that starts
    the $250 Stripe test checkout. Without it: an honest mailto, the dealer answers by email.
    The live site stays on the mailto until the gate is public (Day 8, Fly)."""
    if checkout:
        return (f'<button class="button" type="button" data-hold="{escape(car["stock_no"])}" '
                f'data-price="{car["price_usd"]}">{escape(label)}</button>'
                '<p class="hold-msg" role="status" aria-live="polite"></p>')
    subject = f"Hold request: {car_title(car)} ({car['stock_no']})".replace(" ", "%20")
    return f'<a class="button" href="mailto:{DEALER["email"]}?subject={subject}">{escape(label)}</a>'


HOLD_JS = """
(function () {
  var GATE = __GATE__, build = (document.querySelector('meta[name="pitcrew-build"]') || {}).content || "";
  var token = null, waiting = [];
  window.pcTurnstile = function (t) { token = t; waiting.splice(0).forEach(function (f) { f(t); }); };
  function botToken() { return token ? Promise.resolve(token) : new Promise(function (r) { waiting.push(r); }); }
  function visitor() {   // "the same browser", for the one-hold-per-visitor rule (not a login)
    try {
      var v = localStorage.getItem("pc_vid");
      if (!/^vis_[0-9a-f]{24}$/.test(v || "")) {
        var a = new Uint8Array(12); crypto.getRandomValues(a);
        v = "vis_" + Array.prototype.map.call(a, function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
        localStorage.setItem("pc_vid", v);
      }
      return v;
    } catch (e) { return ""; }
  }
  document.querySelectorAll("button[data-hold]").forEach(function (btn) {
    var msg = btn.nextElementSibling, label = btn.textContent;
    btn.addEventListener("click", function () {
      btn.disabled = true; btn.textContent = "One moment\u2026"; msg.textContent = "";
      botToken().then(function (t) {
        return fetch(GATE + "/checkout/" + btn.dataset.hold, {
          method: "POST", headers: {"content-type": "application/json", "x-pc-visitor": visitor()},
          body: JSON.stringify({build_id: build, turnstile_token: t, price_shown_usd: Number(btn.dataset.price)})
        });
      }).then(function (r) { return r.json().then(function (j) { return [r.ok, j]; }); })
        .then(function (res) {
          if (res[0] && res[1].checkout_url) { location.href = res[1].checkout_url; return; }
          msg.textContent = (res[1] && res[1].message) || "Something went wrong. Please call us.";
          btn.disabled = false; btn.textContent = label; token = null;
          if (window.turnstile) window.turnstile.reset();   // a bot-check token works once
        })
        .catch(function () {
          msg.textContent = "We could not reach the reservation system. Please call us.";
          btn.disabled = false; btn.textContent = label;
        });
    });
  });
})();
"""


def js_string(value: str) -> str:
    """A JavaScript string literal that can't close the <script> tag it sits in."""
    return json.dumps(value).replace("</", "<\\/")


def checkout_script(checkout: dict | None) -> str:
    """Cloudflare's invisible bot check + the hold button's script. Empty when checkout is off."""
    if not checkout:
        return ""
    return ('<script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async defer></script>\n'
            f'<div class="cf-turnstile" data-sitekey="{escape(checkout["turnstile_site_key"])}" '
            'data-callback="pcTurnstile" data-size="flexible" data-appearance="interaction-only"></div>\n'
            "<script>" + HOLD_JS.replace("__GATE__", js_string(checkout["gate_url"])) + "</script>\n")


def card(car: dict, content: Content, checkout: dict | None = None) -> str:
    """One car on the home page. Every fact comes from the database row, never from a model."""
    photo = car.get("photo") or {}
    badge = '<span class="badge">On hold right now</span>' if car["status"] == "hold" else ""
    return (f'<li class="car" id="{car["stock_no"].lower()}">'
            f'<img src="{escape(photo.get("image_url", ""))}" alt="{escape(car_title(car))}, same model as this car" '
            f'width="640" height="480" loading="lazy">'
            f'<p class="credit">{photo_credit(car)}</p>'
            f'<p class="price"><strong>${car["price_usd"]:,}</strong></p>'
            f'<p class="fee">Includes the $599 documentation fee</p>'
            f'<h3><a href="{car_href(car)}">{escape(car_title(car))}</a></h3>'
            f'<p class="specs">{specs_line(car)}</p>'
            f'<p class="features">{escape(", ".join(car["features"]))}</p>{badge}'
            f'<div class="actions">{hold_link(car, content.hold_label, checkout) if car["status"] == "available" else ""}'
            f'<a href="{car_href(car)}">Details</a></div></li>')


def car_page(car: dict, content: Content, brand: dict, cars: list[dict], checkout: dict | None = None) -> str:
    """One page per car (Day 5 step 6). Every fact from the database row; the only agent words are the
    hold button's label. The "what we know" box is the brief's own promise, in code: sold as-is, with
    a free inspection report, and nothing about history or condition we can't check."""
    photo = car.get("photo") or {}
    title = car_title(car)
    facts = [("Mileage", f'{car["mileage"]:,} miles'), ("Year", str(car["year"])), ("Make", car["make"]),
             ("Model", car["model"]), ("Trim", car["trim"]), ("Body", car["body"]),
             ("Drivetrain", car["drivetrain"]), ("Transmission", car["transmission"]), ("Fuel", car["fuel"]),
             ("Color", car["exterior_color"]), ("Seats", str(car["seats"])), ("Stock number", car["stock_no"])]
    rows = "".join(f"<dt>{escape(k)}</dt><dd>{escape(v)}</dd>" for k, v in facts)
    features = "".join(f"<li>{escape(f)}</li>" for f in car["features"])
    if car["status"] == "available":
        action = hold_link(car, content.hold_label, checkout)
        hold_note = ("<p>Holding it takes a $250 deposit. It's fully refundable and keeps the car for you "
                     "for 72 hours, so you can come in for a test drive.</p>")
    else:
        action, hold_note = '<span class="badge">On hold right now</span>', ""
    description = f"{title}, {car['mileage']:,} miles, ${car['price_usd']:,} including the $599 documentation fee."
    return (_head(f"{title} for sale in {DEALER['place']}: {DEALER['name']}", description, brand, "/styles.css")
            + "<body>\n" + _sign() + '\n<main class="car-page"><div class="wrap">'
            + '<a class="back" href="/">Back to all cars</a><div class="layout">'
            + f'<figure><img src="{escape(photo.get("image_url", ""))}" '
            + f'alt="{escape(title)}, same model as this car" width="960" height="720">'
            + f'<figcaption class="credit">{photo_credit(car)}</figcaption></figure>'
            + f"<div><h1>{escape(title)}</h1>"
            + f'<p class="price"><strong>${car["price_usd"]:,}</strong></p>'
            + "<p>Includes our $599 documentation fee. Tax, title and registration are extra.</p>"
            + f'<div class="actions">{action}</div>{hold_note}'
            + f"<dl>{rows}</dl><h2>Listed features</h2><ul>{features}</ul>"
            + '<div class="known"><p>Sold as-is, with a free inspection report. Ask us for it. '
              "We tell you what we know about a car and what we don't.</p>"
            + f'<p>Questions? Call <a href="tel:{DEALER["tel"]}">{escape(DEALER["phone"])}</a>.</p></div>'
            + "</div></div></div></main>\n" + _footer(cars) + "\n" + checkout_script(checkout)
            + "</body>\n</html>\n")


def _kind(car: dict) -> str:
    return next((name for name, bodies in KINDS if car["body"] in bodies), "Cars")


def index_page(content: Content, brand: dict, cars: list[dict], checkout: dict | None = None) -> str:
    """The home page. Only advertisable cars: 'available' and 'hold' (sold/reserved never, S8 Q10)."""
    cars = [c for c in cars if c["status"] in ("available", "hold")]
    lead = next((c for c in cars if c["stock_no"] == content.hero_stock_no), None) if content.hero == "photo" else None
    hero_text = (f'<h1>{escape(content.headline)}</h1><p>{escape(content.intro)}</p>'
                 f'<p class="count">{len(cars)} cars on the lot right now. Every price includes our $599 '
                 "documentation fee.</p>")
    if lead:
        p = lead.get("photo") or {}
        hero = (f'<section class="hero with-photo"><div class="wrap"><div>{hero_text}</div>'
                f'<figure><img src="{escape(p.get("image_url", ""))}" alt="{escape(car_title(lead))}, same model" '
                f'width="960" height="720"><figcaption class="credit">{photo_credit(lead)}</figcaption></figure>'
                "</div></section>")
    else:
        hero = f'<section class="hero"><div class="wrap">{hero_text}</div></section>'

    groups = []
    for name, _ in KINDS:
        these = [c for c in cars if _kind(c) == name]
        if these:
            groups.append(f'<h3 class="kind">{name}</h3><ul class="cars">'
                          + "".join(card(c, content, checkout) for c in these) + "</ul>")
    promises = "".join(f"<li><h3>{escape(p.title)}</h3><p>{escape(p.text)}</p></li>" for p in content.promises)
    hours = "".join(f"<tr><td>{d}</td><td>{h}</td></tr>" for d, h in DEALER["hours"])

    return (_head(f"{DEALER['name']}: used cars in {DEALER['place']}", content.intro, brand)
            + "<body>\n" + _sign() + "\n<main>\n" + hero
            + '\n<section class="lot"><div class="wrap">'
            + f"<h2>{escape(content.lot_heading)}</h2>"
            + '<p class="price-rule">Every price below is the full price and includes our $599 documentation '
              "fee. Tax, title and registration are extra.</p>"
            + "".join(groups) + "</div></section>\n"
            + f'<section class="promises"><div class="wrap"><h2>{escape(content.promises_heading)}</h2>'
            + f"<ul>{promises}</ul></div></section>\n"
            + '<section class="visit"><div class="wrap"><h2>Visit the lot</h2><div class="cols">'
            + f"<div><table>{hours}</table></div>"
            + f'<div><p><a href="tel:{DEALER["tel"]}">{escape(DEALER["phone"])}</a></p>'
            + f'<p><a href="mailto:{DEALER["email"]}">{escape(DEALER["email"])}</a></p>'
            + f"<p>{escape(DEALER['place'])}</p></div></div></div></section>\n</main>\n"
            + _footer(cars) + "\n" + checkout_script(checkout) + "</body>\n</html>\n")


RESERVED_JS = """
(function () {
  var GATE = __GATE__, out = document.getElementById("result");
  var sid = new URLSearchParams(location.search).get("session_id") || "", tries = 0;
  if (!/^cs_test_[A-Za-z0-9]+$/.test(sid)) { out.textContent = "We could not find your reservation. Please call us."; return; }
  (function ask() {
    fetch(GATE + "/checkout/" + sid + "/status").then(function (r) { return r.json(); }).then(function (j) {
      if (j.status === "reserved") {
        out.innerHTML = "";
        var h = document.createElement("h1"); h.textContent = "The car is yours to come and see.";
        var p = document.createElement("p"); p.textContent = "Your reservation number is " + j.reservation_no +
          ". We will email you to set up a test drive, or call us any time. Bring the number with you.";   // Day 9: the follow-up email ships
        out.appendChild(h); out.appendChild(p);
      } else if (j.status === "expired") {
        out.textContent = "This checkout ended without a payment, so nothing was charged. The car may be available again.";
      } else if (tries++ < 30) {
        out.textContent = "Confirming your payment\u2026"; setTimeout(ask, 2000);
      } else {
        out.textContent = "Your payment is still being confirmed. Call us and we will check it for you.";
      }
    }).catch(function () { out.textContent = "We could not check your reservation. Please call us."; });
  })();
})();
"""


def reserved_page(brand: dict, cars: list[dict], checkout: dict) -> str:
    """Where Stripe sends a shopper after paying (success_url). It asks the GATE whether the order
    row exists, and shows the reservation number only then (DESIGN §4: the page never trusts the
    redirect alone; anyone can type this URL)."""
    return (_head(f"Your reservation: {DEALER['name']}", "Your car reservation at Copper Mile Motors.", brand)
            + "<body>\n" + _sign() + '\n<main class="reserved"><div class="wrap">'
            + '<div id="result" role="status" aria-live="polite">Confirming your payment\u2026</div>'
            + f'<p>Questions? Call <a href="tel:{DEALER["tel"]}">{escape(DEALER["phone"])}</a>.</p>'
            + '<p><a href="/">Back to all cars</a></p></div></main>\n' + _footer(cars) + "\n"
            + "<script>" + RESERVED_JS.replace("__GATE__", js_string(checkout["gate_url"])) + "</script>\n"
            + "</body>\n</html>\n")


def favicon(brand: dict) -> str:
    r = roles([c["hex"].lower() for c in brand["colors"]], background_of(brand))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="6" '
            f'fill="{r["accent"]}"/><text x="16" y="22" text-anchor="middle" font-family="Georgia,serif" '
            f'font-size="18" font-weight="700" fill="{r["on-accent"]}">CM</text></svg>')


def assemble(content_json: str, brand: dict, inventory: dict, checkout: dict | None = None) -> dict[str, str]:
    """content.json + brand doc + database → the site's files. Raises ValueError with a message the
    agent can act on (pydantic's ValidationError is a ValueError).
    checkout = {"gate_url", "turnstile_site_key"} turns on the real hold button + reserved.html."""
    content = Content.model_validate(json.loads(content_json))
    cars = inventory["cars"]
    if content.hero_stock_no and content.hero_stock_no not in {c["stock_no"] for c in cars}:
        raise ValueError(f"hero_stock_no {content.hero_stock_no} is not on the lot")
    listed = [c for c in cars if c["status"] in ("available", "hold")]   # sold/reserved: no page (S8 Q10)
    pages = {car_href(c).lstrip("/"): car_page(c, content, brand, listed, checkout) for c in listed}
    if checkout:
        pages["reserved.html"] = reserved_page(brand, listed, checkout)
    return {"index.html": index_page(content, brand, cars, checkout), "styles.css": theme_css(brand),
            "favicon.svg": favicon(brand), **pages}

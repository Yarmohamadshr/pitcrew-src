"""One command up: check the setup, prepare the database, start the gate + the crew, wait until ready.

    python up.py            # everything, then keeps running; Ctrl-C stops both
    python up.py --check    # only the checks (.env, ports, database), starts nothing

What it does, in order (each step stops with a plain message if something is missing):
  1 Python 3.12+ and the packages from requirements.txt
  2 .env exists and every REQUIRED value is filled in (not the .env.example placeholder)
  3 ports 8080 (gate) and 8081 (crew) are free
  4 python -m db.apply      — creates/refreshes the tables (safe to run twice)
  5 the gate on :8080 — the only process that gets the keys (it reads .env itself)
  6 the crew on :8081    — started WITHOUT any secret: every .env name except its own settings is
                           removed from its environment, so even keys exported in your shell don't
                           reach it (crew/gate_llm.py refuses to start if ANTHROPIC_API_KEY is set)
  7 waits for /health on both and /ready on the gate, prints what /ready checked
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GATE_PORT, CREW_PORT = 8080, 8081
REQUIRED = ["DATABASE_URL", "TOKEN_SECRET", "DEV_OWNER_KEY", "ANTHROPIC_API_KEY", "SUPABASE_URL",
            "SUPABASE_PUBLISHABLE_KEY", "VERCEL_TOKEN", "STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET",
            "TURNSTILE_SECRET"]
OPTIONAL = {"PHOENIX_COLLECTOR_ENDPOINT": "no traces", "PHOENIX_API_KEY": "no traces",
            "EMAIL_API_KEY": "emails are refused honestly, not faked", "TEST_INBOX": "emails go nowhere",
            "OWNER_TEST_EMAIL": "the eval can't log in as the owner",
            "VERCEL_PROJECT": "default copper-mile-motors (the Vercel project the site deploys to)",
            "SITE_ORIGIN": "default https://copper-mile-motors.vercel.app"}
CREW_MAY_SEE = {"GATE_URL", "GATE_PUBLIC_URL", "TURNSTILE_SITE_KEY", "PHOENIX_COLLECTOR_ENDPOINT", "PHOENIX_API_KEY"}


def stop(msg: str) -> None:
    raise SystemExit(f"\n✗ {msg}\n")


def ok(msg: str) -> None:
    print(f"✓ {msg}")


def read_env() -> dict[str, str]:
    from dotenv import dotenv_values
    return {k: (v or "").strip() for k, v in dotenv_values(ROOT / ".env").items()}


def placeholder(v: str) -> bool:
    return not v or "<" in v or v.endswith("...") or "[YOUR-PASSWORD]" in v


def check() -> dict[str, str]:
    if sys.version_info < (3, 12):
        stop(f"Python 3.12+ needed, this is {sys.version.split()[0]}")
    try:
        import fastapi, google.adk, psycopg, stripe, uvicorn  # noqa: F401,E401
    except ImportError as e:
        stop(f"missing package ({e.name}): pip install -r requirements.txt")
    ok(f"Python {sys.version.split()[0]} + packages")

    if not (ROOT / ".env").exists():
        stop("no .env: cp .env.example .env, then fill it in (each line says where the value comes from)")
    env = read_env()
    missing = [k for k in REQUIRED if placeholder(env.get(k, ""))]
    if missing:
        stop(f".env: still empty or a placeholder: {', '.join(missing)}")
    if not env["STRIPE_SECRET_KEY"].startswith("sk_test_"):
        stop("STRIPE_SECRET_KEY must be a TEST key (sk_test_…); the gate refuses live keys")
    ok(f".env: all {len(REQUIRED)} required values set")
    for k, without in OPTIONAL.items():
        if placeholder(env.get(k, "")):
            print(f"  · {k} not set → {without}")

    for port, who in ((GATE_PORT, "gate"), (CREW_PORT, "crew")):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                stop(f"port {port} ({who}) is already in use — an old gate/crew? `lsof -nP -iTCP:{port}` shows who")
    ok(f"ports {GATE_PORT} and {CREW_PORT} free")

    r = subprocess.run([sys.executable, "-m", "db.apply"], cwd=ROOT, capture_output=True, text=True)
    if r.returncode:
        stop(f"database: python -m db.apply failed\n{(r.stderr or r.stdout).strip()[-600:]}")
    ok("database schema applied (pitcrew schema, safe to re-run)")
    return env


def get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except OSError:
        return 0, ""


def start(env_file: dict[str, str]) -> None:
    base = {**os.environ, "PYTHONPATH": str(ROOT)}
    # .env wins over the shell: a stale `export ANTHROPIC_API_KEY=…` in your shell must not replace
    # the key in .env (python-dotenv never overrides a variable that's already set).
    gate_env = base | {k: v for k, v in env_file.items() if v}
    gate = subprocess.Popen([sys.executable, "-m", "uvicorn", "gate.app:app", "--port", str(GATE_PORT)],
                            cwd=ROOT, env=gate_env)
    crew_env = {k: v for k, v in base.items() if k not in env_file or k in CREW_MAY_SEE}
    crew_env.pop("ANTHROPIC_API_KEY", None)
    crew = subprocess.Popen([sys.executable, "-m", "uvicorn", "crew.main:app", "--host", "127.0.0.1",
                             "--port", str(CREW_PORT)], cwd=ROOT, env=crew_env)
    procs = {"gate": gate, "crew": crew}

    def shutdown(*_):
        for p in procs.values():
            if p.poll() is None:
                p.send_signal(signal.SIGINT)
        for p in procs.values():
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        raise SystemExit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        for name, p in procs.items():
            if p.poll() is not None:
                print(f"\n✗ the {name} stopped while starting (exit {p.returncode}); its log is above")
                shutdown()
        code, body = get(f"http://127.0.0.1:{GATE_PORT}/ready")
        crew_ok = get(f"http://127.0.0.1:{CREW_PORT}/health")[0] == 200
        if code == 200 and crew_ok:
            checks = json.loads(body).get("checks", {})
            print("\n✓ ready — " + " · ".join(f"{k} {v}" for k, v in checks.items()))
            print(f"""
  Owner console   http://localhost:{GATE_PORT}/console   (log in as a Supabase user listed in pitcrew.members)
  Gate health     http://localhost:{GATE_PORT}/ready
  Run the eval    python -m eval.eval --day 10          (in another terminal; ~$1–2, it launches the crew)
  Stop            Ctrl-C (stops both)
""")
            break
        time.sleep(1)
    else:
        print(f"\n✗ not ready after 90 s: /ready said {code} {body[:300]}")
        shutdown()

    while True:  # keep both running; if one dies, stop the other and say so
        for name, p in procs.items():
            if p.poll() is not None:
                print(f"\n✗ the {name} stopped (exit {p.returncode}); stopping the other")
                shutdown()
        time.sleep(1)


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)  # our ✓ lines appear at once, also when piped to a file
    a = argparse.ArgumentParser(description="PitCrew: one command up")
    a.add_argument("--check", action="store_true", help="only check the setup, start nothing")
    only_check = a.parse_args().check
    env = check()
    if not only_check:
        start(env)

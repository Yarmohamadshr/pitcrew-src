"""Capability tokens: the agents' passes. DESIGN §3, SPEC §4.

A capability token is a signed note from the gate that says:
    "this is the MARKETER, in run run_abc…, it may request publish_post and send_email,
     until 14:05."
It is a JWT (JSON Web Token): three base64 parts, header.claims.signature. Anyone can READ the
claims, but only the gate can WRITE a valid signature, because only the gate has TOKEN_SECRET.
Change one letter of the claims (e.g. add "deploy_site") and the signature no longer matches.

The signature alone isn't enough: a signed token stays valid until it expires. So we also keep
sha256(token) in the tokens table, which lets the gate REVOKE a token early (3 bad requests,
or the owner pressing Stop). We store the hash, never the token: a leaked table can't be
replayed.
"""

from __future__ import annotations

import hashlib
import secrets
import string
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import jwt
from psycopg import AsyncConnection

from gate.errors import GateError

ALGORITHM = "HS256"
STRIKES_TO_REVOKE = 3

# Which actions each agent may REQUEST (SPEC §4). The model each may call is AGENT_MODELS in the
# contract. The heartbeat's token is issued inside the gate, not here.
AGENT_ACTIONS: dict[str, list[str]] = {
    "strategist": [],
    "web_builder": ["deploy_site"],
    "marketer": ["publish_post", "send_email"],
    "ops": ["enable_checkout"],
}


@dataclass(frozen=True)
class TokenInfo:
    run_id: str
    agent: str
    actions: tuple[str, ...]
    token_hash: str


def new_id(prefix: str) -> str:
    """run_ / act_ / apr_ … + 12 lowercase letters and digits (the contract's id pattern)."""
    alphabet = string.ascii_lowercase + string.digits
    return prefix + "".join(secrets.choice(alphabet) for _ in range(12))


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def issue_tokens(conn: AsyncConnection, secret: str, run_id: str,
                       ttl_seconds: int, agents: dict[str, list[str]] | None = None) -> dict[str, str]:
    """One token per agent for this run. Returns {agent: token}. `agents` narrows it (a follow-up
    run gets the Marketer only, allowed send_email only); it can never add an action."""
    exp = int(time.time()) + ttl_seconds
    tokens = {}
    for agent, actions in (agents or AGENT_ACTIONS).items():
        if not set(actions) <= set(AGENT_ACTIONS[agent]):
            raise ValueError(f"{agent} may not be given {actions}")
        claims = {"run_id": run_id, "agent": agent, "actions": actions, "exp": exp,
                  "jti": secrets.token_hex(8)}  # jti: makes every token unique, even with equal claims
        token = jwt.encode(claims, secret, algorithm=ALGORITHM)
        await conn.execute(
            "insert into pitcrew.tokens (token_hash, run_id, agent, actions, expires_at) "
            "values (%s, %s, %s, %s, %s)",
            (hash_token(token), run_id, agent, actions, datetime.fromtimestamp(exp, timezone.utc)))
        tokens[agent] = token
    return tokens


async def verify_token(conn: AsyncConnection, secret: str, token: str | None) -> TokenInfo:
    """Who is calling, and are they still allowed in? Raises GateError otherwise."""
    if not token:
        raise GateError(401, "unauthenticated", "no capability token")
    try:
        claims = jwt.decode(token, secret, algorithms=[ALGORITHM],  # pin the algorithm: never trust
                            options={"require": ["exp", "run_id", "agent"]})  # the token's own header
    except jwt.ExpiredSignatureError:
        raise GateError(401, "unauthenticated", "capability token expired")
    except jwt.InvalidTokenError:
        raise GateError(401, "unauthenticated", "capability token invalid")

    token_hash = hash_token(token)
    row = await (await conn.execute(
        "select revoked from pitcrew.tokens where token_hash = %s", (token_hash,))).fetchone()
    if row is None:  # signed with our secret but never issued: treat as forged
        raise GateError(401, "unauthenticated", "capability token unknown")
    if row[0]:
        raise GateError(403, "token_revoked", "capability token revoked")
    return TokenInfo(claims["run_id"], claims["agent"], tuple(claims.get("actions", [])), token_hash)


def require_action(info: TokenInfo, action: str) -> None:
    """Authorization: may THIS agent request THIS action?"""
    if action not in info.actions:
        raise GateError(403, "forbidden", f"{info.agent} may not request {action}")


async def add_strike(conn: AsyncConnection, info: TokenInfo) -> int:
    """One invalid request. The third revokes the token (DESIGN §8). Returns the new count."""
    row = await (await conn.execute(
        "update pitcrew.tokens set strikes = least(strikes + 1, %s), "
        "revoked = revoked or strikes + 1 >= %s where token_hash = %s returning strikes",
        (STRIKES_TO_REVOKE, STRIKES_TO_REVOKE, info.token_hash))).fetchone()
    return row[0]


async def revoke_run(conn: AsyncConnection, run_id: str) -> int:
    """The owner's Stop button: every token of the run stops working at once."""
    cur = await conn.execute(
        "update pitcrew.tokens set revoked = true where run_id = %s and not revoked", (run_id,))
    return cur.rowcount

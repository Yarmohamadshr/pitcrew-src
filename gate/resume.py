"""Resume a launch the crew lost (it crashed or restarted). DESIGN §5 "a crash in the middle of a launch",
§9 "resumes a run that timed out once"; eval I4.

The crew keeps its runs in MEMORY, so a crash forgets them. What survives is ours: the run row, the
steps each agent finished (gate/steps.py), the money already spent, the approvals. Resuming = hand the
SAME run back to a crew with new tokens; each agent's before_agent_callback then asks "did I already
finish?" and skips itself (crew/callbacks.py), so nothing finished is paid for twice.

    POST /runs/{run_id}/resume      owner: "start it again where it stopped"
    lost_runs(app, trace_id)        the heartbeat: find runs the crew no longer has; resume each ONCE,
                                    a second loss → failed + warning alert (a human looks)

Safety first: before resuming we ASK THE CREW whether it still has the run. Two crews running one
launch would ask for every approval twice and spend twice; a stuck run is the smaller harm. If the
crew can't be reached we change nothing: "can't see" is not "lost".

Old tokens are revoked (the dead crew's copies are gone, and only their hashes are here); new ones
last until the run's original 2-hour pass would have ended, at least 30 minutes. The run keeps its
trace id, so Phoenix shows the restart in the same story, and its cost_usd, so the $5 cap still
counts what the first try spent. Launches only: a follow-up email run is never resumed (an email
that may have been sent goes to a human, DESIGN §5); the heartbeat's stale-run chore closes it.
"""

from __future__ import annotations

import logging

import httpx
from fastapi import APIRouter, Depends, Request

from gate.auth import require_owner
from gate.errors import GateError
from gate.owner_auth import on_fly
from gate.pipeline import many, one, raise_alert, write_audit
from gate.tokens import issue_tokens, revoke_run

log = logging.getLogger("pitcrew.gate.resume")
router = APIRouter()

MIN_TOKEN_SECONDS = 30 * 60
AUTO_RESUMES = 1                          # the heartbeat resumes a lost run once; the owner may again


def where_am_i() -> str:
    """'fly' or 'local'. Stored on each run (runs.started_on): the laptop and Fly share ONE database,
    so without it the Fly heartbeat would find a laptop run, ask the FLY crew, hear 404, and start a
    second copy of it there."""
    return "fly" if on_fly() else "local"


async def crew_has(settings, run_id: str) -> bool | None:
    """True = the crew is working on it (or finished it in memory), False = the crew never heard of it
    (404), None = no answer (crew down or slow): not enough to call the run lost."""
    try:
        async with httpx.AsyncClient(timeout=5) as crew:
            r = await crew.get(f"{settings.crew_url}/runs/{run_id}")
    except httpx.HTTPError:
        return None
    if r.status_code == 404:
        return False
    return True if r.status_code == 200 else None


async def resume(app, run_id: str, trace_id: str, by: str, owner: str | None = None) -> dict:
    """Hand the run back to the crew. Raises GateError when it must not (or can't) be resumed."""
    settings = app.state.settings
    async with app.state.pool.connection() as conn:
        run = await one(conn, "select run_id, status, kind, test, trace_id, resumes, started_on, "
                              "extract(epoch from started_at + interval '2 hours' - now())::int as left_s "
                              "from pitcrew.runs where run_id = %s", (run_id,))
        if run is None:
            raise GateError(404, "not_found", f"no run {run_id}")
        if run["kind"] != "launch" or run["test"]:
            raise GateError(409, "not_resumable", "only a real launch run can be resumed")
        if run["started_on"] != where_am_i():
            raise GateError(409, "not_resumable", f"{run_id} was started on {run['started_on'] or 'an older gate'}, "
                                                  f"not here ({where_am_i()}): resume it there")
        if run["status"] not in ("running", "paused"):
            raise GateError(409, "not_resumable", f"{run_id} is {run['status']}: nothing to resume")
        has = await crew_has(settings, run_id)
        if has is None:
            raise GateError(502, "upstream_failed", "the crew didn't answer: can't tell whether it still has the run")
        if has:
            raise GateError(409, "not_resumable", f"the crew is still working on {run_id}: not starting it twice")

        async with conn.transaction():
            # The claim: only one resumer wins (owner click + heartbeat at once → the second sees resumes+1).
            claimed = await one(conn, "update pitcrew.runs set resumes = resumes + 1, resumed_at = now() "
                                      "where run_id = %s and resumes = %s and status in ('running', 'paused') "
                                      "returning resumes", (run_id, run["resumes"]))
            if claimed is None:
                raise GateError(409, "not_resumable", f"{run_id} was just resumed by someone else")
            revoked = await revoke_run(conn, run_id)
            tokens = await issue_tokens(conn, settings.token_secret, run_id, max(run["left_s"], MIN_TOKEN_SECONDS))
            done = [r["step"] for r in await many(conn, "select step from pitcrew.steps where run_id = %s "
                                                        "order by step", (run_id,))]
            await write_audit(conn, trace_id=trace_id, action="resume_run", outcome="resumed", run_id=run_id,
                              agent=by, approver_id=owner,
                              payload={"resume": claimed["resumes"], "finished_steps": done, "tokens_revoked": revoked})
        try:
            async with httpx.AsyncClient(timeout=10) as crew:
                # the run's OWN trace id: the crew's spans continue the first try's story
                r = await crew.post(f"{settings.crew_url}/runs/{run_id}/start",
                                    json={"tokens": tokens, "trace_id": run["trace_id"]})
            if r.status_code != 202:
                raise RuntimeError(f"crew answered {r.status_code}: {r.text[:150]}")
        except (httpx.HTTPError, RuntimeError) as exc:
            reason = f"resume failed, crew did not start: {type(exc).__name__}: {exc}"[:300]
            async with conn.transaction():
                await revoke_run(conn, run_id)
                await conn.execute("update pitcrew.runs set status = 'failed', failure_reason = %s, "
                                   "finished_at = now() where run_id = %s", (reason, run_id))
            raise GateError(502, "upstream_failed", reason[:200])
    log.warning("run %s resumed by %s (resume %s); finished steps skipped: %s", run_id, by, claimed["resumes"], done)
    return {"run_id": run_id, "status": "running", "resume": claimed["resumes"], "finished_steps": done}


@router.post("/runs/{run_id}/resume")
async def resume_route(run_id: str, request: Request, owner: str = Depends(require_owner)) -> dict:
    """The owner's Resume button (and the eval's I4): start a lost run again where it stopped."""
    return await resume(request.app, run_id, request.state.trace_id, by="owner", owner=owner)


async def lost_runs(app, trace_id: str) -> dict:
    """Heartbeat chore. Real launch runs still 'running' that the crew doesn't have → resume once;
    lost again → failed + warning. Runs younger than 2 minutes are left alone (still starting up)."""
    settings = app.state.settings
    async with app.state.pool.connection() as conn:
        rows = await many(conn, "select run_id, resumes from pitcrew.runs where status in ('running', 'paused') "
                                "and kind = 'launch' and not test and started_on = %s "
                                "and started_at < now() - interval '2 minutes' "
                                "and started_at > now() - interval '2 hours' "   # past that its passes are dead: stale
                                "and coalesce(resumed_at, started_at) < now() - interval '2 minutes'", (where_am_i(),))
    resumed, failed = [], []
    for r in rows:
        if await crew_has(settings, r["run_id"]) is not False:     # working on it, or can't tell → leave it
            continue
        if r["resumes"] < AUTO_RESUMES:
            try:
                await resume(app, r["run_id"], trace_id, by="heartbeat")
                resumed.append(r["run_id"])
            except GateError as exc:
                log.error("heartbeat could not resume %s: %s", r["run_id"], exc)
            continue
        async with app.state.pool.connection() as conn:
            async with conn.transaction():
                await revoke_run(conn, r["run_id"])
                await conn.execute(
                    "update pitcrew.runs set status = 'failed', finished_at = now(), failure_reason = "
                    "'the crew lost this run again after it was resumed; closed by the heartbeat' "
                    "where run_id = %s and status in ('running', 'paused')", (r["run_id"],))
            await raise_alert(conn, "warning", "run_lost_twice",
                              f"Run {r['run_id']} was lost by the crew twice (crash or restart), so it is closed as failed. "
                              "Check the crew's log for the cause (fly logs -a pitcrew-crew-shr), then start a new launch "
                              "from the console.", trace_id)
        failed.append(r["run_id"])
    return {"runs_resumed": resumed, "runs_lost_twice": failed}

"""Storage maintenance: purge stored media, reclaim the disk space it held."""

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from kodzu_thon.web import auth
from kodzu_thon.web.maintenance import AUTO_PURGE_HOURS, PRIVATE_HISTORY_HOURS
from kodzu_thon.web.render import render
from kodzu_thon.web.routes.common import RepoDep
from kodzu_thon.web.security import CsrfDep, SessionDep, require_authed

# CsrfDep alone accepts any session, including the anonymous one /login hands to anyone and a
# half-finished TOTP login, so every state-changing route here also requires a full login.
router = APIRouter(dependencies=[Depends(require_authed)])

DEFAULT_HOURS = 24
MAX_HOURS = 87_600


def parse_hours(raw: str | None) -> int:
    """Blank or out-of-range is an error, never a silent fall-back to the default: a purge
    must not run with an age the user did not type."""
    try:
        hours = int((raw or "").strip())
    except ValueError:
        raise HTTPException(status_code=422, detail="hours must be an integer") from None
    if not 1 <= hours <= MAX_HOURS:
        raise HTTPException(status_code=422, detail=f"hours must be 1..{MAX_HOURS}")
    return hours


async def page(
    request: Request,
    session: dict,
    repo,
    *,
    hours: int = DEFAULT_HOURS,
    keep_deleted: bool = True,
    estimate: dict | None = None,
    estimated: bool = False,
    error: str | None = None,
    status: int = 200,
):
    maintenance = request.app.state.maintenance
    return render(
        request,
        "storage.html",
        status=status,
        session=session,
        stats=await repo.storage_stats(),
        rights=await repo.maintenance_rights(),
        job=maintenance.job,
        auto_purge_at=request.app.state.settings.auto_purge_at,
        auto_purge_hours=AUTO_PURGE_HOURS,
        private_history_hours=PRIVATE_HISTORY_HOURS,
        busy=maintenance.running,
        hours=hours,
        keep_deleted=keep_deleted,
        estimate=estimate,
        estimated=estimated,
        error=error,
    )


@router.get("/storage")
async def storage(request: Request, session: SessionDep, repo: RepoDep):
    return await page(request, session, repo)


@router.post("/storage/estimate")
async def estimate(
    request: Request,
    session: CsrfDep,
    repo: RepoDep,
    hours_raw: Annotated[str | None, Form(alias="hours")] = None,
    keep_deleted: Annotated[str | None, Form()] = None,
):
    hours = parse_hours(hours_raw)
    keep = keep_deleted == "1"
    cutoff = auth.utcnow() - timedelta(hours=hours)
    result = await repo.estimate_purge(cutoff, keep)
    return await page(
        request, session, repo, hours=hours, keep_deleted=keep, estimate=result, estimated=True
    )


@router.post("/storage/purge")
async def purge(
    request: Request,
    session: CsrfDep,
    repo: RepoDep,
    hours_raw: Annotated[str | None, Form(alias="hours")] = None,
    keep_deleted: Annotated[str | None, Form()] = None,
    confirm: Annotated[str | None, Form()] = None,
):
    hours = parse_hours(hours_raw)
    keep = keep_deleted == "1"
    if not (await repo.maintenance_rights())["can_purge"]:
        raise HTTPException(status_code=403)
    if confirm != "1":
        return await page(
            request,
            session,
            repo,
            hours=hours,
            keep_deleted=keep,
            error="Tick the confirmation box first.",
            status=422,
        )
    cutoff = auth.utcnow() - timedelta(hours=hours)
    if not request.app.state.maintenance.start_purge(repo, cutoff, keep):
        return await page(
            request,
            session,
            repo,
            hours=hours,
            keep_deleted=keep,
            error="Another maintenance job is running.",
            status=409,
        )
    return RedirectResponse("/storage", status_code=303)


@router.post("/storage/vacuum")
async def vacuum(
    request: Request,
    session: CsrfDep,
    repo: RepoDep,
    confirm: Annotated[str | None, Form()] = None,
):
    if not (await repo.maintenance_rights())["can_vacuum"]:
        raise HTTPException(status_code=403)
    if confirm != "1":
        return await page(
            request, session, repo, error="Tick the confirmation box first.", status=422
        )
    if not request.app.state.maintenance.start_vacuum(repo):
        return await page(
            request, session, repo, error="Another maintenance job is running.", status=409
        )
    return RedirectResponse("/storage", status_code=303)

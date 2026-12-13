"""Graph of chats and the people they share."""

from typing import Annotated

from fastapi import APIRouter, Query, Request

from kodzu_thon.web.graph import chat_options, focus, shared_members_graph
from kodzu_thon.web.render import render
from kodzu_thon.web.routes.common import RepoDep
from kodzu_thon.web.security import SessionDep
from kodzu_thon.web.textfmt import display_name

router = APIRouter()

# How long a request waits for the first computation before showing "being computed".
FIRST_LOAD_WAIT = 3.0
# Rows of the People table; choosing chats narrows it to the people one is after.
PEOPLE_LIMIT = 500


@router.get("/graph")
async def chats_graph(
    request: Request,
    session: SessionDep,
    repo: RepoDep,
    chat: Annotated[list[int] | None, Query(max_length=500)] = None,
    near: bool = False,
    min_chats: Annotated[int, Query(alias="min", ge=2, le=50)] = 2,
    nodots: bool = False,
):
    cache = request.app.state.shared_members
    members = await cache.get(repo, wait=FIRST_LOAD_WAIT)
    if members is None:
        return render(
            request, "graph.html", session=session, graph=None, error=cache.error, as_of=None
        )
    selected = set(chat or ())
    chats = {c["id"]: c["title"] for c in await repo.list_chats()}
    rows = [
        {
            "user_id": r["user_id"],
            "chat_id": r["chat_id"],
            "name": display_name(
                r["first_name"], r["last_name"], r["username"], fallback=f"user {r['user_id']}"
            ),
        }
        for r in members
        if r["chat_id"] in chats
    ]
    return render(
        request,
        "graph.html",
        session=session,
        graph=shared_members_graph(
            focus(rows, selected=selected, neighbours=near, min_chats=min_chats), chats
        ),
        options=chat_options(rows, chats),
        selected=selected,
        near=near,
        min_chats=min_chats,
        nodots=nodots,
        people_limit=PEOPLE_LIMIT,
        focused=bool(selected) or min_chats > 2,
        error=None,
        as_of=cache.loaded_at,
    )

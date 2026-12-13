"""Layout for the "chats and shared members" graph, drawn as inline SVG (no JavaScript).

A member of a chat is a user who has sent at least one recorded message there. Chats are
placed by a small force simulation in which chats sharing more members pull closer; the
people shared by one particular set of chats are then drawn as a cluster of dots at the
middle of those chats, with one line from the cluster to each of them. Everything is
deterministic: the same archive always draws the same picture.

With one chat chosen the picture is a star instead (`centre`): that chat in the middle and
the chats its members also wrote in on rings around it, the ones sharing most closest."""

import math
from collections import defaultdict
from itertools import combinations

WIDTH, HEIGHT = 1000, 680
PADDING = 80
MAX_DOTS = 400  # people drawn; the counts and the table always cover everyone
DOT_SPACING = 7.5
GOLDEN_ANGLE = math.pi * (3 - math.sqrt(5))
ITERATIONS = 300
# With this few people to draw, each is a named row of a small list instead of a bare dot.
NAMED_DOTS = 40
NAME_ROWS, NAME_ROW_HEIGHT, NAME_COLUMN_WIDTH = 10, 17, 150
NAME_LENGTH = 22
RING_STEP = 10  # the star's n-th ring holds n * RING_STEP chats


def _layout_chats(chat_ids: list[int], weights: dict[tuple[int, int], int]) -> dict[int, tuple]:
    """Fruchterman-Reingold in the unit square, then stretched to the padded canvas."""
    n = len(chat_ids)
    if n == 1:
        return {chat_ids[0]: (WIDTH / 2, HEIGHT / 2)}
    pos = {
        cid: [0.5 + 0.4 * math.cos(2 * math.pi * i / n), 0.5 + 0.4 * math.sin(2 * math.pi * i / n)]
        for i, cid in enumerate(chat_ids)
    }
    k = 1 / math.sqrt(n)
    top = math.log1p(max(weights.values(), default=1))
    for step in range(ITERATIONS):
        move = {cid: [0.0, 0.0] for cid in chat_ids}
        for a, b in combinations(chat_ids, 2):
            dx, dy = pos[a][0] - pos[b][0], pos[a][1] - pos[b][1]
            dist = math.hypot(dx, dy) or 1e-6
            force = k * k / dist  # every pair repels
            weight = weights.get((a, b))
            if weight:  # chats sharing members attract, more strongly the more they share
                force -= dist * dist / k * (0.3 + 0.7 * math.log1p(weight) / top)
            move[a][0] += dx / dist * force
            move[a][1] += dy / dist * force
            move[b][0] -= dx / dist * force
            move[b][1] -= dy / dist * force
        heat = 0.1 * (1 - step / ITERATIONS)
        for cid in chat_ids:
            mx = move[cid][0] + (0.5 - pos[cid][0]) * 0.05  # mild pull to the centre keeps
            my = move[cid][1] + (0.5 - pos[cid][1]) * 0.05  # unconnected groups on canvas
            length = math.hypot(mx, my) or 1e-6
            pos[cid][0] += mx / length * min(length, heat)
            pos[cid][1] += my / length * min(length, heat)
    xs, ys = [p[0] for p in pos.values()], [p[1] for p in pos.values()]
    span_x, span_y = (max(xs) - min(xs)) or 1, (max(ys) - min(ys)) or 1
    return {
        cid: (
            PADDING + (x - min(xs)) / span_x * (WIDTH - 2 * PADDING),
            PADDING + (y - min(ys)) / span_y * (HEIGHT - 2 * PADDING),
        )
        for cid, (x, y) in pos.items()
    }


def _layout_star(centre: int, others: list[int]) -> dict[int, tuple]:
    """`centre` in the middle, `others` (closest first) on rings around it."""
    pos = {centre: (WIDTH / 2, HEIGHT / 2)}
    rings, left = [], list(others)
    while left:
        size = RING_STEP * (len(rings) + 1)
        rings.append(left[:size])
        left = left[size:]
    reach_x, reach_y = WIDTH / 2 - PADDING, HEIGHT / 2 - PADDING
    for number, ring in enumerate(rings, start=1):
        # Half a step of headroom keeps the first ring clear of the centre's own label.
        share = (number + 0.5) / (len(rings) + 0.5)
        for i, cid in enumerate(ring):
            # Every other ring is turned half a step, so labels do not stack along a spoke.
            angle = 2 * math.pi * (i + 0.5 * (number % 2 == 0)) / len(ring)
            pos[cid] = (
                WIDTH / 2 + reach_x * share * math.cos(angle),
                HEIGHT / 2 + reach_y * share * math.sin(angle),
            )
    return pos


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _dot_offsets(count: int, named: bool) -> list[tuple[float, float]]:
    """Where a cluster's people go around its middle, as (dx, dy).

    Named: a list, NAME_ROWS to a column. Otherwise a sunflower spiral of bare dots."""
    if not named:
        return [
            (
                DOT_SPACING * math.sqrt(i) * math.cos(i * GOLDEN_ANGLE),
                DOT_SPACING * math.sqrt(i) * math.sin(i * GOLDEN_ANGLE),
            )
            for i in range(count)
        ]
    columns = math.ceil(count / NAME_ROWS)
    offsets = []
    for i in range(count):
        column, row = divmod(i, NAME_ROWS)
        in_column = min(NAME_ROWS, count - column * NAME_ROWS)
        offsets.append(
            (
                (column - (columns - 1) / 2) * NAME_COLUMN_WIDTH,
                (row - (in_column - 1) / 2) * NAME_ROW_HEIGHT,
            )
        )
    return offsets


def _user_chats(rows: list[dict]) -> dict[int, set[int]]:
    result: dict[int, set[int]] = defaultdict(set)
    for row in rows:
        result[row["user_id"]].add(row["chat_id"])
    return result


def chat_options(rows: list[dict], chats: dict[int, str]) -> list[dict]:
    """Every chat that shares somebody with another one, by title: the page's chat chooser.
    Built from the unfocused rows, so a chat stays choosable while it is not shown."""
    shared: dict[int, int] = defaultdict(int)
    for members_chats in _user_chats(rows).values():
        if len(members_chats) >= 2:
            for cid in members_chats:
                shared[cid] += 1
    options = [{"id": cid, "title": chats.get(cid) or str(cid), "shared": n} for cid, n in shared.items()]
    return sorted(options, key=lambda o: (o["title"].casefold(), o["id"]))


def focus(
    rows: list[dict], *, selected: set[int] | None = None, neighbours: bool = False, min_chats: int = 2
) -> list[dict]:
    """Narrows the memberships to what the viewer wants to look at.

    `selected`: only these chats are shown; with `neighbours` their members bring along every
    other chat they wrote in, so one chosen chat shows where its people also are. `min_chats`:
    a person stays only if at least that many of the shown chats are theirs."""
    user_chats = _user_chats(rows)
    if selected:
        if neighbours:
            user_chats = {u: c for u, c in user_chats.items() if c & selected}
        else:
            user_chats = {u: c & selected for u, c in user_chats.items()}
    need = max(2, min_chats)
    return [
        row
        for row in rows
        if row["chat_id"] in user_chats.get(row["user_id"], ())
        and len(user_chats[row["user_id"]]) >= need
    ]


def shared_members_graph(rows: list[dict], chats: dict[int, str], centre: int | None = None) -> dict:
    """`rows`: one {user_id, chat_id, name} per (person, chat they wrote in), only for people
    seen in two or more chats (Repository.shared_members). `chats`: id -> title.

    `centre`: draw a star around this chat (the rows are then its members', see `focus`);
    every other chat's number becomes how many people it shares with the centre."""
    user_chats: dict[int, set[int]] = defaultdict(set)
    names: dict[int, str] = {}
    for row in rows:
        user_chats[row["user_id"]].add(row["chat_id"])
        names[row["user_id"]] = row["name"]
    user_chats = {u: c for u, c in user_chats.items() if len(c) >= 2}

    weights: dict[tuple[int, int], int] = defaultdict(int)
    shared_per_chat: dict[int, int] = defaultdict(int)
    for members_chats in user_chats.values():
        for cid in members_chats:
            shared_per_chat[cid] += 1
        for pair in combinations(sorted(members_chats), 2):
            weights[pair] += 1
    chat_ids = sorted(shared_per_chat)
    title = {cid: chats.get(cid) or str(cid) for cid in chat_ids}
    if centre not in shared_per_chat:
        centre = None

    def with_centre(cid: int) -> int:
        return weights[(min(cid, centre), max(cid, centre))]

    if centre is not None:
        others = sorted((c for c in chat_ids if c != centre), key=lambda c: (-with_centre(c), c))
        pos = _layout_star(centre, others)
    else:
        pos = _layout_chats(chat_ids, weights) if chat_ids else {}
    named = min(len(user_chats), MAX_DOTS) <= NAMED_DOTS

    # People sharing exactly the same set of chats form one cluster. Most-connected first,
    # so when the archive has more people than MAX_DOTS the ones left out are the least so.
    groups: dict[frozenset, list[int]] = defaultdict(list)
    for user_id in sorted(user_chats, key=lambda u: (-len(user_chats[u]), u)):
        groups[frozenset(user_chats[user_id])].append(user_id)
    clusters, dots, budget = [], [], MAX_DOTS
    for members_chats, members in groups.items():
        cx = sum(pos[c][0] for c in members_chats) / len(members_chats)
        cy = sum(pos[c][1] for c in members_chats) / len(members_chats)
        chat_names = ", ".join(sorted(title[c] for c in members_chats))
        clusters.append(
            {
                "lines": [
                    {"x1": round(cx, 1), "y1": round(cy, 1), "x2": round(pos[c][0], 1),
                     "y2": round(pos[c][1], 1)}
                    for c in sorted(members_chats)
                ],
                "width": round(1 + math.log2(len(members)), 1),
                "label": f"{len(members)} shared by {chat_names}",
            }
        )
        drawn = members[: max(budget, 0)]
        for user_id, (dx, dy) in zip(drawn, _dot_offsets(len(drawn), named), strict=True):
            dots.append(
                {
                    "user_id": user_id,
                    "x": round(cx + dx, 1),
                    "y": round(cy + dy, 1),
                    "name": _short(names[user_id], NAME_LENGTH),
                    "label": f"{names[user_id]}: {chat_names}",
                }
            )
        budget -= len(members)

    def shown(cid: int) -> int:
        return shared_per_chat[cid] if centre is None or cid == centre else with_centre(cid)

    def hint(cid: int) -> str:
        if centre is None or cid == centre:
            return f"{title[cid]}: {shared_per_chat[cid]} members also in other chats"
        return f"{title[cid]}: {with_centre(cid)} members shared with {title[centre]}"

    biggest = max((shown(cid) for cid in chat_ids), default=1)
    return {
        "width": WIDTH,
        "height": HEIGHT,
        "centre": None if centre is None else {"id": centre, "title": title[centre]},
        "named": named,
        "chats": [
            {
                "id": cid,
                "title": title[cid],
                "short_title": _short(title[cid], 24),
                "x": round(pos[cid][0], 1),
                "y": round(pos[cid][1], 1),
                "r": round(9 + 13 * math.sqrt(shown(cid) / biggest), 1),
                "shared": shown(cid),
                "hint": hint(cid),
            }
            for cid in chat_ids
        ],
        "clusters": clusters,
        "dots": dots,
        "people": len(user_chats),
        "people_drawn": len(dots),
        "members": [
            {
                "user_id": user_id,
                "name": names[user_id],
                "chats": sorted(
                    ({"id": c, "title": title[c]} for c in user_chats[user_id]),
                    key=lambda c: (c["title"].casefold(), c["id"]),
                ),
            }
            for user_id in sorted(
                user_chats, key=lambda u: (-len(user_chats[u]), names[u].casefold(), u)
            )
        ],
        "pairs": [
            {"a": a, "a_title": title[a], "b": b, "b_title": title[b], "shared": n}
            for (a, b), n in sorted(weights.items(), key=lambda item: (-item[1], item[0]))
        ],
    }

from itertools import pairwise

from kodzu_thon.web.graph import (
    HEIGHT,
    MAX_DOTS,
    NAMED_DOTS,
    WIDTH,
    chat_options,
    focus,
    shared_members_graph,
)


def rows(*memberships):
    return [
        {"user_id": user, "chat_id": chat, "name": f"U{user}"}
        for user, chats in memberships
        for chat in chats
    ]


CHATS = {-1: "Alpha", -2: "Beta", -3: None, -4: "Unrelated"}


def test_counts_pairs_and_per_chat_shared_members():
    graph = shared_members_graph(
        rows((1, [-1, -2]), (2, [-1, -2]), (3, [-1, -2, -3]), (4, [-1])), CHATS
    )
    assert graph["people"] == 3 and graph["people_drawn"] == 3  # user 4 is in one chat only
    assert {c["id"]: c["shared"] for c in graph["chats"]} == {-1: 3, -2: 3, -3: 1}
    assert [(p["a"], p["b"], p["shared"]) for p in graph["pairs"]] == [
        (-2, -1, 3),
        (-3, -2, 1),
        (-3, -1, 1),
    ]
    assert graph["pairs"][1]["a_title"] == "-3"  # an untitled chat falls back to its id
    labels = {c["label"] for c in graph["clusters"]}
    assert labels == {"2 shared by Alpha, Beta", "1 shared by -3, Alpha, Beta"}
    assert {d["label"] for d in graph["dots"]} >= {"U1: Alpha, Beta", "U3: -3, Alpha, Beta"}


def test_layout_is_deterministic_and_inside_the_canvas():
    data = rows(*[(u, [-1, -2] if u % 2 else [-2, -3, -4]) for u in range(1, 60)])
    first, second = shared_members_graph(data, CHATS), shared_members_graph(data, CHATS)
    assert first == second
    for chat in first["chats"]:
        assert chat["r"] < chat["x"] < WIDTH - chat["r"]
        assert chat["r"] < chat["y"] < HEIGHT - chat["r"]
    assert len({(c["x"], c["y"]) for c in first["chats"]}) == 4
    assert len({(d["x"], d["y"]) for d in first["dots"]}) == len(first["dots"])


def test_dots_are_capped_but_counts_cover_everyone():
    data = rows(*[(u, [-1, -2]) for u in range(1, MAX_DOTS + 51)], (9999, [-1, -2, -3]))
    graph = shared_members_graph(data, CHATS)
    assert graph["people"] == MAX_DOTS + 51 and graph["people_drawn"] == MAX_DOTS
    assert graph["dots"][0]["user_id"] == 9999  # the most connected person is drawn first
    assert graph["pairs"][0]["shared"] == MAX_DOTS + 51


def test_empty_and_single_pair():
    empty = shared_members_graph([], CHATS)
    assert empty["chats"] == [] and empty["dots"] == [] and empty["pairs"] == []
    one = shared_members_graph(rows((1, [-1, -2])), CHATS)
    assert len(one["chats"]) == 2 and one["chats"][0]["x"] != one["chats"][1]["x"]


def memberships(data):
    result = {}
    for row in data:
        result.setdefault(row["user_id"], set()).add(row["chat_id"])
    return result


FOCUS_ROWS = rows((1, [-1, -2]), (2, [-1, -2, -3]), (3, [-3, -4]), (4, [-2, -3, -4]))


def test_members_list_names_everyone_most_connected_first():
    graph = shared_members_graph(rows((1, [-1, -2]), (2, [-1, -2]), (3, [-2, -1, -3])), CHATS)
    assert [m["user_id"] for m in graph["members"]] == [3, 1, 2]
    assert graph["members"][0]["name"] == "U3"
    assert graph["members"][0]["chats"] == [
        {"id": -3, "title": "-3"},
        {"id": -1, "title": "Alpha"},
        {"id": -2, "title": "Beta"},
    ]


def test_chat_options_cover_every_shared_chat_by_title():
    options = chat_options(rows((1, [-1, -2]), (2, [-2, -3]), (3, [-4])), CHATS)
    assert options == [
        {"id": -3, "title": "-3", "shared": 1},
        {"id": -1, "title": "Alpha", "shared": 1},
        {"id": -2, "title": "Beta", "shared": 2},
    ]


def test_focus_without_a_choice_keeps_everything():
    assert focus(FOCUS_ROWS) == FOCUS_ROWS
    assert focus(FOCUS_ROWS, selected=set()) == FOCUS_ROWS


def test_focus_on_chosen_chats_keeps_only_people_shared_between_them():
    kept = memberships(focus(FOCUS_ROWS, selected={-1, -2}))
    assert kept == {1: {-1, -2}, 2: {-1, -2}}  # user 4 is in only one of the two
    assert focus(FOCUS_ROWS, selected={-1}) == []  # one chat alone shares nobody


def test_focus_with_neighbours_brings_the_members_other_chats():
    kept = memberships(focus(FOCUS_ROWS, selected={-1}, neighbours=True))
    assert kept == {1: {-1, -2}, 2: {-1, -2, -3}}  # users 3 and 4 never wrote in -1


def test_focus_min_chats_drops_the_less_connected():
    assert memberships(focus(FOCUS_ROWS, min_chats=3)) == {2: {-1, -2, -3}, 4: {-2, -3, -4}}
    assert focus(FOCUS_ROWS, min_chats=1) == FOCUS_ROWS  # never below two
    assert memberships(focus(FOCUS_ROWS, selected={-2, -3, -4}, min_chats=3)) == {4: {-2, -3, -4}}


def test_few_people_are_named_in_a_list_and_many_are_bare_dots():
    few = shared_members_graph(rows(*[(u, [-1, -2]) for u in range(1, 6)]), CHATS)
    assert few["named"] and [d["name"] for d in few["dots"]] == ["U1", "U2", "U3", "U4", "U5"]
    assert len({d["x"] for d in few["dots"]}) == 1  # one column,
    ys = [d["y"] for d in few["dots"]]
    assert all(b - a >= 12 for a, b in pairwise(ys))  # rows far enough apart to read
    many = shared_members_graph(rows(*[(u, [-1, -2]) for u in range(1, NAMED_DOTS + 2)]), CHATS)
    assert not many["named"] and many["dots"][0]["name"] == "U1"
    long = shared_members_graph(rows((1, [-1, -2])), CHATS)
    long_name = shared_members_graph(
        [dict(r, name="A very long name that will not fit") for r in rows((1, [-1, -2]))], CHATS
    )
    assert long["dots"][0]["name"] == "U1" and long_name["dots"][0]["name"].endswith("…")
    assert long_name["dots"][0]["label"].startswith("A very long name that will not fit:")


def test_centre_draws_a_star_and_counts_what_each_chat_shares_with_it():
    data = rows((1, [-1, -2]), (2, [-1, -2, -3]), (3, [-1, -3, -4]), (4, [-1, -2]))
    graph = shared_members_graph(data, CHATS, centre=-1)
    assert graph["centre"] == {"id": -1, "title": "Alpha"}
    by_id = {c["id"]: c for c in graph["chats"]}
    assert (by_id[-1]["x"], by_id[-1]["y"]) == (WIDTH / 2, HEIGHT / 2)
    assert {cid: c["shared"] for cid, c in by_id.items()} == {-1: 4, -2: 3, -3: 2, -4: 1}
    assert by_id[-2]["hint"] == "Beta: 3 members shared with Alpha"
    assert by_id[-1]["hint"] == "Alpha: 4 members also in other chats"
    assert len({(c["x"], c["y"]) for c in graph["chats"]}) == 4
    for chat in graph["chats"]:
        assert 0 < chat["x"] < WIDTH and 0 < chat["y"] < HEIGHT
    assert graph == shared_members_graph(data, CHATS, centre=-1)


def test_star_with_many_chats_stays_on_the_canvas_without_overlaps():
    chats = {-i: f"C{i}" for i in range(1, 90)}
    data = rows(*[(u, [-1, -(u + 1)]) for u in range(1, 89)])
    graph = shared_members_graph(data, chats, centre=-1)
    assert len(graph["chats"]) == 89
    assert len({(c["x"], c["y"]) for c in graph["chats"]}) == 89
    for chat in graph["chats"]:
        assert 0 < chat["x"] < WIDTH and 0 < chat["y"] < HEIGHT


def test_unknown_centre_falls_back_to_the_usual_layout():
    data = rows((1, [-1, -2]), (2, [-1, -2]))
    assert shared_members_graph(data, CHATS, centre=-99) == shared_members_graph(data, CHATS)
    assert shared_members_graph(data, CHATS)["centre"] is None

"""Purely synthetic, deterministic Mahjong fixtures for Queyan tests.

Never references personal paths or private records. All game states are built
from scratch via RiichiEnv with deterministic walls.
"""
import os
import shutil
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def find_node():
    """Locate node executable from PATH or NODE_EXE env var (no hardcoded user paths)."""
    env_node = os.environ.get("NODE_EXE")
    if env_node and Path(env_node).is_file():
        return env_node
    return shutil.which("node")


def build_custom_deck(
    tehais,
    oya=0,
    live_draws=None,
    dora_markers=None,
    ura_markers=None,
    rinshan=None,
):
    """Build a valid 136-tile permutation of range(136) matching exact deal & wall slots.

    Slot layout matching handlab.masked_wall / RiichiEnv:
      - 0..51:   4-4-4-1 deal order starting at `oya`
      - 52..121: live wall draws in order
      - 131, 129, 127, 125, 123: dora indicators
      - 130, 128, 126, 124, 122: ura indicators
      - 135, 134, 133, 132: rinshan replacement draws
    """
    from core import tile
    from handlab import pop_order

    pool = defaultdict(list)
    for tid in range(136):
        pool[tile(tid)].append(tid)

    # Assign exact tile IDs to each starting hand and sort ascending (matching RiichiEnv's start_kyoku.tehais).
    hand_tids = []
    for h in tehais:
        tids = []
        for t in h:
            if not pool[t]:
                raise ValueError(f"Tile exhausted while building starting hand: {t}")
            tids.append(pool[t].pop(0))
        hand_tids.append(sorted(tids))

    deck = pop_order(hand_tids, oya) + [None] * 84
    if dora_markers is None:
        dora_markers = ["1m"]

    def _take(slot_idx, t_str):
        if not pool[t_str]:
            raise ValueError(f"Tile exhausted while placing {t_str} at slot {slot_idx}")
        deck[slot_idx] = pool[t_str].pop(0)

    for idx, dm in enumerate(dora_markers):
        _take(131 - idx * 2, dm)
    for idx, um in enumerate(ura_markers or []):
        _take(130 - idx * 2, um)
    for idx, rt in enumerate(rinshan or []):
        _take(135 - idx, rt)
    for idx, lt in enumerate(live_draws or []):
        if 52 + idx >= 122:
            break
        _take(52 + idx, lt)

    spare = [tid for rest in pool.values() for tid in rest]
    out = [spare.pop() if tid is None else tid for tid in deck]
    assert sorted(out) == list(range(136))
    return out


def run_scripted_hand(
    deck,
    chooser,
    oya=0,
    round_wind=0,
    scores=None,
    honba=0,
    kyotaku=0,
    rule="tenhou",
    seat=0,
    names=None,
    hand_no=0,
    with_models=False,
):
    """Drive RiichiEnv(YON_IKKYOKU) with `chooser(env, actor, opts, step_no) -> key`.

    Returns dict with keys: events (kyoku slice), deck, frames, result, env.
    """
    from core import (
        GameRule,
        GameType,
        RiichiEnv,
        fmtRound,
        legal,
        tile,
        visible,
    )
    from handlab import blocked, public_end

    if scores is None:
        scores = [25000, 25000, 25000, 25000]
    if names is None:
        names = ["自家", "Miai A", "Miai B", "Miai C"]

    grule = GameRule.default_mjsoul() if rule == "mjsoul" else GameRule.default_tenhou()
    e = RiichiEnv(game_mode=GameType.YON_IKKYOKU, rule=grule, seed=1)
    e.reset(
        oya=oya,
        wall=deck,
        round_wind=round_wind,
        scores=scores,
        honba=honba,
        kyotaku=kyotaku,
    )

    rel = lambda i: (i - seat) % 4 if i in range(4) else i
    rot = lambda xs: list(xs[seat:]) + list(xs[:seat])

    def ev_rel(a):
        if a is None:
            return None
        r = dict(a)
        for k in ("actor", "target", "oya"):
            if k in r:
                r[k] = rel(r[k])
        for k in ("scores", "deltas", "tehais", "tenpais"):
            if isinstance(r.get(k), list) and len(r[k]) == 4:
                r[k] = rot(r[k])
        return r

    head = e.mjai_log[1]
    history = [{"type": "start_game", "names": list(names)}] + e.mjai_log[1:]
    frames = []
    step_no = 0

    while not e.done() and step_no < 400:
        step_no += 1
        active_opts = {i: legal(e, i) for i in e.active_players}
        actionable = seat in active_opts and not (
            len(active_opts[seat]) == 1 and "none" in active_opts[seat]
        )

        prev_view = None
        if actionable:
            rs, ms, last = visible(history)
            cards = sorted(e.hands[seat])
            drawn = e.drawn_tile is not None and e.drawn_tile in cards
            if drawn:
                cards.remove(e.drawn_tile)
                cards.append(e.drawn_tile)
            draw_seat = next(
                (
                    rel(a["actor"]) if a["type"] == "tsumo" else -1
                    for a in reversed(history)
                    if a["type"]
                    in ("tsumo", "chi", "pon", "dahai", "kakan", "ankan", "daiminkan")
                ),
                -1,
            )
            prev_view = dict(
                handNo=hand_no,
                round=fmtRound(head),
                dealer=rel(head["oya"]),
                scores=rot(e.scores()),
                honba=head["honba"],
                sticks=e.riichi_sticks,
                reach=rot(e.riichi_declared),
                drawn=drawn,
                drawSeat=draw_seat,
                cards=list(map(tile, cards)),
                sizes=rot(list(map(len, e.hands))),
                rivers=rot(rs),
                melds=[[ev_rel(a) for a in row] for row in rot(ms)],
                last=rel(last),
                left=len(e.wall) - 14,
                dora=list(map(tile, e.dora_indicators)),
                turn=sum(a["type"] == "dahai" and a["actor"] == seat for a in history) + 1,
                active=rel(e.current_player),
                options={k: ev_rel(v[0]) for k, v in active_opts[seat].items()},
                incoming=(
                    ev_rel(history[-1])
                    if history[-1]["type"] in ("dahai", "ankan", "kakan")
                    else None
                ),
            )

        action = {}
        follow = None
        chosen = {}
        for i, opts in active_opts.items():
            k = chooser(e, i, opts, step_no)
            if k not in opts:
                raise AssertionError(f"Chooser picked illegal {k!r} not in {list(opts)}")
            chosen[i] = k
            _, acts = opts[k]
            action[i] = acts[0]
            if len(acts) == 2:
                follow = {i: acts[1]}

        n_before = len(e.mjai_log)
        e.step(action)
        if follow is not None:
            e.step(follow)
        evs = e.mjai_log[n_before:]

        if actionable:
            k = chosen[seat]
            a_ev = active_opts[seat][k][0]
            interrupted = a_ev["type"] in ("pon", "chi", "daiminkan", "hora") and not any(
                x.get("actor") == seat and x["type"] == a_ev["type"] for x in evs
            )
            if k == "none":
                if any(x.get("reason") in ("three_rons", "sanchaho") for x in evs):
                    interrupted = True
                order = {"hora": 3, "daiminkan": 2, "pon": 2, "chi": 1}
                claim = max([order.get(v["type"], 0) for v in evs] + [0])
                if claim and any(
                    order.get(x[0]["type"], 0) < claim
                    for k2, x in active_opts[seat].items()
                    if k2 != "none"
                ):
                    interrupted = True
            blk = blocked(evs, seat, k) if interrupted else None
            frame = dict(
                seq=len(frames) + 1,
                view=prev_view,
                chosen=k,
                at=len(history),
                skip=interrupted,
                blocked=blk,
                inputSource="manual",
            )
            if with_models and not interrupted:
                opt_keys = list(prev_view["options"].keys())
                models = {}
                for b_idx, b in enumerate("ABC"):
                    m_map = {}
                    for oi, ok in enumerate(opt_keys):
                        w = 1.0 if ok == k else max(0.05, 0.5 / (oi + 1))
                        rel_pt = 0.0 if ok == k else -0.5 * (oi + 1) - 0.1 * b_idx
                        m_map[ok] = [w, rel_pt, 10.0 + rel_pt]
                    models[b] = m_map
                frame["models"] = models
            frames.append(frame)

        start_next = next(
            (idx for idx, a in enumerate(evs) if a["type"] == "start_kyoku"), len(evs)
        )
        history += evs[:start_next]

    assert e.done(), "Scripted hand did not finish"
    canon_h = [x for x in e.mjai_log[1:] if x.get("type") != "end_game"]
    if canon_h[-1]["type"] != "end_kyoku":
        canon_h.append({"type": "end_kyoku"})

    detail = {
        i: dict(han=w.han, fu=w.fu, yaku=[x.name for x in w.yaku_list()])
        for i, w in e.win_results.items()
    }
    info = [
        {**a, **detail.get(a.get("actor"), {})}
        for a in canon_h
        if a["type"] in ("hora", "ryukyoku")
    ]
    res = dict(
        round=fmtRound(head),
        honba=head["honba"],
        before=rot(head["scores"]),
        scores=rot(e.scores()),
        ranks=rot(e.ranks()),
        events=[ev_rel(a) for a in info],
        handNo=hand_no,
    )
    public_end(res, [{"type": "start_game"}] + canon_h, seat, e)
    return dict(events=canon_h, deck=deck, frames=frames, result=res, env=e)


def default_tsumogiri_chooser(env, actor, opts, step_no):
    """Simple deterministic chooser: win if possible, else pass, else tsumogiri."""
    if "hora" in opts:
        return "hora"
    if "none" in opts:
        return "none"
    for k in opts:
        if k.startswith("dahai:") and k.endswith(":1"):
            return k
    return next(iter(opts))


def make_archived_record(
    record_id="a1b2c3d4e5f6",
    seat=0,
    rule="tenhou",
    origin="queyan",
    with_models=True,
    title=None,
    bots="ABC",
    with_riichi_win=True,
):
    """Build a valid, vault.validate()-passing synthetic archived match record."""
    if with_riichi_win:
        # Seat 0 starts tenpai with red 5m, riichis on turn 1, wins by tsumo on turn 2.
        tehais = [
            ["1m", "2m", "3m", "4m", "5mr", "6m", "2p", "3p", "4p", "6s", "7s", "8s", "E"],
            ["1p", "9p", "1s", "9s", "1m", "9m", "S", "W", "N", "P", "F", "C", "2s"],
            ["2p", "8p", "3s", "7s", "3m", "7m", "S", "W", "N", "P", "F", "C", "4s"],
            ["3p", "7p", "4s", "6s", "4m", "6m", "S", "W", "N", "P", "F", "C", "5pr"],
        ]
        # Draws: seat0 draws 9p (cuts 9p with riichi -> waits on E),
        # seats 1,2,3 draw & cut safe tiles, seat0 draws E -> tsumo!
        live_draws = ["9p", "2m", "3p", "4p", "E"]
        deck = build_custom_deck(
            tehais,
            oya=0,
            live_draws=live_draws,
            dora_markers=["1m"],
            ura_markers=["2m"],
        )

        def chooser(env, actor, opts, step_no):
            if "hora" in opts:
                return "hora"
            if actor == 0 and "reach_dahai:9p:1" in opts:
                return "reach_dahai:9p:1"
            if "none" in opts:
                return "none"
            for k in opts:
                if k.startswith("dahai:") and k.endswith(":1"):
                    return k
            return next(iter(opts))
    else:
        tehais = [
            ["1m", "2m", "3m", "4m", "5m", "6m", "2p", "3p", "4p", "6s", "7s", "8s", "5sr"],
            ["1p", "9p", "1s", "9s", "1m", "9m", "E", "S", "W", "N", "P", "F", "C"],
            ["2p", "8p", "3s", "7s", "2m", "8m", "E", "S", "W", "N", "P", "F", "C"],
            ["3p", "7p", "4s", "6s", "3m", "7m", "E", "S", "W", "N", "P", "F", "C"],
        ]
        deck = build_custom_deck(tehais, oya=0, live_draws=["5sr"])
        chooser = default_tsumogiri_chooser

    names = ["自家", "Miai A", "Miai B", "Miai C"]
    hand = run_scripted_hand(
        deck,
        chooser,
        oya=0,
        round_wind=0,
        scores=[25000, 25000, 25000, 25000],
        rule=rule,
        seat=seat,
        names=names,
        hand_no=0,
        with_models=with_models,
    )
    events = [{"type": "start_game", "names": names}] + hand["events"] + [{"type": "end_game"}]
    rec = dict(
        id=record_id,
        seat=seat,
        origin=origin,
        rule=rule,
        bots=bots,
        decks={"0": hand["deck"]},
        frames=hand["frames"],
        results=[hand["result"]],
        events=events,
        errors=[],
        at=1700000000,
    )
    if title is not None:
        rec["title"] = title
    return rec

"""Queyan local MCP server (JSON-RPC 2.0 over stdio, stdlib-only).

Strictly read-only on Queyan records and study folders: safe to run alongside
an open Queyan desktop or browser session without contending for .queyan.lock.

Tools:
  - list_records
  - list_marked_decisions
  - inspect_decision
  - mutate_and_eval
  - create_custom_position
"""
import argparse
import json
import os
import re
import sys
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

APP = Path(__file__).resolve().parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "queyan-mcp", "version": "1.0.0"}

ALL_TILES = [
    f"{n}{s}" for s in "mps" for n in range(1, 10)
] + ["E", "S", "W", "N", "P", "F", "C"]
RED_TILES = {"5mr", "5pr", "5sr"}
VALID_TILES = set(ALL_TILES) | RED_TILES

_EVAL_POOL = ThreadPoolExecutor(max_workers=3)
_RECORDS_DIR = None


def resolve_records_dir(explicit=None):
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("DOJO_SAVE")
    if env:
        return Path(env).expanduser().resolve()
    rhythm = APP.parent / "Rhythm" / "records"
    if rhythm.is_dir():
        return rhythm.resolve()
    local = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Queyan" / "records"
    return local.resolve()


def _base(t):
    return t[:-1] if t.endswith("r") else t


def _norm_tile(t):
    if not isinstance(t, str):
        raise ValueError(f"Invalid tile: {t!r}")
    s = t.strip()
    m = re.fullmatch(r"0([mps])", s)
    if m:
        s = f"5{m.group(1)}r"
    elif re.fullmatch(r"[1-7]z", s):
        s = "ESWNPFC"[int(s[0]) - 1]
    if s not in VALID_TILES:
        raise ValueError(f"Unknown tile notation: {t!r}")
    return s


def _archive_dirs(folder):
    dirs = [("records", folder)]
    if folder.parent.name == "Rhythm":
        for name in ("Flow", "Live"):
            d = folder.parent.parent / name / "records"
            if d.is_dir():
                dirs.append((name, d))
    return dirs


def _find_record(folder, match_id):
    if not isinstance(match_id, str) or not re.fullmatch(r"[0-9a-f]{12}", match_id):
        raise ValueError("match_id must be a 12-char lowercase hex string")
    for _, d in _archive_dirs(folder):
        f = d / f"{match_id}.json"
        if f.is_file() and not f.is_symlink():
            return f
    raise ValueError(f"Record not found: {match_id}")


def _read_study(folder):
    study_dir = folder / "study"
    if not study_dir.is_dir():
        return {}
    entries = {}
    for f in study_dir.glob("*.json"):
        try:
            packet = json.loads(f.read_text("utf8"))
        except Exception:
            continue
        for k, v in packet.get("changes", {}).items():
            entries.setdefault(k, []).append(
                (packet.get("clock", 0), f.stem, v, packet.get("parents", {}).get(k, []))
            )
    data = {}
    for k, values in entries.items():
        dead = {p for _, _, _, ps in values for p in ps}
        tips = sorted(a for a in values if a[1] not in dead)
        if not tips:
            continue
        if k.startswith("notes:"):
            data[k] = "\n\n—— 另一端的笔记 ——\n\n".join(
                dict.fromkeys(a[2] for a in tips if a[2])
            )
        else:
            data[k] = tips[-1][2]
    return data


def _format_miai_dist(raw_map, legal_keys=None):
    if not raw_map or "error" in raw_map:
        return raw_map
    keys = [k for k in (legal_keys or raw_map.keys()) if k in raw_map]
    total = sum(raw_map[k][0] for k in keys)
    if total <= 0:
        return {}
    best_pt = max(raw_map[k][2] if len(raw_map[k]) > 2 else raw_map[k][1] for k in keys)
    rows = []
    for k in sorted(keys, key=lambda x: -raw_map[x][0]):
        w, rel_pt = raw_map[k][0], raw_map[k][1]
        abs_pt = raw_map[k][2] if len(raw_map[k]) > 2 else rel_pt
        rows.append(
            {
                "action": k,
                "prob": round(w / total, 6),
                "pt_diff": round(abs_pt - best_pt, 3),
                "pt": round(abs_pt, 3),
            }
        )
    return rows


def _format_pxr_dist(row):
    if not row:
        return []
    return [
        {"action": k, "prob": round(p, 6)}
        for k, p in sorted(row.items(), key=lambda x: -x[1])
    ]


def _eval_tracks(history, seat, options, tracks="ABCP", drawn=None):
    from core import Reader

    tracks = "".join(b for b in "ABCP" if b in (tracks or "ABCP").upper()) or "ABC"
    out = {}
    legal_keys = set(options.keys()) if options else None

    def run_miai(b):
        r = Reader(seat, b)
        try:
            d = r.run(history, True)
            return _format_miai_dist(d, legal_keys)
        except Exception as exc:
            return {"error": str(exc)[:160]}
        finally:
            r.close()

    futs = {b: _EVAL_POOL.submit(run_miai, b) for b in tracks if b in "ABC"}
    for b, fut in futs.items():
        out[f"Miai {b}"] = fut.result()

    if "P" in tracks:
        from pxr_review import CONFIG, run_batch

        if not CONFIG.is_file():
            out["PxR"] = {"state": "off", "reason": "PxR not installed"}
        else:
            try:
                view = {
                    "handNo": 0,
                    "drawn": drawn is not None,
                    "cards": [drawn] if drawn else [],
                    "options": options,
                }
                raw = {
                    "seat": seat,
                    "events": history,
                    "frames": [{"view": view, "at": len(history)}],
                }
                row = run_batch([raw])[0][0]
                out["PxR"] = _format_pxr_dist(row)
            except Exception as exc:
                out["PxR"] = {"error": str(exc)[:220]}
    return out


def tool_list_records(args):
    folder = _RECORDS_DIR
    limit = max(1, min(200, int(args.get("limit", 20))))
    study = _read_study(folder)
    seen = set()
    rows = []
    for source, d in _archive_dirs(folder):
        if not d.is_dir():
            continue
        for f in d.glob("????????????.json"):
            mid = f.stem
            if mid in seen or not re.fullmatch(r"[0-9a-f]{12}", mid) or f.is_symlink():
                continue
            seen.add(mid)
            try:
                data = json.loads(f.read_text("utf8"))
                end = (data.get("results") or [{}])[-1]
                prefix = mid + "-"
                stars = sum(1 for k, v in study.items() if v and k.startswith("star:" + prefix))
                todos = sum(1 for k, v in study.items() if v and k.startswith("todo:" + prefix))
                marks = sum(1 for k, v in study.items() if v and k.startswith("mark:" + prefix))
                notes = sum(1 for k, v in study.items() if v and k.startswith("notes:" + prefix))
                rows.append(
                    {
                        "id": mid,
                        "source": source,
                        "at": data.get("at") or int(f.stat().st_mtime),
                        "rank": (end.get("ranks") or [None])[0],
                        "score": (end.get("scores") or [None])[0],
                        "bots": data.get("bots", "ABC"),
                        "hands": len(data.get("results") or []),
                        "frames": len(data.get("frames") or []),
                        "marked": stars + todos + marks,
                        "notes": notes,
                    }
                )
            except Exception:
                continue
    rows.sort(key=lambda r: r["at"], reverse=True)
    return {"records_dir": str(folder), "total": len(rows), "items": rows[:limit]}


def tool_list_marked_decisions(args):
    folder = _RECORDS_DIR
    only_id = args.get("match_id")
    include_notes = bool(args.get("include_notes", True))
    study = _read_study(folder)
    grouped = {}
    for k, v in study.items():
        if not v:
            continue
        kind, _, ref = k.partition(":")
        mid, _, idx_s = ref.partition("-")
        if not idx_s.isdigit():
            continue
        if only_id and mid != only_id:
            continue
        if kind == "notes" and not include_notes:
            continue
        item = grouped.setdefault((mid, int(idx_s)), {"match_id": mid, "index": int(idx_s), "flags": [], "note": ""})
        if kind == "notes":
            item["note"] = v
        else:
            item["flags"].append(kind)

    out = []
    cache = {}
    for (mid, idx), item in sorted(grouped.items()):
        if mid not in cache:
            try:
                cache[mid] = json.loads(_find_record(folder, mid).read_text("utf8"))
            except Exception:
                cache[mid] = None
        raw = cache[mid]
        if raw:
            frames = raw.get("frames") or []
            # Note: star/todo/notes key uses frame index; mark key may use seq before review migration.
            f = frames[idx] if 0 <= idx < len(frames) else next((x for x in frames if x.get("seq") == idx), None)
            if f:
                v = f["view"]
                item.update(
                    {
                        "frame_index": frames.index(f),
                        "round": v.get("round"),
                        "honba": v.get("honba"),
                        "turn": v.get("turn"),
                        "chosen": f.get("chosen"),
                        "scores": v.get("scores"),
                    }
                )
        out.append(item)
    return {"count": len(out), "items": out}


def tool_inspect_decision(args):
    folder = _RECORDS_DIR
    mid = args["match_id"]
    idx = int(args["frame_index"])
    tracks = args.get("tracks", "ABCP")
    include_open = bool(args.get("include_open_hands", False))

    raw = json.loads(_find_record(folder, mid).read_text("utf8"))
    frames = raw.get("frames") or []
    if not (0 <= idx < len(frames)):
        raise ValueError(f"frame_index {idx} out of range (0..{len(frames)-1})")
    f = frames[idx]
    v = f["view"]
    seat = raw.get("seat", 0)

    from handlab import sections, waiting_rows
    from pxr_review import location

    h = sections(raw["events"])[v["handNo"]]
    waits = waiting_rows(f, h, seat)
    models = {}
    for b in "ABC":
        if b in tracks and b in (f.get("models") or {}):
            models[f"Miai {b}"] = _format_miai_dist(f["models"][b], set(v["options"]))
    if "P" in tracks:
        pfile = location(folder, raw)
        if pfile.is_file():
            try:
                prows = json.loads(pfile.read_text("utf8"))
                models["PxR"] = _format_pxr_dist(prows[idx])
            except Exception:
                pass
        if "PxR" not in models:
            history = [{"type": "start_game", "names": raw["events"][0].get("names", [])}] + h[: f["at"] - 1]
            models["PxR"] = _eval_tracks(
                history, seat, v["options"], "P", drawn=v["cards"][-1] if v.get("drawn") else None
            ).get("PxR")

    study = _read_study(folder)
    ref = f"{mid}-{idx}"
    res = {
        "match_id": mid,
        "frame_index": idx,
        "seat": seat,
        "round": v["round"],
        "honba": v["honba"],
        "sticks": v["sticks"],
        "dealer_rel": v["dealer"],
        "turn": v["turn"],
        "left": v["left"],
        "scores": v["scores"],
        "reach": v["reach"],
        "dora_indicators": v["dora"],
        "hand": v["cards"],
        "drawn": v["cards"][-1] if v.get("drawn") else None,
        "melds": v["melds"],
        "rivers": v["rivers"],
        "incoming": v.get("incoming"),
        "chosen": f.get("chosen"),
        "input_source": f.get("inputSource"),
        "options": list(v["options"].keys()),
        "waits": waits,
        "models": models,
        "note": study.get("notes:" + ref, ""),
        "starred": bool(study.get("star:" + ref)),
        "todo": bool(study.get("todo:" + ref)),
    }
    if include_open:
        from handlab import build_wall, frameinfo

        deck, known = build_wall(h, (raw.get("decks") or {}).get(str(v["handNo"])))
        copy_f = json.loads(json.dumps(f))
        frameinfo(h, [copy_f], known, seat)
        res["open_hands"] = copy_f.get("peek", {}).get("hands")
    return res


def tool_mutate_and_eval(args):
    folder = _RECORDS_DIR
    mid = args["match_id"]
    idx = int(args["frame_index"])
    score_overrides = args.get("score_overrides")
    replace_draw = args.get("replace_draw")
    force_call = args.get("force_call")
    tracks = args.get("tracks", "ABCP")

    from core import key, legal, tile as tile_str
    from handlab import position, sections

    raw = json.loads(_find_record(folder, mid).read_text("utf8"))
    f = raw["frames"][idx]
    v = f["view"]
    seat = raw.get("seat", 0)
    h = sections(raw["events"])[v["handNo"]]
    e, _, _, _, _ = position(raw, idx)

    if force_call:
        opts = legal(e, seat)
        if force_call not in opts:
            raise ValueError(f"Illegal force_call {force_call!r}; legal={list(opts)}")
        e.step({i: legal(e, i)[force_call if i == seat else "none"][1][0] for i in e.active_players})
        history = list(e.mjai_log)
        new_opts = legal(e, seat)
        rel_opts = {k: ev for k, (ev, _) in new_opts.items()}
        for ev in rel_opts.values():
            for fld in ("actor", "target"):
                if fld in ev:
                    ev[fld] = (ev[fld] - seat) % 4
        evals = _eval_tracks(history, seat, rel_opts, tracks, drawn=None)
        return {
            "mutation": {"force_call": force_call},
            "hand": sorted(map(tile_str, e.hands[seat])),
            "options": list(rel_opts.keys()),
            "models": evals,
        }

    history = [{"type": "start_game", "names": raw["events"][0].get("names", ["自家", "Miai A", "Miai B", "Miai C"])}] + json.loads(
        json.dumps(h[: f["at"] - 1])
    )
    options = json.loads(json.dumps(v["options"]))
    drawn = v["cards"][-1] if v.get("drawn") else None
    hand = list(v["cards"])

    if score_overrides is not None:
        if not isinstance(score_overrides, list) or len(score_overrides) != 4:
            raise ValueError("score_overrides must be a list of 4 viewer-relative integers")
        abs_scores = [0] * 4
        for rel_i, val in enumerate(score_overrides):
            abs_scores[(seat + rel_i) % 4] = int(val)
        history[1]["scores"] = abs_scores

    if replace_draw is not None:
        new_t = _norm_tile(replace_draw)
        if not v.get("drawn") or history[-1].get("type") != "tsumo" or history[-1].get("actor") != seat:
            raise ValueError("replace_draw requires a decision right after viewer's own tsumo")
        old_t = history[-1]["pai"]
        history[-1]["pai"] = new_t
        hand[-1] = new_t
        drawn = new_t
        # Rebuild discard legal options cleanly for the replaced draw.
        new_options = {}
        standing = hand[:-1]
        for t in dict.fromkeys(standing):
            new_options[f"dahai:{t}:0"] = {"type": "dahai", "actor": 0, "pai": t, "tsumogiri": False}
        new_options[f"dahai:{new_t}:1"] = {"type": "dahai", "actor": 0, "pai": new_t, "tsumogiri": True}
        # Preserve any non-discard options only if not tied to old tile
        for k, ev in options.items():
            if not k.startswith(("dahai:", "reach_dahai:")):
                new_options[k] = ev
        options = new_options

    evals = _eval_tracks(history, seat, options, tracks, drawn=drawn)
    return {
        "mutation": {"score_overrides": score_overrides, "replace_draw": replace_draw},
        "hand": hand,
        "drawn": drawn,
        "options": list(options.keys()),
        "models": evals,
    }


def tool_create_custom_position(args):
    """Synthesize a valid seat-visible MJAI state from structured JSON and evaluate it."""
    from handlab import shape

    raw_hand = args.get("hand")
    if not isinstance(raw_hand, list) or not raw_hand:
        raise ValueError("hand must be a non-empty list of tile strings")
    hand = [_norm_tile(t) for t in raw_hand]

    round_wind = str(args.get("round_wind", "E")).upper()
    if round_wind not in ("E", "S", "W", "N"):
        raise ValueError("round_wind must be E, S, W, or N")
    kyoku = int(args.get("kyoku", 1))
    if kyoku not in (1, 2, 3, 4):
        raise ValueError("kyoku must be 1..4")
    honba = int(args.get("honba", 0))
    kyotaku = int(args.get("kyotaku", 0))
    seat = int(args.get("seat", 0))
    if seat not in (0, 1, 2, 3):
        raise ValueError("seat must be 0..3")
    dealer_rel = int(args.get("dealer", 0)) % 4
    oya = (seat + dealer_rel) % 4

    scores_rel = args.get("scores", [25000, 25000, 25000, 25000])
    if len(scores_rel) != 4:
        raise ValueError("scores must have 4 integers")
    abs_scores = [0] * 4
    for rel_i, val in enumerate(scores_rel):
        abs_scores[(seat + rel_i) % 4] = int(val)

    dora_markers = [_norm_tile(t) for t in (args.get("dora_markers") or [args.get("dora_marker", "1m")])]
    discards_rel = args.get("discards") or [[], [], [], []]
    melds_rel = args.get("melds") or [[], [], [], []]
    riichi_rel = args.get("riichi") or [False, False, False, False]
    incoming = args.get("incoming")
    drawn = _norm_tile(args["drawn"]) if args.get("drawn") else None
    tracks = args.get("tracks", "ABCP")

    own_melds = melds_rel[0]
    expected_wait = 13 - 3 * len(own_melds)
    if incoming:
        if len(hand) != expected_wait:
            raise ValueError(f"With incoming tile and {len(own_melds)} melds, hand must have {expected_wait} tiles")
        drawn = None
    else:
        if drawn is not None:
            if len(hand) == expected_wait:
                hand = hand + [drawn]
            elif len(hand) != expected_wait + 1 or hand[-1] != drawn:
                raise ValueError(f"hand length {len(hand)} does not match drawn tile and {len(own_melds)} melds")
        else:
            if len(hand) != expected_wait + 1:
                raise ValueError(f"For a discard decision with {len(own_melds)} melds, hand must have {expected_wait + 1} tiles")
            drawn = hand[-1]

    # Validate global tile counts (<=4 per base tile, <=1 per red five).
    all_visible = list(hand) + list(dora_markers)
    for row in discards_rel:
        for item in row:
            t = item["pai"] if isinstance(item, dict) else str(item).rstrip("*")
            all_visible.append(_norm_tile(t))
    for row in melds_rel:
        for m in row:
            for c in m.get("consumed", []):
                all_visible.append(_norm_tile(c))
            if m.get("pai"):
                all_visible.append(_norm_tile(m["pai"]))
    if incoming:
        all_visible.append(_norm_tile(incoming["pai"]))

    base_counts = Counter(_base(t) for t in all_visible)
    over = {k: v for k, v in base_counts.items() if v > 4}
    if over:
        raise ValueError(f"Tile count exceeds 4: {over}")
    red_counts = Counter(t for t in all_visible if t in RED_TILES)
    over_red = {k: v for k, v in red_counts.items() if v > 1}
    if over_red:
        raise ValueError(f"Duplicate red five: {over_red}")

    # Build initial 13-tile hand for seat: standing + own discards + own meld consumed tiles
    # Keep a minimal clean synthetic MJAI prefix matching seat-visible state.
    own_discards = []
    for item in discards_rel[0]:
        if isinstance(item, dict):
            own_discards.append((_norm_tile(item["pai"]), bool(item.get("riichi")), bool(item.get("tsumogiri"))))
        else:
            s = str(item)
            own_discards.append((_norm_tile(s.rstrip("*")), s.endswith("*"), False))

    standing = hand[:-1] if drawn else list(hand)
    init_own = list(standing)
    for m in own_melds:
        init_own.extend(_norm_tile(c) for c in m.get("consumed", []))
    # If own_melds present, pad/trim via tsumos during the synthetic replay
    start_hand = init_own[:13]
    extra_draws = init_own[13:]

    tehais = [["?"] * 13 for _ in range(4)]
    tehais[seat] = start_hand

    history = [
        {"type": "start_game", "names": ["自家", "Miai A", "Miai B", "Miai C"]},
        {
            "type": "start_kyoku",
            "bakaze": round_wind,
            "dora_marker": dora_markers[0],
            "kyoku": kyoku,
            "honba": honba,
            "kyotaku": kyotaku,
            "oya": oya,
            "scores": abs_scores,
            "tehais": tehais,
        },
    ]
    for dm in dora_markers[1:]:
        history.append({"type": "dora", "dora_marker": dm})

    # Replay discards round-robin across seats starting from dealer.
    parsed_rivers = []
    for rel_s in range(4):
        row = []
        for item in discards_rel[rel_s]:
            if isinstance(item, dict):
                row.append((_norm_tile(item["pai"]), bool(item.get("riichi")), bool(item.get("tsumogiri"))))
            else:
                s = str(item)
                row.append((_norm_tile(s.rstrip("*")), s.endswith("*"), False))
        parsed_rivers.append(row)

    max_len = max((len(r) for r in parsed_rivers), default=0)
    riichi_done = [False] * 4
    # Emit melds cleanly before final turn
    for rel_s in range(4):
        abs_s = (seat + rel_s) % 4
        for m in melds_rel[rel_s]:
            mtype = m["type"]
            target_abs = (abs_s + int(m.get("from", 3))) % 4 if mtype != "ankan" else abs_s
            ev = {"type": mtype, "actor": abs_s, "consumed": [_norm_tile(c) for c in m.get("consumed", [])]}
            if mtype != "ankan":
                ev["target"] = target_abs
                ev["pai"] = _norm_tile(m["pai"])
            history.append(ev)

    for turn_i in range(max_len):
        for offset in range(4):
            abs_s = (oya + offset) % 4
            rel_s = (abs_s - seat) % 4
            if turn_i >= len(parsed_rivers[rel_s]):
                continue
            pai, is_ri, is_ts = parsed_rivers[rel_s][turn_i]
            draw_pai = (extra_draws.pop(0) if extra_draws else pai) if rel_s == 0 else "?"
            history.append({"type": "tsumo", "actor": abs_s, "pai": draw_pai})
            if is_ri and not riichi_done[rel_s]:
                history.append({"type": "reach", "actor": abs_s})
            history.append({"type": "dahai", "actor": abs_s, "pai": pai, "tsumogiri": is_ts})
            if is_ri and not riichi_done[rel_s]:
                history.append({"type": "reach_accepted", "actor": abs_s})
                riichi_done[rel_s] = True

    # Ensure any declared riichi flag without '*' marker is still reflected
    for rel_s in range(4):
        if riichi_rel[rel_s] and not riichi_done[rel_s]:
            abs_s = (seat + rel_s) % 4
            history.append({"type": "reach", "actor": abs_s})
            history.append({"type": "dahai", "actor": abs_s, "pai": "1m", "tsumogiri": True})
            history.append({"type": "reach_accepted", "actor": abs_s})

    options = {}
    if incoming:
        from_rel = int(incoming.get("from", 3)) % 4
        inc_pai = _norm_tile(incoming["pai"])
        inc_abs = (seat + from_rel) % 4
        history.append({"type": "tsumo", "actor": inc_abs, "pai": "?"})
        history.append({"type": "dahai", "actor": inc_abs, "pai": inc_pai, "tsumogiri": bool(incoming.get("tsumogiri", False))})
        options["none"] = {"type": "none", "actor": 0}
        # Pon candidates
        matching = [t for t in standing if _base(t) == _base(inc_pai)]
        if len(matching) >= 2:
            combos = set()
            for i in range(len(matching)):
                for j in range(i + 1, len(matching)):
                    pair = tuple(sorted([matching[i], matching[j]]))
                    combos.add(pair)
            for pair in sorted(combos):
                options[f"pon:{','.join(pair)}"] = {"type": "pon", "actor": 0, "target": from_rel, "pai": inc_pai, "consumed": list(pair)}
        # Chi candidates from kamicha (from_rel == 3)
        if from_rel == 3 and len(inc_pai) >= 2 and inc_pai[1] in "mps":
            suit = inc_pai[1]
            num = int(inc_pai[0])
            by_num = {}
            for t in standing:
                if len(t) >= 2 and t[1] == suit:
                    by_num.setdefault(int(t[0]), []).append(t)
            for a, b in [(num - 2, num - 1), (num - 1, num + 1), (num + 1, num + 2)]:
                if a in by_num and b in by_num:
                    combos = set()
                    for ta in by_num[a]:
                        for tb in by_num[b]:
                            combos.add(tuple(sorted([ta, tb])))
                    for pair in sorted(combos):
                        options[f"chi:{','.join(pair)}"] = {"type": "chi", "actor": 0, "target": 3, "pai": inc_pai, "consumed": list(pair)}
    else:
        history.append({"type": "tsumo", "actor": seat, "pai": drawn})
        for t in dict.fromkeys(standing):
            options[f"dahai:{t}:0"] = {"type": "dahai", "actor": 0, "pai": t, "tsumogiri": False}
        options[f"dahai:{drawn}:1"] = {"type": "dahai", "actor": 0, "pai": drawn, "tsumogiri": True}
        # Check menzen riichi discards
        if not own_melds and not riichi_rel[0] and scores_rel[0] >= 1000:
            for t in dict.fromkeys(hand):
                after = list(hand)
                after.remove(t)
                if shape(after, []):
                    ts = t == drawn and standing.count(t) == 0
                    options[f"reach_dahai:{t}:{int(ts)}"] = {"type": "reach_dahai", "actor": 0, "pai": t, "tsumogiri": ts}

    # Compute waits per candidate discard
    waits_by_cut = {}
    if not incoming:
        for t in dict.fromkeys(hand):
            after = list(hand)
            after.remove(t)
            ws = shape(after, own_melds)
            if ws:
                waits_by_cut[t] = ws
    else:
        ws = shape(standing, own_melds)
        if ws:
            waits_by_cut["standing"] = ws

    evals = _eval_tracks(history, seat, options, tracks, drawn=drawn)
    return {
        "hand": hand,
        "drawn": drawn,
        "incoming": incoming,
        "options": list(options.keys()),
        "waits": waits_by_cut,
        "models": evals,
    }


TOOLS = [
    {
        "name": "list_records",
        "description": "List completed Queyan hanchan match records sorted newest-first, including placement, final score, opponent preset, and mark/note counts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 20, "description": "Maximum records to return (1-200)."}
            },
        },
    },
    {
        "name": "list_marked_decisions",
        "description": "List user-marked (starred, todo, flagged, or noted) decisions from Queyan's study folder (read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "match_id": {"type": "string", "description": "Optional 12-char match ID filter."},
                "include_notes": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "inspect_decision",
        "description": "Inspect a specific decision frame from a saved match: exact visible hand, rivers, melds, dora, scores, legal options, waits, and Miai A/B/C + PxR evaluations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "match_id": {"type": "string"},
                "frame_index": {"type": "integer"},
                "tracks": {"type": "string", "default": "ABCP", "description": "Subset of ABCP."},
                "include_open_hands": {"type": "boolean", "default": False},
            },
            "required": ["match_id", "frame_index"],
        },
    },
    {
        "name": "mutate_and_eval",
        "description": "Run counterfactual evaluation from a saved decision: override scores, replace the drawn tile, or force a chi/pon call and re-evaluate with Miai A/B/C and PxR.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "match_id": {"type": "string"},
                "frame_index": {"type": "integer"},
                "score_overrides": {"type": "array", "items": {"type": "integer"}, "description": "4 viewer-relative scores."},
                "replace_draw": {"type": "string", "description": "Replacement drawn tile, e.g. '5sr', '4s', 'P'."},
                "force_call": {"type": "string", "description": "Legal call key, e.g. 'pon:4m,4m' or 'chi:6p,7p'."},
                "tracks": {"type": "string", "default": "ABCP"},
            },
            "required": ["match_id", "frame_index"],
        },
    },
    {
        "name": "create_custom_position",
        "description": "Construct a synthetic riichi mahjong position from structured JSON (hand, scores, dora, rivers, melds, riichi, or incoming call tile) and evaluate it immediately with Miai A/B/C and PxR.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "hand": {"type": "array", "items": {"type": "string"}, "description": "Tile list like ['1m','2m','3m','5mr',...] (supports 0m/5mr and 1z..7z/ESWNPFC)."},
                "drawn": {"type": "string", "description": "Optional explicit drawn tile."},
                "round_wind": {"type": "string", "default": "E"},
                "kyoku": {"type": "integer", "default": 1},
                "honba": {"type": "integer", "default": 0},
                "kyotaku": {"type": "integer", "default": 0},
                "seat": {"type": "integer", "default": 0},
                "dealer": {"type": "integer", "default": 0, "description": "Viewer-relative dealer (0=self,1=right,2=across,3=left)."},
                "scores": {"type": "array", "items": {"type": "integer"}, "description": "4 viewer-relative scores."},
                "dora_markers": {"type": "array", "items": {"type": "string"}},
                "discards": {"type": "array", "description": "4 viewer-relative discard lists; suffix '*' marks riichi declaration."},
                "melds": {"type": "array", "description": "4 viewer-relative meld lists."},
                "riichi": {"type": "array", "items": {"type": "boolean"}},
                "incoming": {"type": "object", "description": "{from: 1|2|3, pai: '8p'} for call response evaluation."},
                "tracks": {"type": "string", "default": "ABCP"},
            },
            "required": ["hand"],
        },
    },
]

HANDLERS = {
    "list_records": tool_list_records,
    "list_marked_decisions": tool_list_marked_decisions,
    "inspect_decision": tool_inspect_decision,
    "mutate_and_eval": tool_mutate_and_eval,
    "create_custom_position": tool_create_custom_position,
}


def handle_request(req):
    method = req.get("method")
    rid = req.get("id")
    if method == "notifications/initialized":
        return None
    if method == "initialize":
        ver = (req.get("params") or {}).get("protocolVersion") or PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": ver,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = req.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        if name not in HANDLERS:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32601, "message": f"Unknown tool: {name}"},
            }
        try:
            payload = HANDLERS[name](args)
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            }
    if rid is None:
        return None
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Unsupported method: {method}"}}


def main():
    global _RECORDS_DIR
    ap = argparse.ArgumentParser(description="Queyan local stdio MCP server")
    ap.add_argument("--records", type=str, default=None, help="Path to Queyan records directory")
    args = ap.parse_args()
    _RECORDS_DIR = resolve_records_dir(args.records)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        resp = handle_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()

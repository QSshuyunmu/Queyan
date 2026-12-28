"""Queyan local MCP server (JSON-RPC 2.0 over stdio, stdlib-only).

Strictly read-only on Queyan records and study folders: safe to run alongside
an open Queyan desktop or browser session without contending for .queyan.lock.

Protocol:
  - MCP 2024-11-05 and 2025-03-26 compatible
  - Auto-detects newline-delimited JSON (NDJSON) and Content-Length framing
  - Redirects Python stdout -> stderr inside main() so library prints can never
    corrupt the JSON-RPC stdio stream

Tools:
  - list_records
  - list_marked_decisions
  - inspect_decision
  - mutate_and_eval
  - create_custom_position
  - get_career_stats
  - find_decisions
  - batch_mutate_and_eval
  - export_tenhou6
"""
import argparse
import copy
import json
import math
import os
import re
import sys
import threading
import traceback
import urllib.parse
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "1")

APP = Path(__file__).resolve().parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "queyan-mcp", "version": "2.0.0"}

ALL_TILES = [
    f"{n}{s}" for s in "mps" for n in range(1, 10)
] + ["E", "S", "W", "N", "P", "F", "C"]
BASE_TO_34 = {t: i for i, t in enumerate(ALL_TILES)}
RED_TILES = {"5mr", "5pr", "5sr"}
VALID_TILES = set(ALL_TILES) | RED_TILES
SEAT_LABELS = ("self", "right", "across", "left")
WINDS = ("E", "S", "W", "N")
WIND_NAMES_ZH = {"E": "东", "S": "南", "W": "西", "N": "北"}
ROUND_NUM_ZH = ("一", "二", "三", "四")

READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

_EVAL_POOL = ThreadPoolExecutor(max_workers=3)
_RECORDS_DIR = None
_CACHE_LOCK = threading.RLock()
_RECORD_INDEX = None
_LIST_META_CACHE = OrderedDict()  # (folder_str, resolved_file_str) -> (mtime_ns, size, players, pxr_path_str)
_ANALYTICS_CACHE = OrderedDict()  # (folder_str, resolved_file_str) -> (rec_mtime, rec_size, pxr_path_str, pxr_mtime, pxr_size, summary)
_STUDY_CACHE = OrderedDict()      # study_dir_str -> (dir_sig, data_dict)
_MAX_CACHE_ENTRIES = 512
_MAX_STUDY_CACHE_ENTRIES = 16


def _get_record_index():
    global _RECORD_INDEX
    with _CACHE_LOCK:
        if _RECORD_INDEX is None:
            from vault import RecordIndex

            # Strictly read-only on records/ — never write .record_index.json from MCP!
            try:
                _RECORD_INDEX = RecordIndex(persist=False)
            except TypeError:
                _RECORD_INDEX = RecordIndex()
        return _RECORD_INDEX


def _clear_caches():
    """Clear all in-memory metadata/analytics/study caches (mainly for tests)."""
    with _CACHE_LOCK:
        if _RECORD_INDEX is not None:
            _RECORD_INDEX.invalidate()
        _LIST_META_CACHE.clear()
        _ANALYTICS_CACHE.clear()
        _STUDY_CACHE.clear()


def _lru_put(cache, key, value, max_size):
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > max_size:
        cache.popitem(last=False)


def _stat_sig(path_str):
    if not path_str:
        return (0, -1)
    try:
        st = os.stat(path_str)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (0, -1)


def _prune_deleted_cache_entries(present_files_by_dir):
    if not present_files_by_dir:
        return
    with _CACHE_LOCK:
        stale_meta = [
            k for k in _LIST_META_CACHE
            if os.path.dirname(k[1]) in present_files_by_dir and k[1] not in present_files_by_dir[os.path.dirname(k[1])]
        ]
        for k in stale_meta:
            _LIST_META_CACHE.pop(k, None)
        stale_ana = [
            k for k in _ANALYTICS_CACHE
            if os.path.dirname(k[1]) in present_files_by_dir and k[1] not in present_files_by_dir[os.path.dirname(k[1])]
        ]
        for k in stale_ana:
            _ANALYTICS_CACHE.pop(k, None)


def _get_list_meta(folder, file_path, st=None, raw=None):
    """Return cached (players, pxr_path_str) validated by record file (mtime_ns, size)."""
    folder_str = str(folder.resolve())
    resolved_str = str(file_path.resolve())
    cache_key = (folder_str, resolved_str)
    if st is None:
        st = file_path.stat()
    rec_sig = (st.st_mtime_ns, st.st_size)
    with _CACHE_LOCK:
        cached = _LIST_META_CACHE.get(cache_key)
        if cached is not None and cached[0] == rec_sig[0] and cached[1] == rec_sig[1]:
            _LIST_META_CACHE.move_to_end(cache_key)
            return cached[2], cached[3]

    if raw is None:
        raw = _read_record_json(file_path)
    players = _viewer_players(raw)
    pxr_path_str = ""
    try:
        from pxr_review import location

        pxr_path_str = str(location(folder, raw))
    except Exception:
        pxr_path_str = ""

    with _CACHE_LOCK:
        _lru_put(_LIST_META_CACHE, cache_key, (rec_sig[0], rec_sig[1], players, pxr_path_str), _MAX_CACHE_ENTRIES)
    return players, pxr_path_str


def resolve_records_dir(explicit=None):
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("DOJO_SAVE")
    if env:
        return Path(env).expanduser().resolve()
    local = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Queyan" / "records"
    return local.resolve()


def _archive_dirs(folder):
    dirs = [("records", folder)]
    extra = os.environ.get("DOJO_EXTRA_RECORDS", "")
    if extra:
        for raw_p in extra.split(os.pathsep):
            raw_p = raw_p.strip()
            if not raw_p:
                continue
            p = Path(raw_p).expanduser().resolve()
            if p.is_dir() and all(p != existing for _, existing in dirs):
                dirs.append((p.name or "extra", p))
    return dirs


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


def _norm_tracks(tracks, default="ABCP"):
    raw = default if tracks is None else str(tracks)
    out = "".join(b for b in "ABCP" if b in raw.upper())
    return out or "ABC"


def _dora_from_indicator(ind):
    b = _base(_norm_tile(ind))
    if len(b) == 2 and b[1] in "mps":
        n = int(b[0])
        return f"{1 if n == 9 else n + 1}{b[1]}"
    if b in ("E", "S", "W", "N"):
        return "SWNE"["ESWN".index(b)]
    if b in ("P", "F", "C"):
        return "FCP"["PFC".index(b)]
    raise ValueError(f"Invalid dora indicator: {ind!r}")


def _fmt_round_zh(bakaze, kyoku):
    return WIND_NAMES_ZH[bakaze] + ROUND_NUM_ZH[kyoku - 1] + "局"


def _count_dora(cards, own_melds, dora_tiles):
    all_tiles = list(cards)
    for m in own_melds or []:
        all_tiles.extend(m.get("consumed") or [])
        if m.get("pai"):
            all_tiles.append(m["pai"])
        if m.get("added"):
            all_tiles.append(m["added"])
    dora_counter = Counter(dora_tiles)
    regular = sum(dora_counter[_base(t)] for t in all_tiles)
    aka = sum(1 for t in all_tiles if t in RED_TILES)
    return {"regular": regular, "aka": aka, "total": regular + aka}


def _find_record(folder, match_id):
    if not isinstance(match_id, str) or not re.fullmatch(r"[0-9a-f]{12}", match_id):
        raise ValueError("match_id must be a 12-char lowercase hex string")
    for _, d in _archive_dirs(folder):
        f = d / f"{match_id}.json"
        if f.is_file() and not f.is_symlink():
            return f
    raise ValueError(f"Record not found: {match_id}")


def _iter_record_files(folder):
    seen = set()
    for source, d in _archive_dirs(folder):
        if not d.is_dir():
            continue
        for f in d.glob("????????????.json"):
            mid = f.stem
            if mid in seen or not re.fullmatch(r"[0-9a-f]{12}", mid) or f.is_symlink():
                continue
            seen.add(mid)
            yield source, mid, f


def _read_record_json(path):
    return json.loads(path.read_text("utf8"))


def _record_origin(raw):
    return str(raw.get("origin") or "queyan")


def _record_rule(raw):
    return str(raw.get("rule") or "tenhou")


def _viewer_players(raw):
    seat = int(raw.get("seat", 0))
    events = raw.get("events") or []
    names = list((events[0].get("names") if events else None) or ["自家", "Miai A", "Miai B", "Miai C"])
    while len(names) < 4:
        names.append(f"Player {len(names) + 1}")
    return [names[(seat + i) % 4] for i in range(4)]


def _read_study(folder):
    study_dir = folder / "study"
    if not study_dir.is_dir():
        return {}
    dir_key = str(study_dir.resolve())
    files = []
    try:
        with os.scandir(study_dir) as it:
            for de in it:
                if not de.name.endswith(".json"):
                    continue
                try:
                    if de.is_symlink() or not de.is_file(follow_symlinks=False):
                        continue
                    st = de.stat(follow_symlinks=False)
                except OSError:
                    continue
                files.append((de.name, st.st_mtime_ns, st.st_size, Path(de.path)))
    except OSError:
        return {}

    files.sort(key=lambda x: x[0])
    dir_sig = tuple((name, mt, sz) for name, mt, sz, _ in files)
    with _CACHE_LOCK:
        cached = _STUDY_CACHE.get(dir_key)
        if cached is not None and cached[0] == dir_sig:
            _STUDY_CACHE.move_to_end(dir_key)
            return cached[1]

    entries = {}
    for _, _, _, f in files:
        try:
            packet = json.loads(f.read_text("utf8"))
        except Exception:
            continue
        if not isinstance(packet, dict):
            continue
        changes = packet.get("changes")
        if not isinstance(changes, dict):
            continue
        parents_map = packet.get("parents")
        if not isinstance(parents_map, dict):
            parents_map = {}
        clock = packet.get("clock", 0)
        if type(clock) is not int:
            clock = 0
        for k, v in changes.items():
            if not isinstance(k, str):
                continue
            raw_ps = parents_map.get(k, [])
            ps = [p for p in raw_ps if isinstance(p, str)] if isinstance(raw_ps, list) else []
            entries.setdefault(k, []).append((clock, f.stem, v, ps))
    data = {}
    for k, values in entries.items():
        dead = {p for _, _, _, ps in values for p in ps}
        tips = sorted((a for a in values if a[1] not in dead), key=lambda a: (a[0], a[1]))
        if not tips:
            continue
        if k.startswith("notes:"):
            note_parts = [a[2] for a in tips if isinstance(a[2], str) and a[2]]
            if note_parts:
                data[k] = "\n\n—— 另一端的笔记 ——\n\n".join(dict.fromkeys(note_parts))
        else:
            val = tips[-1][2]
            if isinstance(val, (bool, int, float, str)) or val is None:
                data[k] = val

    with _CACHE_LOCK:
        _lru_put(_STUDY_CACHE, dir_key, (dir_sig, data), _MAX_STUDY_CACHE_ENTRIES)
    return data


def _load_pxr_rows(folder, raw):
    try:
        from pxr_review import location

        pfile = location(folder, raw)
        if pfile.is_file():
            rows = json.loads(pfile.read_text("utf8"))
            if isinstance(rows, list) and len(rows) == len(raw.get("frames") or []):
                return rows
    except Exception:
        pass
    return None


def _to_136_ids(tiles):
    counts = Counter()
    ids = []
    for t in tiles:
        b = _base(t)
        idx = BASE_TO_34[b]
        c = counts[idx]
        if c >= 4:
            raise ValueError(f"Tile count exceeds 4 for {b}")
        ids.append(idx * 4 + c)
        counts[idx] = c + 1
    return ids


def _calc_shanten_ukeire_standing(cards, seen_counts, own_river_bases):
    """Compute shanten and ukeire for a standing hand (len % 3 == 1)."""
    import riichienv

    ids = _to_136_ids(cards)
    sh = int(riichienv.calculate_shanten(ids))
    hand_c = Counter(_base(t) for t in cards)
    accepts = []
    total = 0
    for idx, tile_s in enumerate(ALL_TILES):
        if hand_c[tile_s] >= 4:
            continue
        rem = max(0, 4 - seen_counts.get(tile_s, 0))
        if rem <= 0 and sh > 0:
            continue
        cand = ids + [idx * 4 + hand_c[tile_s]]
        if riichienv.calculate_shanten(cand) < sh:
            accepts.append([tile_s, rem])
            total += rem
    out = {
        "shanten": sh,
        "ukeire_total": total,
        "accepting_tiles": accepts,
    }
    if sh == 0:
        out["is_furiten"] = any(tile_s in own_river_bases for tile_s, _ in accepts)
    return out


def _calc_hand_analysis(cards, own_melds, seen_counts, own_river_bases, options=None):
    """Return shanten, ukeire per candidate discard (or standing), and furiten status."""
    import riichienv

    if len(cards) % 3 == 1:
        info = _calc_shanten_ukeire_standing(cards, seen_counts, own_river_bases)
        return {
            "decision_type": "call_or_response",
            "shanten": info["shanten"],
            "standing_ukeire_total": info["ukeire_total"],
            "standing_accepting_tiles": info["accepting_tiles"],
            "is_furiten": info.get("is_furiten", False),
            "by_discard": [],
        }

    if len(cards) % 3 != 2:
        return {"decision_type": "other", "shanten": None, "by_discard": []}

    ids_full = _to_136_ids(cards)
    cur_shanten = int(riichienv.calculate_shanten(ids_full))
    # Determine legal discards to evaluate
    if options:
        cuts = list(
            dict.fromkeys(
                ev["pai"]
                for ev in options.values()
                if ev.get("type") in ("dahai", "reach_dahai") and "pai" in ev
            )
        )
    else:
        cuts = list(dict.fromkeys(cards))

    rows = []
    for cut in cuts:
        if cut not in cards:
            continue
        after = list(cards)
        after.remove(cut)
        info = _calc_shanten_ukeire_standing(after, seen_counts, own_river_bases)
        row = {
            "cut": cut,
            "shanten_after": info["shanten"],
            "ukeire_total": info["ukeire_total"],
            "accepting_tiles": info["accepting_tiles"],
        }
        if info["shanten"] == 0:
            self_cut_furiten = _base(cut) in {t for t, _ in info["accepting_tiles"]}
            row["is_furiten"] = bool(info.get("is_furiten") or self_cut_furiten)
        rows.append(row)

    rows.sort(key=lambda r: (r["shanten_after"], -r["ukeire_total"], r["cut"]))
    best_sh = rows[0]["shanten_after"] if rows else cur_shanten
    return {
        "decision_type": "discard",
        "shanten": cur_shanten if cur_shanten < 0 else best_sh,
        "tsumo_agari_shape": cur_shanten == -1,
        "best_shanten_after_cut": best_sh,
        "by_discard": rows,
    }


def _visible_counts_and_genbutsu(hand_events, at, seat, view):
    """Compute exact visible tile counts and per-seat genbutsu against riichi players."""
    seen = Counter(_base(x) for x in view.get("cards") or [])
    head = hand_events[0]
    seen[_base(head["dora_marker"])] += 1

    own_river_bases = set()
    discards_by_abs = {i: set() for i in range(4)}
    riichi_seen_abs = set()
    genbutsu_abs = {i: set() for i in range(4)}
    riichi_turn_rel = [None] * 4
    turn_by_abs = [0] * 4

    for ev in hand_events[1 : at - 1]:
        t = ev.get("type")
        a = ev.get("actor")
        if t == "dahai":
            b = _base(ev["pai"])
            seen[b] += 1
            turn_by_abs[a] += 1
            discards_by_abs[a].add(b)
            if a == seat:
                own_river_bases.add(b)
            for ri_abs in riichi_seen_abs:
                genbutsu_abs[ri_abs].add(b)
            if a in riichi_seen_abs:
                rel_a = (a - seat) % 4
                if riichi_turn_rel[rel_a] is None:
                    riichi_turn_rel[rel_a] = turn_by_abs[a]
        elif t == "reach":
            riichi_seen_abs.add(a)
            genbutsu_abs[a].update(discards_by_abs[a])
        elif t == "kakan":
            b = _base(ev["pai"])
            seen[b] += 1
            for ri_abs in riichi_seen_abs:
                genbutsu_abs[ri_abs].add(b)
        elif t == "dora":
            seen[_base(ev["dora_marker"])] += 1
        elif t in ("chi", "pon", "daiminkan", "ankan"):
            seen.update(_base(k) for k in ev.get("consumed") or [])

    genbutsu_rel = {}
    for rel_i in range(1, 4):
        abs_i = (seat + rel_i) % 4
        if abs_i in riichi_seen_abs or (view.get("reach") or [False] * 4)[rel_i]:
            genbutsu_rel[rel_i] = sorted(
                genbutsu_abs[abs_i] | discards_by_abs[abs_i],
                key=lambda x: BASE_TO_34.get(x, 99),
            )
    return seen, own_river_bases, genbutsu_rel, riichi_turn_rel


def _format_rivers_and_melds(view, genbutsu_rel, hand_cards, riichi_turn_rel=None):
    hand_bases = {_base(t) for t in hand_cards}
    rivers_out = {}
    melds_out = {}
    rivers = view.get("rivers") or [[], [], [], []]
    melds = view.get("melds") or [[], [], [], []]
    reach = view.get("reach") or [False, False, False, False]

    for rel_i, label in enumerate(SEAT_LABELS):
        rv = rivers[rel_i] if rel_i < len(rivers) else []
        ri_tile = None
        flat = []
        for entry in rv:
            if isinstance(entry, list) and len(entry) >= 2:
                tile_s, is_ri = entry[0], bool(entry[1])
                flat.append(f"{tile_s}*" if is_ri else tile_s)
                if is_ri:
                    ri_tile = tile_s
            else:
                flat.append(str(entry))
        r_info = {
            "discards": flat,
            "count": len(flat),
            "riichi": bool(reach[rel_i]),
            "riichi_tile": ri_tile,
        }
        if riichi_turn_rel and riichi_turn_rel[rel_i] is not None:
            r_info["riichi_turn"] = riichi_turn_rel[rel_i]
        if rel_i in genbutsu_rel:
            gb = genbutsu_rel[rel_i]
            r_info["genbutsu_safe_in_hand"] = [t for t in dict.fromkeys(hand_cards) if _base(t) in gb]
            r_info["genbutsu_count"] = len(gb)
        rivers_out[label] = r_info

        ms = melds[rel_i] if rel_i < len(melds) else []
        readable_ms = []
        for m in ms:
            mtype = m.get("type")
            tgt = m.get("target")
            entry = {
                "type": mtype,
                "consumed": list(m.get("consumed") or []),
            }
            if m.get("pai"):
                entry["pai"] = m["pai"]
            if m.get("added"):
                entry["added"] = m["added"]
            if isinstance(tgt, int) and 0 <= tgt < 4 and mtype != "ankan":
                entry["from"] = SEAT_LABELS[tgt]
            readable_ms.append(entry)
        melds_out[label] = {
            "melds": readable_ms,
            "open_count": sum(1 for m in readable_ms if m["type"] != "ankan"),
        }

    return rivers_out, melds_out


def _visible_remaining_map(seen_counts):
    return {t: max(0, 4 - seen_counts.get(t, 0)) for t in ALL_TILES}


# ---------------------------------------------------------------------------
# Canonical Queyan scoring engine (100% parity with live.html dist/pxrDist)
# ---------------------------------------------------------------------------

def _queyan_category(frame, cut=False):
    if cut:
        return "riichi_discard"
    v = frame["view"]
    opts = v.get("options") or {}
    if "hora" in opts:
        return "hora"
    if "none" in opts:
        return "call_response"
    if any(k.startswith("reach_") for k in opts):
        return "riichi_decision"
    if any(m.get("type") != "ankan" for m in (v.get("melds") or [[]])[0]):
        return "open_discard"
    return "closed_discard"


def _study_bucket(qcat):
    if qcat in ("riichi_decision", "riichi_discard"):
        return "riichi"
    if qcat == "call_response":
        return "call"
    if qcat == "hora":
        return "hora"
    return "discard"


def _is_facing_riichi(frame):
    reach = (frame.get("view") or {}).get("reach") or [False] * 4
    return any(bool(x) for x in reach[1:4])


def _miai_eval_stage(frame, model_key, cut=False):
    """Exact replica of live.html dist(f, b, cut)."""
    if frame.get("skip"):
        return None
    d = (frame.get("models") or {}).get(model_key)
    if not d or not isinstance(d, dict) or "error" in d:
        return None
    opts = (frame.get("view") or {}).get("options") or {}
    keys = list(opts.keys())
    if not keys or not all(k in d for k in keys):
        return None

    absolute = all(
        isinstance(d[k], list) and len(d[k]) > 2 and isinstance(d[k][2], (int, float)) and math.isfinite(d[k][2])
        for k in keys
    )
    out = {}
    total_w = 0.0
    for k in keys:
        row = d[k]
        w, z = float(row[0]), float(row[1])
        is_ri = k.startswith("reach_dahai")
        if cut and not is_ri:
            continue
        act_id = "reach" if (not cut and is_ri) else k
        acc = out.setdefault(act_id, {"w": 0.0, "score": 0.0})
        acc["w"] += w
        acc["score"] += w * (float(row[2]) if absolute else z)
        total_w += w

    if total_w <= 0 or not out:
        return None
    for v in out.values():
        v["score"] = v["score"] / (v["w"] or 1.0)
        if absolute:
            v["score"] = round(v["score"] * 100.0) / 100.0
        v["p"] = v["w"] / total_w

    ranked = sorted(out.keys(), key=lambda k: -out[k]["p"])
    best = ranked[0]
    chosen = frame.get("chosen") or ""
    played = "reach" if (not cut and chosen.startswith("reach_dahai")) else chosen
    judge = (played in out) and (len(out) > 1)
    if not judge:
        return None

    p_played = out[played]["p"]
    p_best = out[best]["p"]
    loss = out[best]["score"] - out[played]["score"]
    return {
        "played": played,
        "played_prob": p_played,
        "best": best,
        "best_prob": p_best,
        "agreement": (p_played / p_best) if p_best > 0 else 0.0,
        "top_pick": p_played == p_best,
        "blunder_1pct": p_played < 0.01,
        "blunder_5pct": p_played < 0.05,
        "blunder_10pct": p_played < 0.10,
        "pt_loss": round(loss, 4),
        "out": out,
    }


def _pxr_eval_stage(frame, pxr_row, cut=False):
    """Exact replica of live.html pxrDist(f, cut)."""
    if not pxr_row or not isinstance(pxr_row, dict) or frame.get("skip"):
        return None
    chosen = frame.get("chosen") or ""
    out = {}
    total_p = 0.0
    for k, p in pxr_row.items():
        if not isinstance(p, (int, float)) or not math.isfinite(p):
            continue
        is_ri = k.startswith("reach_")
        if cut and not is_ri:
            continue
        if not cut and is_ri:
            act_id = "reach"
        elif k.endswith(":1") and chosen == k[:-1] + "0":
            act_id = chosen
        else:
            act_id = k
        out[act_id] = out.get(act_id, 0.0) + float(p)
        total_p += float(p)

    if total_p <= 0 or not out:
        return None
    for k in out:
        out[k] /= total_p

    ranked = sorted(out.keys(), key=lambda k: -out[k])
    best = ranked[0]
    played = "reach" if (not cut and chosen.startswith("reach_")) else chosen
    judge = (played in out) and (len(out) > 1)
    if not judge:
        return None

    p_played = out[played]
    p_best = out[best]
    return {
        "played": played,
        "played_prob": p_played,
        "best": best,
        "best_prob": p_best,
        "agreement": (p_played / p_best) if p_best > 0 else 0.0,
        "top_pick": p_played == p_best,
        "blunder_1pct": p_played < 0.01,
        "blunder_5pct": p_played < 0.05,
        "blunder_10pct": p_played < 0.10,
        "pt_loss": None,
        "out": {k: {"p": v} for k, v in out.items()},
    }


def _compact_stage_eval(ev):
    if not ev:
        return None
    res = {
        "played": ev["played"],
        "played_prob": round(ev["played_prob"], 6),
        "best": ev["best"],
        "best_prob": round(ev["best_prob"], 6),
        "agreement": round(ev["agreement"], 6),
        "top_pick": ev["top_pick"],
        "blunder_1pct": ev["blunder_1pct"],
        "blunder_5pct": ev["blunder_5pct"],
        "blunder_10pct": ev["blunder_10pct"],
    }
    if ev["pt_loss"] is not None:
        res["pt_loss"] = round(ev["pt_loss"], 3)
    return res


def _tally_game(raw):
    """Exact replica of live.html tally(raw) for game-level career statistics."""
    seat = int(raw.get("seat", 0))
    total = {
        "hands": 0,
        "win": 0,
        "deal_in": 0,
        "riichi": 0,
        "call": 0,
        "draw": 0,
        "tsumo": 0,
        "win_gain": 0,
        "deal_in_cost": 0,
        "open_win": 0,
        "open_deal_in": 0,
        "riichi_win": 0,
    }
    h = None
    for ev in raw.get("events") or []:
        t = ev.get("type")
        if t == "start_kyoku":
            h = {"win": False, "deal_in": False, "riichi": False, "call": False, "draw": False, "tsumo": False}
        if h is None:
            continue
        if ev.get("actor") == seat:
            if t in ("pon", "chi", "daiminkan"):
                h["call"] = True
            if t == "reach_accepted":
                h["riichi"] = True
        if t == "hora":
            if ev.get("actor") == seat:
                h["win"] = True
                h["tsumo"] = ev.get("target") == seat
                total["win_gain"] += int((ev.get("deltas") or [0, 0, 0, 0])[seat])
            elif ev.get("target") == seat:
                h["deal_in"] = True
                total["deal_in_cost"] -= int((ev.get("deltas") or [0, 0, 0, 0])[seat])
        if t == "ryukyoku":
            h["draw"] = True
        if t == "end_kyoku":
            total["hands"] += 1
            for k, val in h.items():
                total[k] += int(val)
            if h["call"]:
                if h["win"]:
                    total["open_win"] += 1
                if h["deal_in"]:
                    total["open_deal_in"] += 1
            if h["riichi"] and h["win"]:
                total["riichi_win"] += 1
            h = None
    return total


# ---------------------------------------------------------------------------
# Formatting & Live Model Evaluation Helpers
# ---------------------------------------------------------------------------

def _format_miai_dist(raw_map, legal_keys=None):
    if not raw_map or not isinstance(raw_map, dict) or "error" in raw_map:
        return raw_map
    keys = [k for k in (legal_keys or raw_map.keys()) if k in raw_map]
    total = sum(raw_map[k][0] for k in keys)
    if total <= 0:
        return []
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
    if not row or not isinstance(row, dict):
        return []
    return [
        {"action": k, "prob": round(float(p), 6)}
        for k, p in sorted(row.items(), key=lambda x: -x[1])
    ]


def _eval_tracks(history, seat, options, tracks="ABCP", drawn=None, return_raw=False):
    tracks = _norm_tracks(tracks, "ABCP")
    out = {}
    raw_miai = {}
    legal_keys = set(options.keys()) if options else None

    if any(b in tracks for b in "ABC"):
        from core import Reader

        def run_miai(b):
            r = Reader(seat, b)
            try:
                d = r.run(history, True)
                return d, _format_miai_dist(d, legal_keys)
            except Exception as exc:
                err = {"error": str(exc)[:180]}
                return err, err
            finally:
                r.close()

        futs = {b: _EVAL_POOL.submit(run_miai, b) for b in tracks if b in "ABC"}
        for b, fut in futs.items():
            raw_d, formatted = fut.result()
            raw_miai[b] = raw_d
            out[f"Miai {b}"] = formatted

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
    if return_raw:
        return out, raw_miai
    return out


def _eval_batch_scenarios(scenarios, tracks="ABCP"):
    """Evaluate multiple scenarios in parallel for Miai A/B/C and one batched call for PxR."""
    tracks = _norm_tracks(tracks, "ABCP")
    results = [{} for _ in scenarios]

    if any(b in tracks for b in "ABC"):
        from core import Reader

        def run_one(idx, b, hist, seat, legal_keys):
            r = Reader(seat, b)
            try:
                return idx, b, _format_miai_dist(r.run(hist, True), legal_keys)
            except Exception as exc:
                return idx, b, {"error": str(exc)[:180]}
            finally:
                r.close()

        futs = []
        for idx, sc in enumerate(scenarios):
            legal_keys = set(sc["options"].keys()) if sc["options"] else None
            for b in tracks:
                if b in "ABC":
                    futs.append(_EVAL_POOL.submit(run_one, idx, b, sc["history"], sc["seat"], legal_keys))
        for fut in futs:
            idx, b, val = fut.result()
            results[idx][f"Miai {b}"] = val

    if "P" in tracks:
        from pxr_review import CONFIG, run_batch

        if not CONFIG.is_file():
            for res in results:
                res["PxR"] = {"state": "off", "reason": "PxR not installed"}
        else:
            pxr_jobs = []
            for sc in scenarios:
                drawn = sc["drawn"]
                view = {
                    "handNo": 0,
                    "drawn": drawn is not None,
                    "cards": [drawn] if drawn else [],
                    "options": sc["options"],
                }
                pxr_jobs.append(
                    {
                        "seat": sc["seat"],
                        "events": sc["history"],
                        "frames": [{"view": view, "at": len(sc["history"])}],
                    }
                )
            try:
                batch_out = run_batch(pxr_jobs)
                for idx, rows in enumerate(batch_out):
                    results[idx]["PxR"] = _format_pxr_dist(rows[0])
            except Exception:
                # Isolate any single failing scenario so healthy scenarios still get PxR
                for idx, job in enumerate(pxr_jobs):
                    try:
                        rows = run_batch([job])[0]
                        results[idx]["PxR"] = _format_pxr_dist(rows[0])
                    except Exception as exc:
                        results[idx]["PxR"] = {"error": str(exc)[:220]}

    return results


def _build_riichienv_melds(own_melds, hand_counts):
    from riichienv import Meld, MeldType

    pool_c = Counter(hand_counts)
    out = []
    for m in own_melds or []:
        kind = "kakan" if m.get("added") else m["type"]
        tiles_raw = list(m.get("consumed") or [])
        if kind != "ankan" and m.get("pai"):
            tiles_raw.append(m["pai"])
        if m.get("added"):
            tiles_raw.append(m["added"])
        m_ids = []
        for t in tiles_raw:
            b = _base(t)
            i34 = BASE_TO_34[b]
            c = pool_c[i34]
            if c >= 4:
                raise ValueError(f"Tile count exceeds 4 in melds for {b}")
            m_ids.append(i34 * 4 + c)
            pool_c[i34] = c + 1
        out.append(Meld(getattr(MeldType, kind.capitalize()), m_ids, kind != "ankan", int(m.get("target", 0))))
    return out


def _has_tsumo_yaku(hand, drawn, own_melds, is_riichi, round_wind, seat_wind, dora_indicators):
    import riichienv
    from riichienv import Conditions, HandEvaluator, Wind

    ids = _to_136_ids(hand)
    if riichienv.calculate_shanten(ids) != -1:
        return False
    hand_counts = Counter(BASE_TO_34[_base(t)] for t in hand)
    meld_objs = _build_riichienv_melds(own_melds, hand_counts)
    wind_map = {"E": Wind.East, "S": Wind.South, "W": Wind.West, "N": Wind.North}
    dora_ids = [BASE_TO_34[_base(d)] * 4 for d in (dora_indicators or [])]
    cond = Conditions(
        tsumo=True,
        riichi=bool(is_riichi),
        player_wind=wind_map.get(seat_wind, Wind.East),
        round_wind=wind_map.get(round_wind, Wind.East),
    )
    res = HandEvaluator(ids, meld_objs).calc(ids[-1], dora_indicators=dora_ids, conditions=cond, ura_indicators=[])
    return bool(res.is_win and (res.han > 0 or res.yakuman))


def _has_ron_yaku(standing, inc_pai, own_melds, is_riichi, round_wind, seat_wind, dora_indicators, own_river_bases):
    import riichienv
    from handlab import shape
    from riichienv import Conditions, HandEvaluator, Wind

    waits = shape(standing, own_melds or [])
    if not waits or _base(inc_pai) not in waits:
        return False
    if any(w in own_river_bases for w in waits):
        return False
    full = list(standing) + [inc_pai]
    ids = _to_136_ids(full)
    if riichienv.calculate_shanten(ids) != -1:
        return False
    hand_counts = Counter(BASE_TO_34[_base(t)] for t in full)
    meld_objs = _build_riichienv_melds(own_melds, hand_counts)
    wind_map = {"E": Wind.East, "S": Wind.South, "W": Wind.West, "N": Wind.North}
    dora_ids = [BASE_TO_34[_base(d)] * 4 for d in (dora_indicators or [])]
    cond = Conditions(
        tsumo=False,
        riichi=bool(is_riichi),
        player_wind=wind_map.get(seat_wind, Wind.East),
        round_wind=wind_map.get(round_wind, Wind.East),
    )
    res = HandEvaluator(ids, meld_objs).calc(ids[-1], dora_indicators=dora_ids, conditions=cond, ura_indicators=[])
    return bool(res.is_win and (res.han > 0 or res.yakuman))


def _recompute_discard_options(
    hand,
    drawn,
    own_melds,
    is_riichi,
    self_score,
    left_tiles,
    total_kans,
    round_wind,
    seat_wind,
    dora_indicators,
):
    from handlab import shape

    standing = hand[:-1]
    opts = {}
    if is_riichi:
        opts[f"dahai:{drawn}:1"] = {"type": "dahai", "actor": 0, "pai": drawn, "tsumogiri": True}
    else:
        for t in dict.fromkeys(standing):
            opts[f"dahai:{t}:0"] = {"type": "dahai", "actor": 0, "pai": t, "tsumogiri": False}
        opts[f"dahai:{drawn}:1"] = {"type": "dahai", "actor": 0, "pai": drawn, "tsumogiri": True}
        # Menzen riichi candidates
        has_open_meld = any(m.get("type") != "ankan" for m in (own_melds or []))
        if not has_open_meld and self_score >= 1000 and left_tiles >= 4:
            standing_set = set(standing)
            for t in dict.fromkeys(hand):
                after = list(hand)
                after.remove(t)
                if shape(after, own_melds or []):
                    if t in standing_set:
                        opts[f"reach_dahai:{t}:0"] = {
                            "type": "reach_dahai",
                            "actor": 0,
                            "pai": t,
                            "tsumogiri": False,
                        }
                    if t == drawn:
                        opts[f"reach_dahai:{t}:1"] = {
                            "type": "reach_dahai",
                            "actor": 0,
                            "pai": t,
                            "tsumogiri": True,
                        }

    # Check tsumo hora
    try:
        if _has_tsumo_yaku(hand, drawn, own_melds, is_riichi, round_wind, seat_wind, dora_indicators):
            opts["hora"] = {"type": "hora", "actor": 0, "target": 0, "pai": drawn}
    except Exception:
        pass

    # Check ankan / kakan when wall allows
    if left_tiles >= 1 and total_kans < 4:
        by_base = {}
        for t in hand:
            by_base.setdefault(_base(t), []).append(t)
        if not is_riichi:
            for b, tiles_b in by_base.items():
                if len(tiles_b) == 4:
                    cons = sorted(tiles_b)
                    opts[f"ankan:{','.join(cons)}"] = {"type": "ankan", "actor": 0, "consumed": cons}
            for m in own_melds or []:
                if m.get("type") == "pon" and not m.get("added"):
                    pb = _base(m["pai"])
                    for t in by_base.get(pb, []):
                        opts[f"kakan:{t}"] = {
                            "type": "kakan",
                            "actor": 0,
                            "pai": t,
                            "consumed": sorted(list(m.get("consumed") or []) + [m["pai"]]),
                        }
    return opts


def _validate_history_tile_counts(history, seat, extra_tiles=()):
    """Verify visible tile counts in history for viewer seat never exceed 4 (or 1 per red five)."""
    head = history[1]
    seen = Counter()
    red_seen = Counter()

    def add(t):
        if t == "?":
            return
        seen[_base(t)] += 1
        if t in RED_TILES:
            red_seen[t] += 1

    add(head["dora_marker"])
    for t in head["tehais"][seat]:
        add(t)
    for ev in history[2:]:
        typ = ev.get("type")
        actor = ev.get("actor")
        if typ == "tsumo" and actor == seat:
            add(ev["pai"])
        elif typ == "dahai" and actor != seat:
            add(ev["pai"])
        elif typ == "dora":
            add(ev["dora_marker"])
        elif typ in ("chi", "pon", "daiminkan", "ankan") and actor != seat:
            for c in ev.get("consumed") or []:
                add(c)
        elif typ == "kakan" and actor != seat:
            add(ev["pai"])
    for t in extra_tiles:
        add(t)

    over = {k: v for k, v in seen.items() if v > 4}
    if over:
        raise ValueError(f"Mutation violates max 4 copies per tile: {over}")
    over_red = {k: v for k, v in red_seen.items() if v > 1}
    if over_red:
        raise ValueError(f"Mutation violates unique red five: {over_red}")


def _adjust_history_turn(history, seat, view, target_turn):
    """Adjust synthetic turn by inserting/trimming neutral unseen opponent+self discard cycles."""
    target_turn = int(target_turn)
    cur_turn = int(view.get("turn", 1))
    if target_turn < 1 or target_turn > 18:
        raise ValueError("turn must be between 1 and 18")
    if target_turn == cur_turn:
        return history, int(view.get("left", 70))

    left = int(view.get("left", 70))
    if target_turn > cur_turn:
        delta_cycles = target_turn - cur_turn
        if delta_cycles * 4 > max(0, left - 1):
            raise ValueError(f"Cannot advance turn from {cur_turn} to {target_turn} with only {left} tiles left")
        # Build pool of unseen tiles to use as neutral tsumogiri discards
        head = history[1]
        seen = Counter(_base(head["dora_marker"]))
        for t in head["tehais"][seat]:
            if t != "?":
                seen[_base(t)] += 1
        for ev in history[2:]:
            if ev.get("type") in ("tsumo", "dahai", "kakan") and ev.get("pai") and ev["pai"] != "?":
                if ev["type"] == "tsumo" and ev.get("actor") == seat:
                    seen[_base(ev["pai"])] += 1
                elif ev["type"] in ("dahai", "kakan") and ev.get("actor") != seat:
                    seen[_base(ev["pai"])] += 1
            elif ev.get("type") == "dora":
                seen[_base(ev["dora_marker"])] += 1
            elif ev.get("type") in ("chi", "pon", "daiminkan", "ankan") and ev.get("actor") != seat:
                seen.update(_base(c) for c in ev.get("consumed") or [])

        unseen = []
        for t in ALL_TILES:
            rem = max(0, 4 - seen[t])
            unseen.extend([t] * rem)

        needed = delta_cycles * 4
        if len(unseen) < needed:
            raise ValueError(f"Not enough unseen tiles ({len(unseen)}) to advance {delta_cycles} full turns")

        # Insert neutral tsumogiri cycles right before the final trigger event (own tsumo or opponent dahai)
        insert_pos = len(history) - 1
        if history[-1].get("type") == "dahai" and len(history) >= 2 and history[-2].get("type") == "tsumo":
            insert_pos = len(history) - 2
        start_actor = int(history[insert_pos].get("actor", head["oya"]))
        filler = []
        u_idx = 0
        for _ in range(delta_cycles):
            for off in range(4):
                abs_s = (start_actor + off) % 4
                pai = unseen[u_idx]
                u_idx += 1
                filler.append({"type": "tsumo", "actor": abs_s, "pai": pai if abs_s == seat else "?"})
                filler.append({"type": "dahai", "actor": abs_s, "pai": pai, "tsumogiri": True})
        new_hist = history[:insert_pos] + filler + history[insert_pos:]
        return new_hist, left - needed

    # target_turn < cur_turn: trim earliest pure tsumogiri/normal cycles safely (skipping melds/riichi/dora)
    to_trim = cur_turn - target_turn
    # Collect removable (tsumo, dahai) pairs from history[2:-2] that don't affect melds, riichi, or self tedashi
    tail_keep = 2 if history[-1].get("type") == "dahai" else 1
    body = list(history[2 : len(history) - tail_keep])
    tail = list(history[len(history) - tail_keep :])

    # Remove up to to_trim * 4 safe non-critical (tsumo, dahai) pairs from the front of body
    removed_by_seat = [0, 0, 0, 0]
    new_body = []
    i = 0
    while i < len(body):
        ev = body[i]
        if (
            i + 1 < len(body)
            and ev.get("type") == "tsumo"
            and body[i + 1].get("type") == "dahai"
            and ev.get("actor") == body[i + 1].get("actor")
            and removed_by_seat[ev["actor"]] < to_trim
        ):
            actor = ev["actor"]
            # For self seat, only remove tsumogiri pairs so standing hand stays 100% identical!
            can_remove = (actor != seat) or bool(body[i + 1].get("tsumogiri"))
            # Also don't remove if next event after dahai is chi/pon/daiminkan calling this tile
            if can_remove and i + 2 < len(body) and body[i + 2].get("type") in ("chi", "pon", "daiminkan"):
                can_remove = False
            if can_remove:
                removed_by_seat[actor] += 1
                i += 2
                continue
        new_body.append(ev)
        i += 1

    removed_total = sum(removed_by_seat)
    return history[:2] + new_body + tail, min(70, left + removed_total)


def _apply_mutation(raw, idx, mutation):
    """Apply counterfactual mutations to (raw, idx) and return evaluation context dict."""
    from core import legal, tile as tile_str
    from handlab import position, sections

    frames = raw.get("frames") or []
    if not (0 <= idx < len(frames)):
        raise ValueError(f"frame_index {idx} out of range (0..{len(frames) - 1})")

    f = frames[idx]
    v = f["view"]
    seat = int(raw.get("seat", 0))
    rule = _record_rule(raw)
    origin = _record_origin(raw)
    h = sections(raw["events"])[v["handNo"]]

    force_call = mutation.get("force_call")
    score_overrides = mutation.get("score_overrides")
    score_deltas = mutation.get("score_deltas")
    honba = mutation.get("honba", mutation.get("honba_override"))
    kyotaku = mutation.get("kyotaku", mutation.get("kyotaku_override"))
    dora_override = mutation.get("dora_marker", mutation.get("dora_override"))
    dora_indicators_override = mutation.get("dora_indicators")
    round_wind = mutation.get("round_wind")
    kyoku = mutation.get("kyoku")
    target_turn = mutation.get("turn")
    replace_draw = mutation.get("replace_draw")

    if force_call:
        if any(x is not None for x in (replace_draw, target_turn)):
            raise ValueError("force_call cannot be combined with replace_draw or turn overrides")
        e, _, _, _, _ = position(raw, idx)
        opts = legal(e, seat)
        if force_call not in opts:
            raise ValueError(f"Illegal force_call {force_call!r}; legal={list(opts)}")
        e.step({i: legal(e, i)[force_call if i == seat else "none"][1][0] for i in e.active_players})
        history = copy.deepcopy(list(e.mjai_log))
        new_opts = legal(e, seat)
        rel_opts = {}
        for k, (ev, _) in new_opts.items():
            ev_c = dict(ev)
            for fld in ("actor", "target"):
                if fld in ev_c:
                    ev_c[fld] = (ev_c[fld] - seat) % 4
            rel_opts[k] = ev_c
        hand = sorted(map(tile_str, e.hands[seat]))
        drawn = None
        options = rel_opts
        left_tiles = len(e.wall) - 14
    else:
        names = (raw["events"][0].get("names") if raw.get("events") else None) or ["自家", "Miai A", "Miai B", "Miai C"]
        history = [{"type": "start_game", "names": list(names)}] + copy.deepcopy(h[: f["at"] - 1])
        options = copy.deepcopy(v["options"])
        drawn = v["cards"][-1] if v.get("drawn") else None
        hand = list(v["cards"])
        left_tiles = int(v.get("left", 70))

    # Apply start_kyoku state overrides (scores, honba, kyotaku, dora, round)
    prior_reaches_by_abs = Counter(ev["actor"] for ev in history[2:] if ev.get("type") == "reach_accepted")
    prior_reaches_total = sum(prior_reaches_by_abs.values())

    cur_scores_rel = list(v["scores"])
    if score_overrides is not None:
        if not isinstance(score_overrides, list) or len(score_overrides) != 4:
            raise ValueError("score_overrides must be a list of 4 viewer-relative integers")
        cur_scores_rel = [int(x) for x in score_overrides]
    if score_deltas is not None:
        if isinstance(score_deltas, (int, float)):
            cur_scores_rel[0] += int(score_deltas)
        elif isinstance(score_deltas, list) and len(score_deltas) == 4:
            cur_scores_rel = [cur_scores_rel[i] + int(score_deltas[i]) for i in range(4)]
        else:
            raise ValueError("score_deltas must be an integer (self delta) or list of 4 viewer-relative integers")

    if score_overrides is not None or score_deltas is not None:
        abs_scores = [0] * 4
        for rel_i, val in enumerate(cur_scores_rel):
            abs_i = (seat + rel_i) % 4
            # Compensate for reach_accepted already deducted in history[2:]
            abs_scores[abs_i] = int(val) + 1000 * prior_reaches_by_abs[abs_i]
        history[1]["scores"] = abs_scores

    if honba is not None:
        honba_i = int(honba)
        if honba_i < 0:
            raise ValueError("honba must be >= 0")
        history[1]["honba"] = honba_i

    if kyotaku is not None:
        kyotaku_i = int(kyotaku)
        if kyotaku_i < prior_reaches_total:
            raise ValueError(
                f"kyotaku ({kyotaku_i}) cannot be less than riichi sticks already placed this hand ({prior_reaches_total})"
            )
        history[1]["kyotaku"] = kyotaku_i - prior_reaches_total

    if dora_indicators_override is not None:
        if not isinstance(dora_indicators_override, list) or not dora_indicators_override:
            raise ValueError("dora_indicators must be a non-empty list of tile strings")
        norm_doras = [_norm_tile(t) for t in dora_indicators_override]
        history[1]["dora_marker"] = norm_doras[0]
        dora_evs = [ev for ev in history[2:] if ev.get("type") == "dora"]
        if len(norm_doras) - 1 != len(dora_evs):
            raise ValueError(
                f"dora_indicators length ({len(norm_doras)}) must match current indicator count ({1 + len(dora_evs)})"
            )
        for ev, dm in zip(dora_evs, norm_doras[1:]):
            ev["dora_marker"] = dm
    elif dora_override is not None:
        history[1]["dora_marker"] = _norm_tile(dora_override)

    if round_wind is not None:
        rw = str(round_wind).upper()
        if rw not in WINDS:
            raise ValueError("round_wind must be E, S, W, or N")
        history[1]["bakaze"] = rw

    if kyoku is not None:
        ky = int(kyoku)
        if ky not in (1, 2, 3, 4):
            raise ValueError("kyoku must be 1..4")
        history[1]["kyoku"] = ky

    if target_turn is not None:
        history, left_tiles = _adjust_history_turn(history, seat, v, target_turn)

    if replace_draw is not None:
        new_t = _norm_tile(replace_draw)
        if not v.get("drawn") or history[-1].get("type") != "tsumo" or history[-1].get("actor") != seat:
            raise ValueError("replace_draw requires a decision right after viewer's own tsumo")
        history[-1]["pai"] = new_t
        hand[-1] = new_t
        drawn = new_t

    # Recompute legal discard options if draw, score (<1000 riichi check), or turn changed
    need_recompute_opts = (
        not force_call
        and v.get("drawn")
        and (
            replace_draw is not None
            or score_overrides is not None
            or score_deltas is not None
            or target_turn is not None
        )
    )
    if need_recompute_opts:
        own_melds = (v.get("melds") or [[]])[0]
        is_riichi = bool((v.get("reach") or [False])[0])
        total_kans = sum(
            1
            for ev in history[2:]
            if ev.get("type") in ("ankan", "daiminkan", "kakan")
        )
        cur_doras = [history[1]["dora_marker"]] + [ev["dora_marker"] for ev in history[2:] if ev.get("type") == "dora"]
        seat_wind = WINDS[(seat - int(history[1]["oya"])) % 4]
        options = _recompute_discard_options(
            hand=hand,
            drawn=drawn,
            own_melds=own_melds,
            is_riichi=is_riichi,
            self_score=cur_scores_rel[0],
            left_tiles=left_tiles,
            total_kans=total_kans,
            round_wind=history[1]["bakaze"],
            seat_wind=seat_wind,
            dora_indicators=cur_doras,
        )

    # Validate visible tile counts after dora / replace_draw mutations
    if dora_override is not None or dora_indicators_override is not None or replace_draw is not None:
        _validate_history_tile_counts(history, seat)

    return {
        "seat": seat,
        "origin": origin,
        "rule": rule,
        "history": history,
        "hand": hand,
        "drawn": drawn,
        "options": options,
        "scores_rel": cur_scores_rel,
        "honba": history[1]["honba"],
        "kyotaku": history[1]["kyotaku"] + prior_reaches_total,
        "round_wind": history[1]["bakaze"],
        "kyoku": history[1]["kyoku"],
        "dora_indicators": [history[1]["dora_marker"]]
        + [ev["dora_marker"] for ev in history[2:] if ev.get("type") == "dora"],
        "left": left_tiles,
    }


def _top_pick_summary(models_dict):
    out = {}
    for mname, dist in models_dict.items():
        if isinstance(dist, list) and dist:
            top = dist[0]
            entry = {"action": top["action"], "prob": top["prob"]}
            if "pt" in top:
                entry["pt"] = top["pt"]
            if len(dist) > 1 and "pt_diff" in dist[1]:
                entry["pt_margin_over_2nd"] = round(-dist[1]["pt_diff"], 3)
            out[mname] = entry
        else:
            out[mname] = dist
    return out


# ---------------------------------------------------------------------------
# Tool 1: list_records
# ---------------------------------------------------------------------------

def tool_list_records(args):
    folder = _RECORDS_DIR
    limit = max(1, min(200, int(args.get("limit", 20))))
    offset = max(0, int(args.get("offset", 0)))
    origin_filter = (args.get("origin") or "all").lower()
    only_marked = bool(args.get("only_marked", False))
    study = _read_study(folder)

    # Pre-aggregate study counts by match_id in one pass
    star_c = Counter()
    todo_c = Counter()
    mark_c = Counter()
    note_c = Counter()
    for k, v in study.items():
        if not v:
            continue
        kind, _, ref = k.partition(":")
        mid, _, idx_s = ref.partition("-")
        if not idx_s.isdigit():
            continue
        if kind == "star":
            star_c[mid] += 1
        elif kind == "todo":
            todo_c[mid] += 1
        elif kind == "mark":
            mark_c[mid] += 1
        elif kind == "notes":
            note_c[mid] += 1

    dir_pairs = _archive_dirs(folder)
    source_to_dir = {src: d for src, d in dir_pairs}
    index = _get_record_index()
    scanned, _ = index.scan(dir_pairs, origin=origin_filter)

    # Track present files per directory to prune deleted cache entries
    present_by_dir = {}
    for src, d in dir_pairs:
        if d.is_dir():
            present_by_dir[str(d.resolve())] = set()
    if origin_filter == "all":
        for entry in scanned:
            d = source_to_dir.get(entry["source"])
            if d is not None:
                present_by_dir.setdefault(str(d.resolve()), set()).add(str((d / f"{entry['id']}.json").resolve()))
        _prune_deleted_cache_entries(present_by_dir)

    # Filter marked before slicing, and sort by (at desc, id desc)
    filtered = []
    for entry in scanned:
        mid = entry["id"]
        marked = star_c[mid] + todo_c[mid] + mark_c[mid]
        notes = note_c[mid]
        if only_marked and (marked + notes) == 0:
            continue
        filtered.append((entry, marked, notes))

    filtered.sort(key=lambda x: (x[0]["at"], x[0]["id"]), reverse=True)
    total = len(filtered)
    page_slice = filtered[offset : offset + limit]

    rows = []
    for entry, marked, notes in page_slice:
        mid = entry["id"]
        d = source_to_dir[entry["source"]]
        f = d / f"{mid}.json"
        try:
            st = f.stat()
            players, pxr_path_str = _get_list_meta(folder, f, st=st)
            pxr_cached = bool(pxr_path_str) and os.path.isfile(pxr_path_str)
        except Exception:
            players = ["自家", "Miai A", "Miai B", "Miai C"]
            pxr_cached = False
        rows.append(
            {
                "id": mid,
                "source": entry["source"],
                "origin": entry["origin"],
                "rule": entry["rule"],
                "title": entry["title"],
                "at": entry["at"],
                "seat": entry["seat"],
                "players": players,
                "rank": entry["rank"],
                "score": entry["points"],
                "bots": entry["bots"] or "ABC",
                "hands": entry["hands"],
                "frames": entry["frames"],
                "marked": marked,
                "stars": star_c[mid],
                "todos": todo_c[mid],
                "notes": notes,
                "pxr_cached": pxr_cached,
            }
        )

    return {
        "records_dir": str(folder),
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(rows) < total,
        "items": rows,
    }


# ---------------------------------------------------------------------------
# Tool 2: list_marked_decisions
# ---------------------------------------------------------------------------

def tool_list_marked_decisions(args):
    folder = _RECORDS_DIR
    only_id = args.get("match_id")
    if only_id is not None and not re.fullmatch(r"[0-9a-f]{12}", str(only_id)):
        raise ValueError("match_id must be a 12-char lowercase hex string")
    include_notes = bool(args.get("include_notes", True))
    flag_filter = args.get("flag")
    limit = max(1, min(200, int(args.get("limit", 100))))
    offset = max(0, int(args.get("offset", 0)))

    study = _read_study(folder)
    raw_cache = {}
    pxr_cache = {}

    def get_record(mid):
        if mid not in raw_cache:
            try:
                raw_cache[mid] = _read_record_json(_find_record(folder, mid))
                pxr_cache[mid] = _load_pxr_rows(folder, raw_cache[mid])
            except Exception:
                raw_cache[mid] = None
                pxr_cache[mid] = None
        return raw_cache[mid], pxr_cache[mid]

    # Normalize keys: 'mark:<mid>-<seq>' references frame['seq']; star/todo/notes reference frame_index!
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
        raw_idx = int(idx_s)
        raw, _ = get_record(mid)
        frame_idx = raw_idx
        if raw and kind == "mark":
            frames = raw.get("frames") or []
            matched = next((i for i, fr in enumerate(frames) if fr.get("seq") == raw_idx), None)
            if matched is not None:
                frame_idx = matched

        item = grouped.setdefault(
            (mid, frame_idx),
            {"match_id": mid, "frame_index": frame_idx, "flags": [], "note": ""},
        )
        if kind == "notes":
            item["note"] = v
        elif kind not in item["flags"]:
            item["flags"].append(kind)

    out = []
    for (mid, fidx), item in sorted(grouped.items()):
        if flag_filter:
            if flag_filter == "notes":
                if not item["note"]:
                    continue
            elif flag_filter not in item["flags"]:
                continue

        raw, pxr_rows = get_record(mid)
        if raw:
            frames = raw.get("frames") or []
            item["origin"] = _record_origin(raw)
            item["rule"] = _record_rule(raw)
            if 0 <= fidx < len(frames):
                f = frames[fidx]
                v = f["view"]
                ev_c = _miai_eval_stage(f, "C", False)
                ev_p = _pxr_eval_stage(f, pxr_rows[fidx], False) if pxr_rows else None
                item.update(
                    {
                        "round": v.get("round"),
                        "honba": v.get("honba"),
                        "turn": v.get("turn"),
                        "chosen": f.get("chosen"),
                        "scores": v.get("scores"),
                        "category": _queyan_category(f, False),
                        "miai_c_summary": _compact_stage_eval(ev_c),
                        "pxr_summary": _compact_stage_eval(ev_p),
                    }
                )
        out.append(item)

    page = out[offset : offset + limit]
    return {
        "total": len(out),
        "count": len(page),
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(page) < len(out),
        "items": page,
    }


# ---------------------------------------------------------------------------
# Tool 3: inspect_decision
# ---------------------------------------------------------------------------

def tool_inspect_decision(args):
    folder = _RECORDS_DIR
    mid = args["match_id"]
    idx = int(args["frame_index"])
    tracks = _norm_tracks(args.get("tracks", "ABCP"), "ABCP")
    include_open = bool(args.get("include_open_hands", False))
    live_eval = bool(args.get("live_eval", False))

    raw = _read_record_json(_find_record(folder, mid))
    frames = raw.get("frames") or []
    if not (0 <= idx < len(frames)):
        raise ValueError(f"frame_index {idx} out of range (0..{len(frames) - 1})")
    f = frames[idx]
    v = f["view"]
    seat = int(raw.get("seat", 0))
    origin = _record_origin(raw)
    rule = _record_rule(raw)

    from handlab import sections, waiting_rows

    h = sections(raw["events"])[v["handNo"]]
    head = h[0]
    waits = waiting_rows(f, h, seat)

    # Full visible tile accounting, shanten, ukeire, dora tiles, genbutsu
    seen_counts, own_river_bases, genbutsu_rel, riichi_turn_rel = _visible_counts_and_genbutsu(h, f["at"], seat, v)
    dora_indicators = list(v.get("dora") or [])
    dora_tiles = [_dora_from_indicator(d) for d in dora_indicators]
    dora_count = _count_dora(v["cards"], (v.get("melds") or [[]])[0], dora_tiles)
    hand_analysis = _calc_hand_analysis(
        v["cards"],
        (v.get("melds") or [[]])[0],
        seen_counts,
        own_river_bases,
        options=v.get("options"),
    )
    rivers_readable, melds_readable = _format_rivers_and_melds(v, genbutsu_rel, v["cards"], riichi_turn_rel)

    # Models: Miai A/B/C (cached or live fallback) + PxR (cached or live).
    # Interrupted call frames (skip=True) intentionally store models={}; do not trigger
    # expensive live inference on them unless the caller explicitly requests live_eval=True.
    is_skipped = bool(f.get("skip"))
    models = {}
    model_sources = {}
    eval_miai_raw = {}
    missing_miai = []
    for b in "ABC":
        if b in tracks:
            cached_m = (f.get("models") or {}).get(b)
            if cached_m and not live_eval:
                models[f"Miai {b}"] = _format_miai_dist(cached_m, set(v["options"]))
                model_sources[f"Miai {b}"] = "cached"
                eval_miai_raw[b] = cached_m
            elif is_skipped and not live_eval:
                model_sources[f"Miai {b}"] = "skipped"
            else:
                missing_miai.append(b)

    history = None
    if missing_miai:
        names = (raw["events"][0].get("names") if raw.get("events") else None) or ["自家", "Miai A", "Miai B", "Miai C"]
        history = [{"type": "start_game", "names": names}] + h[: f["at"] - 1]
        live_res, live_raw = _eval_tracks(
            history,
            seat,
            v["options"],
            "".join(missing_miai),
            drawn=v["cards"][-1] if v.get("drawn") else None,
            return_raw=True,
        )
        for b in missing_miai:
            models[f"Miai {b}"] = live_res.get(f"Miai {b}")
            model_sources[f"Miai {b}"] = "live"
            if b in live_raw:
                eval_miai_raw[b] = live_raw[b]

    pxr_row = None
    if "P" in tracks:
        pxr_rows = _load_pxr_rows(folder, raw)
        if pxr_rows is not None and not live_eval:
            pxr_row = pxr_rows[idx]
            models["PxR"] = _format_pxr_dist(pxr_row)
            model_sources["PxR"] = "cached"
        elif is_skipped and not live_eval:
            model_sources["PxR"] = "skipped"
        else:
            if history is None:
                names = (raw["events"][0].get("names") if raw.get("events") else None) or ["自家", "Miai A", "Miai B", "Miai C"]
                history = [{"type": "start_game", "names": names}] + h[: f["at"] - 1]
            pxr_live = _eval_tracks(
                history, seat, v["options"], "P", drawn=v["cards"][-1] if v.get("drawn") else None
            ).get("PxR")
            models["PxR"] = pxr_live
            model_sources["PxR"] = "live"
            if isinstance(pxr_live, list):
                pxr_row = {row["action"]: row["prob"] for row in pxr_live}

    # Exact canonical Queyan evaluation (stage 1 + optional stage 2 riichi discard)
    # Uses live_raw maps whenever a Miai track was live-evaluated or live_eval=True.
    eval_frame = dict(f, models=eval_miai_raw)
    chosen = f.get("chosen") or ""
    stage1 = {}
    stage2 = {}
    for b in "ABC":
        if b in tracks:
            ev1 = _miai_eval_stage(eval_frame, b, False)
            if ev1:
                stage1[f"Miai {b}"] = _compact_stage_eval(ev1)
            if chosen.startswith("reach_dahai"):
                ev2 = _miai_eval_stage(eval_frame, b, True)
                if ev2:
                    stage2[f"Miai {b}"] = _compact_stage_eval(ev2)
    if "P" in tracks and pxr_row:
        ev1_p = _pxr_eval_stage(f, pxr_row, False)
        if ev1_p:
            stage1["PxR"] = _compact_stage_eval(ev1_p)
        if chosen.startswith("reach_dahai"):
            ev2_p = _pxr_eval_stage(f, pxr_row, True)
            if ev2_p:
                stage2["PxR"] = _compact_stage_eval(ev2_p)

    miai_bests = {k: v1["best"] for k, v1 in stage1.items() if k.startswith("Miai ")}
    miai_split = len(set(miai_bests.values())) > 1 if len(miai_bests) >= 2 else False
    miai_vs_pxr_split = False
    if "PxR" in stage1 and miai_bests:
        pxr_best = stage1["PxR"]["best"]
        ref_miai = miai_bests.get("Miai C") or next(iter(miai_bests.values()))
        miai_vs_pxr_split = pxr_best != ref_miai

    # Table context (seat wind, current rank, score diffs)
    scores_rel = list(v["scores"])
    order = sorted(range(4), key=lambda i: (-scores_rel[i], (seat + i) % 4))
    my_rank = order.index(0) + 1
    seat_wind = WINDS[(seat - int(head["oya"])) % 4]

    study = _read_study(folder)
    ref = f"{mid}-{idx}"
    qcat = _queyan_category(f, False)

    res = {
        "match_id": mid,
        "frame_index": idx,
        "origin": origin,
        "rule": rule,
        "title": raw.get("title") or "",
        "seat": seat,
        "players": _viewer_players(raw),
        "round": v["round"],
        "round_wind": head["bakaze"],
        "kyoku": int(head["kyoku"]),
        "seat_wind": seat_wind,
        "honba": v["honba"],
        "sticks": v["sticks"],
        "dealer_rel": v["dealer"],
        "dealer_label": SEAT_LABELS[v["dealer"] % 4],
        "turn": v["turn"],
        "left": v["left"],
        "scores": scores_rel,
        "my_rank": my_rank,
        "score_diffs_from_self": [s - scores_rel[0] for s in scores_rel],
        "reach": v["reach"],
        "facing_riichi": _is_facing_riichi(f),
        "dora_indicators": dora_indicators,
        "dora_tiles": dora_tiles,
        "dora_count": dora_count,
        "hand": v["cards"],
        "drawn": v["cards"][-1] if v.get("drawn") else None,
        "melds": v["melds"],
        "melds_readable": melds_readable,
        "rivers": v["rivers"],
        "rivers_readable": rivers_readable,
        "visible_remaining": _visible_remaining_map(seen_counts),
        "incoming": v.get("incoming"),
        "chosen": chosen,
        "skip": bool(f.get("skip")),
        "input_source": f.get("inputSource"),
        "options": list(v["options"].keys()),
        "waits": waits,
        "hand_analysis": hand_analysis,
        "evaluation": {
            "category": qcat,
            "study_bucket": _study_bucket(qcat),
            "facing_riichi": _is_facing_riichi(f),
            "stage1": stage1,
            "stage2_riichi_discard": stage2 if stage2 else None,
            "miai_internal_split": miai_split,
            "miai_vs_pxr_split": miai_vs_pxr_split,
        },
        "models": models,
        "model_sources": model_sources,
        "note": study.get("notes:" + ref, ""),
        "starred": bool(study.get("star:" + ref)),
        "todo": bool(study.get("todo:" + ref)),
    }
    if include_open:
        from handlab import build_wall, frameinfo

        _, known = build_wall(h, (raw.get("decks") or {}).get(str(v["handNo"])))
        copy_f = copy.deepcopy(f)
        frameinfo(h, [copy_f], known, seat)
        res["open_hands"] = copy_f.get("peek", {}).get("hands")
    return res


# ---------------------------------------------------------------------------
# Tool 4: mutate_and_eval
# ---------------------------------------------------------------------------

def tool_mutate_and_eval(args):
    folder = _RECORDS_DIR
    mid = args["match_id"]
    idx = int(args["frame_index"])
    tracks = _norm_tracks(args.get("tracks", "ABCP"), "ABCP")
    compare_baseline = bool(args.get("compare_baseline", True))

    raw = _read_record_json(_find_record(folder, mid))
    mutation = {
        k: args.get(k)
        for k in (
            "score_overrides",
            "score_deltas",
            "honba",
            "kyotaku",
            "dora_marker",
            "dora_indicators",
            "round_wind",
            "kyoku",
            "turn",
            "replace_draw",
            "force_call",
        )
        if args.get(k) is not None
    }
    ctx = _apply_mutation(raw, idx, mutation)
    evals = _eval_tracks(ctx["history"], ctx["seat"], ctx["options"], tracks, drawn=ctx["drawn"])

    res = {
        "match_id": mid,
        "frame_index": idx,
        "origin": ctx["origin"],
        "rule": ctx["rule"],
        "mutation": mutation,
        "state": {
            "round": _fmt_round_zh(ctx["round_wind"], ctx["kyoku"]),
            "honba": ctx["honba"],
            "kyotaku": ctx["kyotaku"],
            "scores": ctx["scores_rel"],
            "dora_indicators": ctx["dora_indicators"],
            "dora_tiles": [_dora_from_indicator(d) for d in ctx["dora_indicators"]],
            "left": ctx["left"],
        },
        "hand": ctx["hand"],
        "drawn": ctx["drawn"],
        "options": list(ctx["options"].keys()),
        "top_picks": _top_pick_summary(evals),
        "models": evals,
    }

    if compare_baseline:
        f = raw["frames"][idx]
        base_top = {}
        for b in "ABC":
            if b in tracks and b in (f.get("models") or {}):
                dist = _format_miai_dist(f["models"][b], set(f["view"]["options"]))
                if isinstance(dist, list) and dist:
                    base_top[f"Miai {b}"] = {"action": dist[0]["action"], "prob": dist[0]["prob"]}
        if "P" in tracks:
            pxr_rows = _load_pxr_rows(folder, raw)
            if pxr_rows is not None:
                pdist = _format_pxr_dist(pxr_rows[idx])
                if pdist:
                    base_top["PxR"] = {"action": pdist[0]["action"], "prob": pdist[0]["prob"]}
        flips = []
        for mname, binfo in base_top.items():
            cur = res["top_picks"].get(mname)
            if isinstance(cur, dict) and cur.get("action") and cur["action"] != binfo["action"]:
                flips.append({"model": mname, "from": binfo["action"], "to": cur["action"]})
        res["baseline_top_picks"] = base_top
        res["top_pick_flips"] = flips

    return res


# ---------------------------------------------------------------------------
# Tool 5: create_custom_position
# ---------------------------------------------------------------------------

def tool_create_custom_position(args):
    """Synthesize a valid seat-visible MJAI state from structured JSON and evaluate it."""
    from handlab import shape

    raw_hand = args.get("hand")
    if not isinstance(raw_hand, list) or not raw_hand:
        raise ValueError("hand must be a non-empty list of tile strings")
    hand = [_norm_tile(t) for t in raw_hand]

    round_wind = str(args.get("round_wind", "E")).upper()
    if round_wind not in WINDS:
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
    if not isinstance(scores_rel, list) or len(scores_rel) != 4:
        raise ValueError("scores must have 4 integers")
    scores_rel = [int(v) for v in scores_rel]

    dora_markers = [_norm_tile(t) for t in (args.get("dora_markers") or [args.get("dora_marker", "1m")])]
    discards_rel = args.get("discards") or [[], [], [], []]
    melds_rel = args.get("melds") or [[], [], [], []]
    riichi_rel = [bool(x) for x in (args.get("riichi") or [False, False, False, False])]
    if len(discards_rel) != 4 or len(melds_rel) != 4 or len(riichi_rel) != 4:
        raise ValueError("discards, melds, and riichi must each be lists of length 4")
    incoming = args.get("incoming")
    drawn = _norm_tile(args["drawn"]) if args.get("drawn") else None
    tracks = _norm_tracks(args.get("tracks", "ABCP"), "ABCP")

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
                raise ValueError(
                    f"For a discard decision with {len(own_melds)} melds, hand must have {expected_wait + 1} tiles"
                )
            drawn = hand[-1]

    # Parse rivers & validate global tile counts (<=4 per base tile, <=1 per red five).
    parsed_rivers = []
    all_visible = list(hand) + list(dora_markers)
    for rel_s in range(4):
        row = []
        for item in discards_rel[rel_s]:
            if isinstance(item, dict):
                tp = _norm_tile(item["pai"])
                row.append((tp, bool(item.get("riichi")), bool(item.get("tsumogiri"))))
            else:
                s = str(item)
                tp = _norm_tile(s.rstrip("*"))
                row.append((tp, s.endswith("*"), False))
            all_visible.append(tp)
        parsed_rivers.append(row)

    norm_melds_rel = []
    for rel_s in range(4):
        m_row = []
        for m in melds_rel[rel_s]:
            mtype = m["type"]
            cons = [_norm_tile(c) for c in m.get("consumed", [])]
            mpai = _norm_tile(m["pai"]) if m.get("pai") else None
            madded = _norm_tile(m["added"]) if m.get("added") else None
            if mtype == "kakan":
                # Support both MJAI-style ({pai: added, consumed: [t,t,t]}) and Queyan-style ({pai: pon_pai, consumed: [t,t], added: added})
                if len(cons) == 3:
                    added_t = madded or mpai
                    if not added_t:
                        raise ValueError("kakan meld requires 'pai' or 'added' for the 4th tile")
                    pon_pai = cons[0]
                    pon_cons = cons[1:]
                    kakan_cons = list(cons)
                elif len(cons) == 2 and mpai:
                    pon_pai = mpai
                    pon_cons = list(cons)
                    added_t = madded or mpai
                    kakan_cons = list(cons) + [mpai]
                else:
                    raise ValueError(f"Invalid kakan meld format: {m!r}")
                all_visible.extend(pon_cons)
                all_visible.append(pon_pai)
                all_visible.append(added_t)
                m_row.append(
                    {
                        "type": "kakan",
                        "consumed": pon_cons,
                        "pai": pon_pai,
                        "added": added_t,
                        "kakan_consumed": kakan_cons,
                        "from": int(m.get("from", 3)),
                    }
                )
            else:
                all_visible.extend(cons)
                if mpai:
                    all_visible.append(mpai)
                if madded:
                    all_visible.append(madded)
                m_row.append(
                    {
                        "type": mtype,
                        "consumed": cons,
                        "pai": mpai,
                        "added": madded,
                        "from": int(m.get("from", 3)),
                    }
                )
        norm_melds_rel.append(m_row)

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

    # Pick neutral spare tiles (count < 4) for padding if own_melds or unflagged riichi need a tile
    def take_spare_tile():
        for t in ALL_TILES:
            if base_counts[t] < 4:
                base_counts[t] += 1
                return t
        raise ValueError("No spare tiles remaining to construct synthetic prefix")

    # Build a guaranteed 13-tile initial hand for viewer seat
    standing = hand[:-1] if drawn else list(hand)
    init_own = list(standing)
    meld_discards_needed = []
    for m in norm_melds_rel[0]:
        init_own.extend(m["consumed"])
        if m["type"] in ("chi", "pon", "kakan"):
            # Each chi/pon/kakan reduces hand size by 3 after the post-call discard (2 consumed + 1 discarded)
            if len(init_own) < 13:
                spare = take_spare_tile()
                init_own.append(spare)
                meld_discards_needed.append(spare)
    while len(init_own) < 13:
        spare = take_spare_tile()
        init_own.append(spare)
        meld_discards_needed.append(spare)
    start_hand = init_own[:13]
    extra_draws = init_own[13:]

    # Determine which seats will emit reach_accepted so start_kyoku scores & kyotaku match requested current state
    will_riichi = [
        riichi_rel[rel_s] or any(is_ri for _, is_ri, _ in parsed_rivers[rel_s])
        for rel_s in range(4)
    ]
    abs_scores = [0] * 4
    for rel_i, val in enumerate(scores_rel):
        abs_scores[(seat + rel_i) % 4] = val + (1000 if will_riichi[rel_i] else 0)
    start_kyotaku = max(0, kyotaku - sum(1 for x in will_riichi if x))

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
            "kyotaku": start_kyotaku,
            "oya": oya,
            "scores": abs_scores,
            "tehais": tehais,
        },
    ]

    # Emit melds cleanly (with valid preceding discard for open calls)
    dora_idx = 1
    for rel_s in range(4):
        abs_s = (seat + rel_s) % 4
        for m in norm_melds_rel[rel_s]:
            mtype = m["type"]
            if mtype == "ankan":
                if rel_s == 0:
                    dp = extra_draws.pop(0) if extra_draws else take_spare_tile()
                    history.append({"type": "tsumo", "actor": abs_s, "pai": dp})
                else:
                    history.append({"type": "tsumo", "actor": abs_s, "pai": "?"})
                history.append({"type": "ankan", "actor": abs_s, "consumed": m["consumed"]})
                if dora_idx < len(dora_markers):
                    history.append({"type": "dora", "dora_marker": dora_markers[dora_idx]})
                    dora_idx += 1
                # Replacement draw + discard to keep hand size consistent
                rep = extra_draws.pop(0) if (rel_s == 0 and extra_draws) else take_spare_tile()
                history.append({"type": "tsumo", "actor": abs_s, "pai": rep if rel_s == 0 else "?"})
                history.append({"type": "dahai", "actor": abs_s, "pai": rep, "tsumogiri": True})
            elif mtype in ("chi", "pon", "daiminkan"):
                target_abs = (abs_s + m["from"]) % 4
                # Target discards the called tile first
                history.append({"type": "tsumo", "actor": target_abs, "pai": "?"})
                history.append({"type": "dahai", "actor": target_abs, "pai": m["pai"], "tsumogiri": True})
                history.append(
                    {
                        "type": mtype,
                        "actor": abs_s,
                        "target": target_abs,
                        "pai": m["pai"],
                        "consumed": m["consumed"],
                    }
                )
                if mtype == "daiminkan":
                    if dora_idx < len(dora_markers):
                        history.append({"type": "dora", "dora_marker": dora_markers[dora_idx]})
                        dora_idx += 1
                    rep = extra_draws.pop(0) if (rel_s == 0 and extra_draws) else take_spare_tile()
                    history.append({"type": "tsumo", "actor": abs_s, "pai": rep if rel_s == 0 else "?"})
                    history.append({"type": "dahai", "actor": abs_s, "pai": rep, "tsumogiri": True})
                else:
                    post_cut = meld_discards_needed.pop(0) if (rel_s == 0 and meld_discards_needed) else take_spare_tile()
                    history.append({"type": "dahai", "actor": abs_s, "pai": post_cut, "tsumogiri": False})
            elif mtype == "kakan":
                target_abs = (abs_s + m["from"]) % 4
                history.append({"type": "tsumo", "actor": target_abs, "pai": "?"})
                history.append({"type": "dahai", "actor": target_abs, "pai": m["pai"], "tsumogiri": True})
                history.append(
                    {
                        "type": "pon",
                        "actor": abs_s,
                        "target": target_abs,
                        "pai": m["pai"],
                        "consumed": m["consumed"][:2],
                    }
                )
                post_cut = meld_discards_needed.pop(0) if (rel_s == 0 and meld_discards_needed) else take_spare_tile()
                history.append({"type": "dahai", "actor": abs_s, "pai": post_cut, "tsumogiri": False})
                added = m["added"] or m["pai"]
                history.append({"type": "tsumo", "actor": abs_s, "pai": added if rel_s == 0 else "?"})
                history.append(
                    {
                        "type": "kakan",
                        "actor": abs_s,
                        "pai": added,
                        "consumed": m.get("kakan_consumed") or (m["consumed"] + [m["pai"]]),
                    }
                )
                if dora_idx < len(dora_markers):
                    history.append({"type": "dora", "dora_marker": dora_markers[dora_idx]})
                    dora_idx += 1
                rep = extra_draws.pop(0) if (rel_s == 0 and extra_draws) else take_spare_tile()
                history.append({"type": "tsumo", "actor": abs_s, "pai": rep if rel_s == 0 else "?"})
                history.append({"type": "dahai", "actor": abs_s, "pai": rep, "tsumogiri": True})

    while dora_idx < len(dora_markers):
        history.append({"type": "dora", "dora_marker": dora_markers[dora_idx]})
        dora_idx += 1

    # Replay rivers round-robin starting from dealer
    max_len = max((len(r) for r in parsed_rivers), default=0)
    riichi_done = [False] * 4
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

    # Reflect any riichi[rel_s] == True that had no '*' marker in discards
    for rel_s in range(4):
        if riichi_rel[rel_s] and not riichi_done[rel_s]:
            abs_s = (seat + rel_s) % 4
            ri_pai = take_spare_tile()
            history.append({"type": "tsumo", "actor": abs_s, "pai": ri_pai if rel_s == 0 else "?"})
            history.append({"type": "reach", "actor": abs_s})
            history.append({"type": "dahai", "actor": abs_s, "pai": ri_pai, "tsumogiri": True})
            history.append({"type": "reach_accepted", "actor": abs_s})
            riichi_done[rel_s] = True

    # Count wall tiles left accurately
    draws_so_far = sum(1 for ev in history[2:] if ev.get("type") == "tsumo")
    total_kans = sum(1 for ev in history[2:] if ev.get("type") in ("ankan", "daiminkan", "kakan"))
    own_river_bases = {_base(p) for p, _, _ in parsed_rivers[0]}
    seat_wind = WINDS[(seat - oya) % 4]

    options = {}
    if incoming:
        from_rel = int(incoming.get("from", 3)) % 4
        if from_rel == 0:
            raise ValueError("incoming.from must be 1 (right), 2 (across), or 3 (left)")
        inc_pai = _norm_tile(incoming["pai"])
        inc_abs = (seat + from_rel) % 4
        history.append({"type": "tsumo", "actor": inc_abs, "pai": "?"})
        history.append(
            {
                "type": "dahai",
                "actor": inc_abs,
                "pai": inc_pai,
                "tsumogiri": bool(incoming.get("tsumogiri", False)),
            }
        )
        options["none"] = {"type": "none", "actor": 0}
        # Ron (hora) candidate (legal even while under riichi; respects own-river furiten)
        try:
            if _has_ron_yaku(
                standing=standing,
                inc_pai=inc_pai,
                own_melds=norm_melds_rel[0],
                is_riichi=riichi_done[0],
                round_wind=round_wind,
                seat_wind=seat_wind,
                dora_indicators=dora_markers,
                own_river_bases=own_river_bases,
            ):
                options["hora"] = {"type": "hora", "actor": 0, "target": from_rel, "pai": inc_pai}
        except Exception:
            pass
        # Pon & daiminkan candidates
        matching = [t for t in standing if _base(t) == _base(inc_pai)]
        if len(matching) >= 2 and not riichi_done[0]:
            combos = set()
            for i in range(len(matching)):
                for j in range(i + 1, len(matching)):
                    combos.add(tuple(sorted([matching[i], matching[j]])))
            for pair in sorted(combos):
                options[f"pon:{','.join(pair)}"] = {
                    "type": "pon",
                    "actor": 0,
                    "target": from_rel,
                    "pai": inc_pai,
                    "consumed": list(pair),
                }
            if len(matching) == 3 and (70 - draws_so_far - 1) >= 1 and total_kans < 4:
                cons = sorted(matching)
                options[f"daiminkan:{','.join(cons)}"] = {
                    "type": "daiminkan",
                    "actor": 0,
                    "target": from_rel,
                    "pai": inc_pai,
                    "consumed": cons,
                }
        # Chi candidates from kamicha (from_rel == 3)
        if from_rel == 3 and not riichi_done[0] and len(inc_pai) >= 2 and inc_pai[1] in "mps":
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
                        options[f"chi:{','.join(pair)}"] = {
                            "type": "chi",
                            "actor": 0,
                            "target": 3,
                            "pai": inc_pai,
                            "consumed": list(pair),
                        }
    else:
        history.append({"type": "tsumo", "actor": seat, "pai": drawn})
        left_tiles = max(0, 70 - (draws_so_far + 1))
        options = _recompute_discard_options(
            hand=hand,
            drawn=drawn,
            own_melds=norm_melds_rel[0],
            is_riichi=riichi_done[0],
            self_score=scores_rel[0],
            left_tiles=left_tiles,
            total_kans=total_kans,
            round_wind=round_wind,
            seat_wind=seat_wind,
            dora_indicators=dora_markers,
        )

    # Shanten, ukeire, waits, and dora tiles
    hand_analysis = _calc_hand_analysis(hand, norm_melds_rel[0], base_counts, own_river_bases, options=options)
    waits_by_cut = {}
    if not incoming:
        for t in dict.fromkeys(hand):
            after = list(hand)
            after.remove(t)
            ws = shape(after, norm_melds_rel[0])
            if ws:
                waits_by_cut[t] = ws
    else:
        ws = shape(standing, norm_melds_rel[0])
        if ws:
            waits_by_cut["standing"] = ws

    dora_tiles = [_dora_from_indicator(d) for d in dora_markers]
    evals = _eval_tracks(history, seat, options, tracks, drawn=drawn)
    return {
        "round": _fmt_round_zh(round_wind, kyoku),
        "honba": honba,
        "kyotaku": kyotaku,
        "scores": scores_rel,
        "dora_indicators": dora_markers,
        "dora_tiles": dora_tiles,
        "dora_count": _count_dora(hand, norm_melds_rel[0], dora_tiles),
        "hand": hand,
        "drawn": drawn,
        "incoming": incoming,
        "options": list(options.keys()),
        "waits": waits_by_cut,
        "hand_analysis": hand_analysis,
        "top_picks": _top_pick_summary(evals),
        "models": evals,
    }


# ---------------------------------------------------------------------------
# Tool 6: get_career_stats
# ---------------------------------------------------------------------------

def _empty_bucket_acc():
    return {
        "decisions": 0,
        "hits": 0,
        "blunder_1pct": 0,
        "blunder_5pct": 0,
        "blunder_10pct": 0,
        "credit": 0.0,
        "pt_loss_sum": 0.0,
        "blunder_loss_sum": 0.0,
    }


def _finalize_bucket(acc, is_pxr=False, games_scored=None):
    n = acc["decisions"]
    if n == 0:
        return {
            "decisions": 0,
            "agreement_rate": None,
            "top_pick_rate": None,
            "blunder_1pct_rate": None,
            "blunder_5pct_rate": None,
            "blunder_10pct_rate": None,
            "mean_pt_loss": None,
        }
    out = {
        "decisions": n,
        "agreement_rate": round(acc["credit"] / n, 6),
        "top_pick_rate": round(acc["hits"] / n, 6),
        "blunder_1pct_rate": round(acc["blunder_1pct"] / n, 6),
        "blunder_5pct_rate": round(acc["blunder_5pct"] / n, 6),
        "blunder_10pct_rate": round(acc["blunder_10pct"] / n, 6),
        "blunder_1pct_count": acc["blunder_1pct"],
        "blunder_5pct_count": acc["blunder_5pct"],
        "blunder_10pct_count": acc["blunder_10pct"],
        "mean_pt_loss": None if is_pxr else round(acc["pt_loss_sum"] / n, 4),
    }
    if games_scored is not None:
        out["games_scored"] = games_scored
        out["blunder_loss_per_game"] = (
            None if (is_pxr or games_scored == 0) else round(acc["blunder_loss_sum"] / games_scored, 3)
        )
    return out


def _merge_bucket_acc(dst, src):
    dst["decisions"] += src["decisions"]
    dst["hits"] += src["hits"]
    dst["blunder_1pct"] += src["blunder_1pct"]
    dst["blunder_5pct"] += src["blunder_5pct"]
    dst["blunder_10pct"] += src["blunder_10pct"]
    dst["credit"] += src["credit"]
    dst["pt_loss_sum"] += src["pt_loss_sum"]
    dst["blunder_loss_sum"] += src["blunder_loss_sum"]


def _build_record_analytics(folder, mid, file_path, st):
    """Parse one record file (+ optional PxR cache) into compact cached stats & decision rows."""
    raw = _read_record_json(file_path)
    frames = raw.get("frames") or []
    results = raw.get("results") or []
    origin = _record_origin(raw)
    at = int(raw.get("at") or st.st_mtime)
    end = results[-1] if results else {}
    rk = int((end.get("ranks") or [0])[0] or 0)
    sc = int((end.get("scores") or [0])[0] or 0)

    # Also warm _LIST_META_CACHE for free while raw is in memory
    _, pxr_path_str = _get_list_meta(folder, file_path, st=st, raw=raw)
    pxr_sig = _stat_sig(pxr_path_str)
    pxr_rows = None
    if pxr_sig[1] >= 0:
        try:
            loaded = json.loads(Path(pxr_path_str).read_text("utf8"))
            if isinstance(loaded, list) and len(loaded) == len(frames):
                pxr_rows = loaded
        except Exception:
            pxr_rows = None

    life = _tally_game(raw) if results else {}

    def _new_model_buckets():
        return {
            b: {
                "overall": _empty_bucket_acc(),
                "by_study": {k: _empty_bucket_acc() for k in ("riichi", "call", "push_fold", "discard", "hora")},
                "by_queyan": {},
            }
            for b in "ABCP"
        }

    career_all = _new_model_buckets()
    career_manual = _new_model_buckets()
    decisions = []

    for fi, fr in enumerate(frames):
        v = fr.get("view") or {}
        chosen = fr.get("chosen") or ""
        is_manual = fr.get("inputSource") == "manual"
        facing_ri = _is_facing_riichi(fr)
        cuts = (False, True) if chosen.startswith("reach_dahai") else (False,)
        for cut in cuts:
            qcat = _queyan_category(fr, cut)
            scat = _study_bucket(qcat)

            step_evals = {}
            for b in "ABC":
                ev = _miai_eval_stage(fr, b, cut)
                if ev:
                    step_evals[b] = ev
            if pxr_rows is not None and fi < len(pxr_rows):
                ev_p = _pxr_eval_stage(fr, pxr_rows[fi], cut)
                if ev_p:
                    step_evals["P"] = ev_p

            if not step_evals:
                continue

            for b, ev in step_evals.items():
                buckets_list = (career_all[b], career_manual[b]) if is_manual else (career_all[b],)
                for bkt in buckets_list:
                    targets = [
                        bkt["overall"],
                        bkt["by_study"][scat],
                        bkt["by_queyan"].setdefault(qcat, _empty_bucket_acc()),
                    ]
                    if facing_ri:
                        targets.append(bkt["by_study"]["push_fold"])
                    for acc in targets:
                        acc["decisions"] += 1
                        acc["hits"] += int(ev["top_pick"])
                        acc["blunder_1pct"] += int(ev["blunder_1pct"])
                        acc["blunder_5pct"] += int(ev["blunder_5pct"])
                        acc["blunder_10pct"] += int(ev["blunder_10pct"])
                        acc["credit"] += ev["agreement"]
                        if ev["pt_loss"] is not None:
                            acc["pt_loss_sum"] += ev["pt_loss"]
                            if ev["blunder_1pct"]:
                                acc["blunder_loss_sum"] += ev["pt_loss"]

            # Store compact decision row with exact split-gap probabilities across best actions
            all_bests = {ev["best"] for ev in step_evals.values()}
            compact_evals = {}
            for b, ev in step_evals.items():
                out_map = ev["out"]
                compact_evals[b] = {
                    "played": ev["played"],
                    "played_prob": ev["played_prob"],
                    "best": ev["best"],
                    "best_prob": ev["best_prob"],
                    "agreement": ev["agreement"],
                    "top_pick": ev["top_pick"],
                    "blunder_1pct": ev["blunder_1pct"],
                    "blunder_5pct": ev["blunder_5pct"],
                    "blunder_10pct": ev["blunder_10pct"],
                    "pt_loss": ev["pt_loss"],
                    "p_for_bests": {act: out_map.get(act, {}).get("p", 0.0) for act in all_bests},
                }

            decisions.append(
                {
                    "fi": fi,
                    "cut": cut,
                    "round": v.get("round"),
                    "honba": v.get("honba"),
                    "turn": v.get("turn"),
                    "scores": v.get("scores"),
                    "qcat": qcat,
                    "scat": scat,
                    "facing_ri": facing_ri,
                    "input_source": fr.get("inputSource"),
                    "evals": compact_evals,
                }
            )

    summary = {
        "id": mid,
        "origin": origin,
        "at": at,
        "rank": rk,
        "score": sc,
        "has_results": bool(results),
        "has_frames": bool(frames),
        "life": life,
        "career_all": career_all,
        "career_manual": career_manual,
        "decisions": decisions,
    }
    return pxr_path_str, pxr_sig, summary


def _get_record_analytics(folder, mid, file_path, st=None):
    """Return thread-safe mtime/size-validated per-record analytics (invalidates on record OR pxr change)."""
    folder_str = str(folder.resolve())
    file_str = str(file_path.resolve())
    cache_key = (folder_str, file_str)
    if st is None:
        st = file_path.stat()
    rec_sig = (st.st_mtime_ns, st.st_size)

    with _CACHE_LOCK:
        cached = _ANALYTICS_CACHE.get(cache_key)
        if cached is not None and cached[0] == rec_sig[0] and cached[1] == rec_sig[1]:
            pxr_path_str = cached[2]
            if _stat_sig(pxr_path_str) == (cached[3], cached[4]):
                _ANALYTICS_CACHE.move_to_end(cache_key)
                return cached[5]

    pxr_path_str, pxr_sig, summary = _build_record_analytics(folder, mid, file_path, st)
    with _CACHE_LOCK:
        _lru_put(
            _ANALYTICS_CACHE,
            cache_key,
            (rec_sig[0], rec_sig[1], pxr_path_str, pxr_sig[0], pxr_sig[1], summary),
            _MAX_CACHE_ENTRIES,
        )
    return summary


def tool_get_career_stats(args):
    folder = _RECORDS_DIR
    origin_filter = (args.get("origin") or "all").lower()
    model_arg = str(args.get("model") or "ABCP").upper()
    if model_arg == "ALL":
        models_sel = "ABCP"
    else:
        models_sel = "".join(b for b in "ABCP" if b in model_arg) or "ABCP"
    last_n = args.get("last_n")
    if last_n is not None:
        last_n = max(1, int(last_n))
    manual_only = bool(args.get("manual_only", False))
    include_game_stats = bool(args.get("include_game_stats", True))

    dir_pairs = _archive_dirs(folder)
    source_to_dir = {src: d for src, d in dir_pairs}
    index = _get_record_index()
    scanned, _ = index.scan(dir_pairs, origin=origin_filter)

    if origin_filter == "all":
        present_by_dir = {str(d.resolve()): set() for _, d in dir_pairs if d.is_dir()}
        for entry in scanned:
            d = source_to_dir.get(entry["source"])
            if d is not None:
                present_by_dir.setdefault(str(d.resolve()), set()).add(str((d / f"{entry['id']}.json").resolve()))
        _prune_deleted_cache_entries(present_by_dir)

    candidates = [e for e in scanned if e.get("frames", 0) > 0 and e.get("hands", 0) > 0]
    candidates.sort(key=lambda e: (e["at"], e["id"]))
    total_available = len(candidates)
    if last_n is not None and len(candidates) > last_n:
        candidates = candidates[-last_n:]

    overall = {b: _empty_bucket_acc() for b in models_sel}
    games_scored = {b: 0 for b in models_sel}
    by_study_cat = {
        b: {k: _empty_bucket_acc() for k in ("riichi", "call", "push_fold", "discard", "hora")}
        for b in models_sel
    }
    by_queyan_cat = {b: {} for b in models_sel}
    per_game_metrics = {b: [] for b in models_sel}

    places = [0, 0, 0, 0]
    rank_sum = 0
    score_sum = 0
    streak = 0
    best_non4_streak = 0
    origin_counts = Counter()
    life = Counter()
    analyzed = 0

    for entry in candidates:
        mid = entry["id"]
        f = source_to_dir[entry["source"]] / f"{mid}.json"
        try:
            ana = _get_record_analytics(folder, mid, f)
        except Exception:
            continue
        if not ana["has_results"] or not ana["has_frames"]:
            continue

        analyzed += 1
        origin_counts[ana["origin"]] += 1
        rk = ana["rank"]
        sc = ana["score"]
        if 1 <= rk <= 4:
            places[rk - 1] += 1
            rank_sum += rk
            streak = 0 if rk == 4 else (streak + 1)
            if streak > best_non4_streak:
                best_non4_streak = streak
        score_sum += sc
        if include_game_stats:
            life.update(ana["life"])

        career_src = ana["career_manual"] if manual_only else ana["career_all"]
        for b in models_sel:
            bkt = career_src[b]
            g_acc = bkt["overall"]
            if g_acc["decisions"] > 0:
                games_scored[b] += 1
                per_game_metrics[b].append(g_acc)
                _merge_bucket_acc(overall[b], g_acc)
                for scat, sacc in bkt["by_study"].items():
                    if sacc["decisions"] > 0:
                        _merge_bucket_acc(by_study_cat[b][scat], sacc)
                for qcat, qacc in bkt["by_queyan"].items():
                    if qacc["decisions"] > 0:
                        _merge_bucket_acc(by_queyan_cat[b].setdefault(qcat, _empty_bucket_acc()), qacc)

    models_out = {}
    for b in models_sel:
        is_pxr = b == "P"
        mname = "PxR" if is_pxr else f"Miai {b}"
        entry_out = _finalize_bucket(overall[b], is_pxr=is_pxr, games_scored=games_scored[b])
        entry_out["by_category"] = {
            k: _finalize_bucket(v, is_pxr=is_pxr) for k, v in by_study_cat[b].items()
        }
        entry_out["by_queyan_category"] = {
            k: _finalize_bucket(v, is_pxr=is_pxr) for k, v in sorted(by_queyan_cat[b].items())
        }
        gm = per_game_metrics[b]
        if len(gm) >= 6:
            half = len(gm) // 2
            prev_acc = _empty_bucket_acc()
            rec_acc = _empty_bucket_acc()
            for g in gm[:half]:
                _merge_bucket_acc(prev_acc, g)
            for g in gm[half:]:
                _merge_bucket_acc(rec_acc, g)
            prev_f = _finalize_bucket(prev_acc, is_pxr=is_pxr, games_scored=half)
            rec_f = _finalize_bucket(rec_acc, is_pxr=is_pxr, games_scored=len(gm) - half)
            entry_out["trend_second_vs_first_half"] = {
                "first_half_games": half,
                "second_half_games": len(gm) - half,
                "agreement_delta": round(rec_f["agreement_rate"] - prev_f["agreement_rate"], 6),
                "top_pick_delta": round(rec_f["top_pick_rate"] - prev_f["top_pick_rate"], 6),
                "blunder_1pct_delta": round(rec_f["blunder_1pct_rate"] - prev_f["blunder_1pct_rate"], 6),
                "mean_pt_loss_delta": None
                if is_pxr
                else round(rec_f["mean_pt_loss"] - prev_f["mean_pt_loss"], 4),
            }
        models_out[mname] = entry_out

    n_games = analyzed
    out = {
        "filters": {
            "origin": origin_filter,
            "models": models_sel,
            "last_n": last_n,
            "manual_only": manual_only,
        },
        "total_matching_records": total_available,
        "games_analyzed": n_games,
        "origins": dict(origin_counts),
        "models": models_out,
    }

    if include_game_stats and n_games > 0:
        ky = life["hands"]
        out["game_stats"] = {
            "games": n_games,
            "hands": ky,
            "avg_rank": round(rank_sum / n_games, 3) if rank_sum else None,
            "avg_final_score": round(score_sum / n_games, 1),
            "placements": {
                "1st": places[0],
                "2nd": places[1],
                "3rd": places[2],
                "4th": places[3],
                "1st_rate": round(places[0] / n_games, 4),
                "top2_rate": round((places[0] + places[1]) / n_games, 4),
                "4th_rate": round(places[3] / n_games, 4),
            },
            "longest_non_4th_streak": best_non4_streak,
            "win_rate": round(life["win"] / ky, 4) if ky else None,
            "deal_in_rate": round(life["deal_in"] / ky, 4) if ky else None,
            "riichi_rate": round(life["riichi"] / ky, 4) if ky else None,
            "call_rate": round(life["call"] / ky, 4) if ky else None,
            "draw_rate": round(life["draw"] / ky, 4) if ky else None,
            "tsumo_share_of_wins": round(life["tsumo"] / life["win"], 4) if life["win"] else None,
            "riichi_win_rate": round(life["riichi_win"] / life["riichi"], 4) if life["riichi"] else None,
            "open_win_rate": round(life["open_win"] / life["call"], 4) if life["call"] else None,
            "open_deal_in_rate": round(life["open_deal_in"] / life["call"], 4) if life["call"] else None,
            "avg_win_gain": round(life["win_gain"] / life["win"], 1) if life["win"] else None,
            "avg_deal_in_cost": round(life["deal_in_cost"] / life["deal_in"], 1) if life["deal_in"] else None,
        }
    return out


# ---------------------------------------------------------------------------
# Tool 7: find_decisions
# ---------------------------------------------------------------------------

def tool_find_decisions(args):
    folder = _RECORDS_DIR
    mode = str(args.get("mode") or "blunders").lower()
    valid_modes = ("all", "blunders", "high_loss", "miai_split", "miai_vs_pxr", "push_fold")
    if mode not in valid_modes:
        raise ValueError(f"Invalid mode {mode!r}; expected one of {valid_modes}")

    only_id = args.get("match_id")
    if only_id is not None and not re.fullmatch(r"[0-9a-f]{12}", str(only_id)):
        raise ValueError("match_id must be a 12-char lowercase hex string")
    origin_filter = (args.get("origin") or "all").lower()
    model_sel = str(args.get("model") or ("ANY" if mode == "blunders" else "C")).upper()
    if model_sel not in ("A", "B", "C", "P", "ANY"):
        raise ValueError("model must be 'A', 'B', 'C', 'P', or 'ANY'")
    category_filter = (args.get("category") or "").lower()
    max_prob = args.get("max_prob")
    if max_prob is not None:
        max_prob = float(max_prob)
    elif mode == "blunders":
        max_prob = 0.01
    min_pt_loss = args.get("min_pt_loss")
    if min_pt_loss is not None:
        min_pt_loss = float(min_pt_loss)
    elif mode == "high_loss":
        min_pt_loss = 0.5
    require_a_vs_c = bool(args.get("require_a_vs_c", False))
    manual_only = bool(args.get("manual_only", False))
    last_n_games = args.get("last_n_games")
    if last_n_games is not None:
        last_n_games = max(1, int(last_n_games))
    sort_by = (args.get("sort_by") or "").lower()
    if not sort_by:
        sort_by = {
            "blunders": "pt_loss",
            "high_loss": "pt_loss",
            "miai_split": "split_gap",
            "miai_vs_pxr": "split_gap",
            "push_fold": "pt_loss",
            "all": "newest",
        }[mode]
    limit = max(1, min(100, int(args.get("limit", 20))))
    offset = max(0, int(args.get("offset", 0)))

    # Collect target record paths via mtime/size-cached RecordIndex
    targets = []
    if only_id:
        f = _find_record(folder, only_id)
        targets.append((only_id, f))
    else:
        dir_pairs = _archive_dirs(folder)
        source_to_dir = {src: d for src, d in dir_pairs}
        index = _get_record_index()
        scanned, _ = index.scan(dir_pairs, origin=origin_filter)
        if origin_filter == "all":
            present_by_dir = {str(d.resolve()): set() for _, d in dir_pairs if d.is_dir()}
            for entry in scanned:
                d = source_to_dir.get(entry["source"])
                if d is not None:
                    present_by_dir.setdefault(str(d.resolve()), set()).add(str((d / f"{entry['id']}.json").resolve()))
            _prune_deleted_cache_entries(present_by_dir)
        valid = [e for e in scanned if e.get("frames", 0) > 0]
        valid.sort(key=lambda e: (e["at"], e["id"]))
        if last_n_games is not None and len(valid) > last_n_games:
            valid = valid[-last_n_games:]
        for entry in valid:
            targets.append((entry["id"], source_to_dir[entry["source"]] / f"{entry['id']}.json"))

    matches = []
    scanned_games = 0

    for mid, f in targets:
        try:
            ana = _get_record_analytics(folder, mid, f)
        except Exception:
            continue
        if not ana["has_frames"]:
            continue
        scanned_games += 1
        origin = ana["origin"]
        at = ana["at"]

        for row in ana["decisions"]:
            if manual_only and row["input_source"] != "manual":
                continue
            facing_ri = row["facing_ri"]
            if mode == "push_fold" and not facing_ri:
                continue
            qcat = row["qcat"]
            scat = row["scat"]
            if category_filter:
                if category_filter == "push_fold":
                    if not facing_ri:
                        continue
                elif category_filter not in (qcat, scat):
                    continue

            evals = row["evals"]
            target_keys = list(evals.keys()) if model_sel == "ANY" else ([model_sel] if model_sel in evals else [])
            if mode not in ("miai_split", "miai_vs_pxr") and not target_keys:
                continue

            split_info = None
            split_gap = 0.0
            if mode == "miai_split":
                miai_keys = [b for b in "ABC" if b in evals]
                if len(miai_keys) < 2:
                    continue
                bests = {b: evals[b]["best"] for b in miai_keys}
                if require_a_vs_c:
                    if "A" not in bests or "C" not in bests or bests["A"] == bests["C"]:
                        continue
                elif len(set(bests.values())) <= 1:
                    continue
                for b1 in miai_keys:
                    act1 = bests[b1]
                    p1 = evals[b1]["p_for_bests"].get(act1, evals[b1]["best_prob"])
                    for b2 in miai_keys:
                        if b1 == b2:
                            continue
                        p2 = evals[b2]["p_for_bests"].get(act1, 0.0)
                        split_gap = max(split_gap, p1 - p2)
                split_info = {
                    f"Miai {b}": {"best": evals[b]["best"], "prob": round(evals[b]["best_prob"], 4)}
                    for b in miai_keys
                }
            elif mode == "miai_vs_pxr":
                if "P" not in evals:
                    continue
                ref_b = model_sel if model_sel in ("A", "B", "C") and model_sel in evals else (
                    "C" if "C" in evals else next((b for b in "ABC" if b in evals), None)
                )
                if not ref_b:
                    continue
                if evals["P"]["best"] == evals[ref_b]["best"]:
                    continue
                act_p = evals["P"]["best"]
                act_m = evals[ref_b]["best"]
                gap1 = evals["P"]["best_prob"] - evals[ref_b]["p_for_bests"].get(act_p, 0.0)
                gap2 = evals[ref_b]["best_prob"] - evals["P"]["p_for_bests"].get(act_m, 0.0)
                split_gap = max(gap1, gap2)
                split_info = {
                    f"Miai {ref_b}": {"best": act_m, "prob": round(evals[ref_b]["best_prob"], 4)},
                    "PxR": {"best": act_p, "prob": round(evals["P"]["best_prob"], 4)},
                }

            check_keys = target_keys if target_keys else list(evals.keys())
            min_p = min(evals[k]["played_prob"] for k in check_keys)
            pt_losses = [evals[k]["pt_loss"] for k in check_keys if evals[k]["pt_loss"] is not None]
            max_loss = max(pt_losses) if pt_losses else 0.0
            mean_loss = (sum(pt_losses) / len(pt_losses)) if pt_losses else 0.0

            if max_prob is not None and min_p >= max_prob:
                continue
            if min_pt_loss is not None and (not pt_losses or max_loss < min_pt_loss):
                continue

            fi = row["fi"]
            item = {
                "match_id": mid,
                "origin": origin,
                "at": at,
                "frame_index": fi,
                "stage": "riichi_discard" if row["cut"] else "stage1",
                "round": row["round"],
                "honba": row["honba"],
                "turn": row["turn"],
                "scores": row["scores"],
                "category": qcat,
                "study_bucket": scat,
                "facing_riichi": facing_ri,
                "chosen": evals[check_keys[0]]["played"],
                "input_source": row["input_source"],
                "max_pt_loss": round(max_loss, 3) if pt_losses else None,
                "mean_pt_loss": round(mean_loss, 3) if pt_losses else None,
                "lowest_played_prob": round(min_p, 6),
                "models": {
                    ("PxR" if k == "P" else f"Miai {k}"): _compact_stage_eval(evals[k])
                    for k in ("A", "B", "C", "P")
                    if k in evals
                },
            }
            if split_info is not None:
                item["split_summary"] = split_info
                item["split_gap"] = round(split_gap, 4)

            matches.append((max_loss, min_p, split_gap, at, fi, item))

    if sort_by == "pt_loss":
        matches.sort(key=lambda x: (-x[0], x[1], -x[3]))
    elif sort_by == "lowest_prob":
        matches.sort(key=lambda x: (x[1], -x[0], -x[3]))
    elif sort_by == "split_gap":
        matches.sort(key=lambda x: (-x[2], -x[0], -x[3]))
    elif sort_by == "newest":
        matches.sort(key=lambda x: (-x[3], -x[4]))
    else:
        raise ValueError("sort_by must be one of: pt_loss, lowest_prob, split_gap, newest")

    page = [x[5] for x in matches[offset : offset + limit]]
    return {
        "mode": mode,
        "scanned_games": scanned_games,
        "total_matches": len(matches),
        "returned": len(page),
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(page) < len(matches),
        "items": page,
    }


# ---------------------------------------------------------------------------
# Tool 8: batch_mutate_and_eval
# ---------------------------------------------------------------------------

def _expand_sweep_scenarios(args):
    scenarios_spec = list(args.get("scenarios") or [])
    sweep = args.get("sweep")
    if sweep:
        if not isinstance(sweep, dict) or "param" not in sweep or "values" not in sweep:
            raise ValueError("sweep must be an object with 'param' and 'values'")
        param = str(sweep["param"])
        values = sweep["values"]
        if not isinstance(values, list) or not values:
            raise ValueError("sweep.values must be a non-empty list")
        for val in values:
            if param == "self_score_delta":
                d = int(val)
                scenarios_spec.append({"label": f"self_score {d:+d}", "score_deltas": d})
            elif param == "score_overrides":
                scenarios_spec.append({"label": f"scores={val}", "score_overrides": val})
            elif param == "honba":
                scenarios_spec.append({"label": f"honba={int(val)}", "honba": int(val)})
            elif param == "kyotaku":
                scenarios_spec.append({"label": f"kyotaku={int(val)}", "kyotaku": int(val)})
            elif param == "dora_marker":
                scenarios_spec.append({"label": f"dora_ind={val}", "dora_marker": str(val)})
            elif param == "replace_draw":
                scenarios_spec.append({"label": f"draw={val}", "replace_draw": str(val)})
            elif param == "turn":
                scenarios_spec.append({"label": f"turn={int(val)}", "turn": int(val)})
            elif param == "force_call":
                scenarios_spec.append({"label": f"call={val}", "force_call": str(val)})
            elif param == "round":
                if isinstance(val, dict):
                    rw = str(val.get("round_wind", "E")).upper()
                    ky = int(val.get("kyoku", 1))
                elif isinstance(val, str) and re.fullmatch(r"[ESWNeswn][1-4]", val.strip()):
                    rw = val.strip()[0].upper()
                    ky = int(val.strip()[1])
                else:
                    raise ValueError(f"Invalid round sweep value: {val!r} (use e.g. 'E1', 'S4', or {{round_wind, kyoku}})")
                scenarios_spec.append({"label": f"{rw}{ky}", "round_wind": rw, "kyoku": ky})
            else:
                raise ValueError(
                    f"Unsupported sweep.param {param!r}; supported: self_score_delta, score_overrides, "
                    "honba, kyotaku, dora_marker, replace_draw, turn, force_call, round"
                )

    if not scenarios_spec:
        raise ValueError("Provide either 'scenarios' (list) or 'sweep' ({param, values})")
    if len(scenarios_spec) > 24:
        raise ValueError("Maximum 24 scenarios per batch_mutate_and_eval call")
    return scenarios_spec


def _lookup_focus_action(dist, focus_key):
    if not isinstance(dist, list) or not dist:
        return None
    if focus_key == "reach":
        ri_rows = [r for r in dist if r["action"].startswith("reach_dahai")]
        if not ri_rows:
            return {"prob": 0.0}
        p_sum = sum(r["prob"] for r in ri_rows)
        best_ri = max(ri_rows, key=lambda r: r["prob"])
        out = {"prob": round(p_sum, 6), "best_riichi_cut": best_ri["action"]}
        if "pt_diff" in best_ri:
            out["pt_diff"] = best_ri["pt_diff"]
        return out
    for r in dist:
        if r["action"] == focus_key:
            out = {"prob": r["prob"]}
            if "pt_diff" in r:
                out["pt_diff"] = r["pt_diff"]
            return out
    return None


def tool_batch_mutate_and_eval(args):
    folder = _RECORDS_DIR
    mid = args["match_id"]
    idx = int(args["frame_index"])
    tracks = _norm_tracks(args.get("tracks", "ABCP"), "ABCP")
    include_baseline = bool(args.get("include_baseline", True))
    top_k = max(1, min(10, int(args.get("top_k", 3))))
    focus_actions = list(args.get("focus_actions") or [])

    raw = _read_record_json(_find_record(folder, mid))
    specs = _expand_sweep_scenarios(args)

    work_items = []
    if include_baseline:
        work_items.append(("baseline", {}, True))
    for i, sp in enumerate(specs):
        if not isinstance(sp, dict):
            raise ValueError(f"Scenario #{i} must be an object")
        label = str(sp.get("label") or f"scenario_{i + 1}")
        mut = {k: v for k, v in sp.items() if k != "label" and v is not None}
        work_items.append((label, mut, False))

    built = []
    errors = {}
    for pos_i, (label, mut, is_base) in enumerate(work_items):
        try:
            ctx = _apply_mutation(raw, idx, mut)
            built.append((pos_i, label, mut, is_base, ctx))
        except Exception as exc:
            errors[pos_i] = (label, mut, is_base, str(exc))

    eval_list = _eval_batch_scenarios([b[4] for b in built], tracks=tracks) if built else []
    eval_by_pos = {b[0]: (b, ev) for b, ev in zip(built, eval_list)}

    base_top = {}
    if include_baseline and 0 in eval_by_pos:
        base_top = _top_pick_summary(eval_by_pos[0][1])

    rows_out = []
    summary_table = []
    for pos_i, (label, mut, is_base) in enumerate(work_items):
        if pos_i in errors:
            rows_out.append({"label": label, "mutation": mut, "error": errors[pos_i][3]})
            summary_table.append({"label": label, "error": errors[pos_i][3]})
            continue

        (_, _, _, _, ctx), evals = eval_by_pos[pos_i]
        tp = _top_pick_summary(evals)
        flips = []
        if not is_base and base_top:
            for mname, binfo in base_top.items():
                cur = tp.get(mname)
                if isinstance(binfo, dict) and isinstance(cur, dict) and binfo.get("action") and cur.get("action"):
                    if cur["action"] != binfo["action"]:
                        flips.append(mname)

        compact_topk = {
            mname: (dist[:top_k] if isinstance(dist, list) else dist)
            for mname, dist in evals.items()
        }
        row_obj = {
            "label": label,
            "is_baseline": is_base,
            "mutation": mut,
            "top_picks": tp,
            "top_k": compact_topk,
            "flipped_vs_baseline": flips,
        }
        if focus_actions:
            row_obj["focus"] = {
                act: {mname: _lookup_focus_action(dist, act) for mname, dist in evals.items()}
                for act in focus_actions
            }
        rows_out.append(row_obj)

        trow = {"label": label}
        for mname, info in tp.items():
            if isinstance(info, dict) and "action" in info:
                trow[mname] = f"{info['action']} ({info['prob'] * 100:.1f}%)"
            elif isinstance(info, dict) and "error" in info:
                trow[mname] = f"ERR: {info['error'][:40]}"
            elif isinstance(info, dict) and info.get("state") == "off":
                trow[mname] = "off"
        if flips:
            trow["flips"] = flips
        summary_table.append(trow)

    f = raw["frames"][idx]
    v = f["view"]
    return {
        "base": {
            "match_id": mid,
            "frame_index": idx,
            "origin": _record_origin(raw),
            "rule": _record_rule(raw),
            "round": v["round"],
            "honba": v["honba"],
            "kyotaku": v["sticks"],
            "turn": v["turn"],
            "scores": v["scores"],
            "dora_indicators": v["dora"],
            "hand": v["cards"],
            "drawn": v["cards"][-1] if v.get("drawn") else None,
            "chosen": f.get("chosen"),
        },
        "tracks": tracks,
        "scenario_count": len(rows_out),
        "summary_table": summary_table,
        "scenarios": rows_out,
    }


# ---------------------------------------------------------------------------
# Tool 9: export_tenhou6
# ---------------------------------------------------------------------------

def tool_export_tenhou6(args):
    folder = _RECORDS_DIR
    mid = args["match_id"]
    hand_index = args.get("hand_index")
    include_url = bool(args.get("include_url", False))
    as_string = bool(args.get("as_string", False))

    raw = _read_record_json(_find_record(folder, mid))
    from tenhou6 import export_tenhou6

    t6 = export_tenhou6(raw)
    total_hands = len(t6.get("log") or [])
    if hand_index is not None:
        hidx = int(hand_index)
        if not (0 <= hidx < total_hands):
            raise ValueError(f"hand_index {hidx} out of range (0..{total_hands - 1})")
        t6 = dict(t6)
        t6["log"] = [t6["log"][hidx]]
        title = list(t6.get("title") or [])
        if title:
            title[0] = f"{title[0]} · Hand #{hidx + 1}"
            t6["title"] = title
        filename = f"queyan-{mid}-hand{hidx + 1}-tenhou6.json"
    else:
        hidx = None
        filename = f"queyan-{mid}-tenhou6.json"

    compact_str = json.dumps(t6, ensure_ascii=False, separators=(",", ":"))
    out = {
        "match_id": mid,
        "origin": _record_origin(raw),
        "rule": _record_rule(raw),
        "total_hands": total_hands,
        "exported_hands": len(t6["log"]),
        "hand_index": hidx,
        "filename": filename,
    }
    if as_string:
        out["tenhou6_json"] = compact_str
    else:
        out["tenhou6"] = t6
    if include_url:
        out["tenhou_url"] = "https://tenhou.net/6/#json=" + urllib.parse.quote(compact_str, safe="")
    return out


# ---------------------------------------------------------------------------
# Tool Registry
# ---------------------------------------------------------------------------

TOOLS = [
    {
        "name": "list_records",
        "description": (
            "List completed Queyan match records (including imported Tenhou/Majsoul/MJAI logs) sorted newest-first, "
            "with origin, rule, players, placement, final score, mark/note counts, and PxR cache status."
        ),
        "annotations": READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 20, "description": "Maximum records to return (1-200)."},
                "offset": {"type": "integer", "default": 0, "description": "Pagination offset (>=0)."},
                "origin": {
                    "type": "string",
                    "default": "all",
                    "enum": ["all", "queyan", "external", "tenhou", "mjsoul", "mjai"],
                    "description": "Filter by record origin.",
                },
                "only_marked": {"type": "boolean", "default": False, "description": "Return only matches with marks or notes."},
            },
        },
    },
    {
        "name": "list_marked_decisions",
        "description": (
            "List user-marked (starred, todo, legacy flagged, or noted) decisions from Queyan's study folder (read-only), "
            "resolved to exact frame indices with Miai C and PxR verdict summaries."
        ),
        "annotations": READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "match_id": {"type": "string", "description": "Optional 12-char lowercase hex match ID filter."},
                "include_notes": {"type": "boolean", "default": True},
                "flag": {
                    "type": "string",
                    "enum": ["star", "todo", "mark", "notes"],
                    "description": "Optional flag filter.",
                },
                "limit": {"type": "integer", "default": 100, "description": "Maximum items to return (1-200)."},
                "offset": {"type": "integer", "default": 0, "description": "Pagination offset."},
            },
        },
    },
    {
        "name": "inspect_decision",
        "description": (
            "Inspect a specific decision frame from a saved match: complete seat-visible state (hand, rivers with "
            "genbutsu safe tiles, melds, dora indicators & actual dora tiles, visible remaining counts, shanten & "
            "per-discard ukeire, furiten, waits), exact Miai A/B/C agreement/pt-loss/blunder metrics (including "
            "two-stage riichi split), PxR evaluation, and optional open hands."
        ),
        "annotations": READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "match_id": {"type": "string", "description": "12-char lowercase hex match ID."},
                "frame_index": {"type": "integer", "description": "0-indexed decision frame index."},
                "tracks": {"type": "string", "default": "ABCP", "description": "Subset of ABCP (case-insensitive)."},
                "include_open_hands": {"type": "boolean", "default": False, "description": "Include all 4 hidden hands for post-mortem audit."},
                "live_eval": {"type": "boolean", "default": False, "description": "Force live recomputation instead of cached evaluations."},
            },
            "required": ["match_id", "frame_index"],
        },
    },
    {
        "name": "mutate_and_eval",
        "description": (
            "Run counterfactual evaluation from a saved decision (respecting Tenhou/Majsoul rules): override scores "
            "or score deltas, honba, kyotaku, dora indicators, round/kyoku, turn, drawn tile, or force a legal chi/pon call, "
            "and compare Miai A/B/C + PxR against the baseline."
        ),
        "annotations": READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "match_id": {"type": "string"},
                "frame_index": {"type": "integer"},
                "score_overrides": {"type": "array", "items": {"type": "integer"}, "description": "4 viewer-relative current scores."},
                "score_deltas": {
                    "description": "Integer delta for viewer score, or array of 4 viewer-relative score deltas.",
                    "oneOf": [{"type": "integer"}, {"type": "array", "items": {"type": "integer"}}],
                },
                "honba": {"type": "integer", "description": "Override honba counter."},
                "kyotaku": {"type": "integer", "description": "Override total riichi sticks currently on table."},
                "dora_marker": {"type": "string", "description": "Replace the first dora indicator tile."},
                "dora_indicators": {"type": "array", "items": {"type": "string"}, "description": "Replace all current dora indicators."},
                "round_wind": {"type": "string", "enum": ["E", "S", "W", "N"], "description": "Override round wind."},
                "kyoku": {"type": "integer", "description": "Override kyoku number (1-4)."},
                "turn": {"type": "integer", "description": "Adjust synthetic turn number (1-18) by padding/trimming neutral cycles."},
                "replace_draw": {"type": "string", "description": "Replacement drawn tile, e.g. '5sr', '4s', 'P'."},
                "force_call": {"type": "string", "description": "Legal call key, e.g. 'pon:4m,4m' or 'chi:6p,7p'."},
                "tracks": {"type": "string", "default": "ABCP"},
                "compare_baseline": {"type": "boolean", "default": True},
            },
            "required": ["match_id", "frame_index"],
        },
    },
    {
        "name": "create_custom_position",
        "description": (
            "Construct a synthetic Riichi Mahjong position from structured JSON (hand, scores, dora, rivers, melds, "
            "riichi, or incoming call tile), validate tile counts, compute shanten/ukeire/waits, and evaluate immediately "
            "with Miai A/B/C and PxR."
        ),
        "annotations": READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "hand": {"type": "array", "items": {"type": "string"}, "description": "Tile list like ['1m','2m','3m','5mr',...] (supports 0m/5mr and 1z..7z/ESWNPFC)."},
                "drawn": {"type": "string", "description": "Optional explicit drawn tile."},
                "round_wind": {"type": "string", "default": "E", "enum": ["E", "S", "W", "N"]},
                "kyoku": {"type": "integer", "default": 1},
                "honba": {"type": "integer", "default": 0},
                "kyotaku": {"type": "integer", "default": 0},
                "seat": {"type": "integer", "default": 0},
                "dealer": {"type": "integer", "default": 0, "description": "Viewer-relative dealer (0=self,1=right,2=across,3=left)."},
                "scores": {"type": "array", "items": {"type": "integer"}, "description": "4 viewer-relative current scores."},
                "dora_markers": {"type": "array", "items": {"type": "string"}},
                "dora_marker": {"type": "string", "description": "Single dora indicator shorthand."},
                "discards": {"type": "array", "description": "4 viewer-relative discard lists; suffix '*' marks riichi declaration."},
                "melds": {"type": "array", "description": "4 viewer-relative meld lists."},
                "riichi": {"type": "array", "items": {"type": "boolean"}},
                "incoming": {"type": "object", "description": "{from: 1|2|3, pai: '8p'} for call response evaluation."},
                "tracks": {"type": "string", "default": "ABCP"},
            },
            "required": ["hand"],
        },
    },
    {
        "name": "get_career_stats",
        "description": (
            "Aggregate career AI review metrics and gameplay stats across saved matches using Queyan's exact formulas: "
            "agreement rate (p[played]/max(p)), top-pick rate, 1%/5%/10% blunder rates, mean pt loss, blunder loss/game, "
            "category breakdowns (riichi, call, push_fold, discard, hora), and first-vs-second-half trend."
        ),
        "annotations": READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "origin": {
                    "type": "string",
                    "default": "all",
                    "enum": ["all", "queyan", "tenhou", "mjsoul", "mjai"],
                    "description": "Filter matches by origin.",
                },
                "model": {
                    "type": "string",
                    "default": "ABCP",
                    "description": "Subset of ABCP (or 'ALL') to aggregate.",
                },
                "last_n": {"type": "integer", "description": "Optional: restrict to the most recent N matching games."},
                "manual_only": {"type": "boolean", "default": False, "description": "Count only manually entered decisions (inputSource=='manual')."},
                "include_game_stats": {"type": "boolean", "default": True, "description": "Include placement, win/deal-in/riichi/call rates."},
            },
        },
    },
    {
        "name": "find_decisions",
        "description": (
            "Search across saved matches for instructive study decisions: blunders (<1%/5%/10%), high pt-loss spots, "
            "Miai A/B/C internal splits (chase-1st vs avoid-4th), Miai vs PxR disagreements, or push/fold decisions facing riichi."
        ),
        "annotations": READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "default": "blunders",
                    "enum": ["blunders", "high_loss", "miai_split", "miai_vs_pxr", "push_fold", "all"],
                },
                "match_id": {"type": "string", "description": "Optional single match ID filter."},
                "origin": {"type": "string", "default": "all", "enum": ["all", "queyan", "tenhou", "mjsoul", "mjai"]},
                "model": {"type": "string", "enum": ["A", "B", "C", "P", "ANY"], "description": "Target model ('ANY' defaults for blunders, 'C' otherwise)."},
                "category": {
                    "type": "string",
                    "enum": ["riichi", "riichi_decision", "riichi_discard", "call", "call_response", "push_fold", "discard", "closed_discard", "open_discard", "hora"],
                },
                "max_prob": {"type": "number", "description": "Maximum played probability filter (defaults to 0.01 in blunders mode)."},
                "min_pt_loss": {"type": "number", "description": "Minimum pt loss filter (defaults to 0.5 in high_loss mode)."},
                "require_a_vs_c": {"type": "boolean", "default": False, "description": "For miai_split mode: require Miai A and Miai C specifically to disagree."},
                "manual_only": {"type": "boolean", "default": False},
                "last_n_games": {"type": "integer", "description": "Scan only the most recent N matching games."},
                "sort_by": {"type": "string", "enum": ["pt_loss", "lowest_prob", "split_gap", "newest"]},
                "limit": {"type": "integer", "default": 20, "description": "Maximum decisions to return (1-100)."},
                "offset": {"type": "integer", "default": 0, "description": "Pagination offset."},
            },
        },
    },
    {
        "name": "batch_mutate_and_eval",
        "description": (
            "Run a controlled sensitivity sweep on one base decision (vary score delta, honba, kyotaku, dora, round, "
            "turn, drawn tile, or forced call in one call) with parallel Miai A/B/C and batched PxR, returning a compact "
            "comparison table and top-pick flip detection."
        ),
        "annotations": READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "match_id": {"type": "string"},
                "frame_index": {"type": "integer"},
                "sweep": {
                    "type": "object",
                    "description": "One-liner parameter sweep: {param: 'self_score_delta'|'score_overrides'|'honba'|'kyotaku'|'dora_marker'|'replace_draw'|'turn'|'force_call'|'round', values: [...]}",
                    "properties": {
                        "param": {"type": "string"},
                        "values": {"type": "array"},
                    },
                    "required": ["param", "values"],
                },
                "scenarios": {
                    "type": "array",
                    "description": "Explicit list of scenario mutation objects (each may include label + mutate_and_eval fields). Max 24 total.",
                    "items": {"type": "object"},
                },
                "focus_actions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional action keys (e.g. ['reach', 'dahai:7p:0']) to track prob & pt_diff across every scenario.",
                },
                "include_baseline": {"type": "boolean", "default": True},
                "tracks": {"type": "string", "default": "ABCP"},
                "top_k": {"type": "integer", "default": 3, "description": "Top actions per model per scenario (1-10)."},
            },
            "required": ["match_id", "frame_index"],
        },
    },
    {
        "name": "export_tenhou6",
        "description": (
            "Export a full saved match or a single hand (hand_index) as standard Tenhou/6 JSON, with optional "
            "tenhou.net/6/#json=... viewer URL."
        ),
        "annotations": READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "match_id": {"type": "string", "description": "12-char lowercase hex match ID."},
                "hand_index": {"type": "integer", "description": "Optional 0-indexed hand number to export only that hand."},
                "include_url": {"type": "boolean", "default": False, "description": "Include ready-to-open https://tenhou.net/6/#json=... URL."},
                "as_string": {"type": "boolean", "default": False, "description": "Return compact JSON string in 'tenhou6_json' instead of nested object."},
            },
            "required": ["match_id"],
        },
    },
]

HANDLERS = {
    "list_records": tool_list_records,
    "list_marked_decisions": tool_list_marked_decisions,
    "inspect_decision": tool_inspect_decision,
    "mutate_and_eval": tool_mutate_and_eval,
    "create_custom_position": tool_create_custom_position,
    "get_career_stats": tool_get_career_stats,
    "find_decisions": tool_find_decisions,
    "batch_mutate_and_eval": tool_batch_mutate_and_eval,
    "export_tenhou6": tool_export_tenhou6,
}


# ---------------------------------------------------------------------------
# JSON-RPC 2.0 / MCP Protocol Handling & Stdio Transport
# ---------------------------------------------------------------------------

def _negotiate_protocol_version(requested):
    if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested
    if isinstance(requested, str) and requested > SUPPORTED_PROTOCOL_VERSIONS[0]:
        return SUPPORTED_PROTOCOL_VERSIONS[0]
    return DEFAULT_PROTOCOL_VERSION


def _handle_single(req):
    if not isinstance(req, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: expected JSON object"}}
    rid = req.get("id")
    if req.get("jsonrpc") != "2.0" or not isinstance(req.get("method"), str):
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32600, "message": "Invalid Request"}}

    method = req["method"]
    # Notifications never receive responses
    if method.startswith("notifications/"):
        return None

    if method == "initialize":
        params = req.get("params") if isinstance(req.get("params"), dict) else {}
        ver = _negotiate_protocol_version(params.get("protocolVersion"))
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": ver,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = req.get("params")
        if not isinstance(params, dict):
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "Invalid params: expected object"}}
        name = params.get("name")
        args = params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(name, str) or name not in HANDLERS:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32602, "message": f"Unknown tool: {name}"},
            }
        if not isinstance(args, dict):
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32602, "message": "Invalid params: arguments must be an object"},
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
            err_body = {"error": str(exc), "error_type": type(exc).__name__, "tool": name}
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(err_body, ensure_ascii=False)}],
                    "isError": True,
                },
            }

    if rid is None:
        return None
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Unsupported method: {method}"}}


def handle_request(req):
    if isinstance(req, list):
        if not req:
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: empty batch"}}
        responses = []
        for item in req:
            resp = _handle_single(item)
            if resp is not None:
                responses.append(resp)
        return responses if responses else None
    return _handle_single(req)


_MAX_STDIO_CONTENT_LENGTH = 16 * 1024 * 1024
_HEADER_LINE_RE = re.compile(rb"^[A-Za-z][A-Za-z0-9-]*\s*:")


def _read_stdio_message(stream):
    """Read one JSON-RPC message from binary stdin; returns (raw_bytes, use_content_length) or (None, False) on EOF."""
    while True:
        line = stream.readline()
        if not line:
            return None, False
        stripped = line.strip()
        if not stripped:
            continue
        if stripped[:1] not in (b"{", b"[") and _HEADER_LINE_RE.match(stripped):
            headers = {}
            cur = stripped
            while cur:
                if b":" in cur:
                    hk, hv = cur.split(b":", 1)
                    headers[hk.strip().lower()] = hv.strip()
                nxt = stream.readline()
                if not nxt or nxt in (b"\r\n", b"\n"):
                    break
                cur = nxt.strip()
            cl_raw = headers.get(b"content-length")
            if cl_raw is None:
                return b"", True
            try:
                length = int(cl_raw)
            except ValueError:
                return b"", True
            if length < 0 or length > _MAX_STDIO_CONTENT_LENGTH:
                return b"", True
            body = stream.read(length) if length > 0 else b""
            if not body and length > 0:
                return None, True
            return body, True
        return stripped, False


def _write_stdio_message(stream, payload, framed):
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framed:
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        stream.write(header + body)
    else:
        stream.write(body + b"\n")
    stream.flush()


def _cleanup():
    try:
        _EVAL_POOL.shutdown(wait=False)
    except Exception:
        pass
    pxr_mod = sys.modules.get("pxr_review")
    if pxr_mod is not None:
        shut = getattr(pxr_mod, "shutdown", None)
        if callable(shut):
            try:
                shut()
                return
            except Exception:
                pass
        child = getattr(pxr_mod, "_child", None)
        if child is not None and child.poll() is None:
            try:
                child.stdin.close()
            except Exception:
                pass
            try:
                child.wait(timeout=2)
            except Exception:
                try:
                    child.kill()
                except Exception:
                    pass


def main():
    global _RECORDS_DIR
    ap = argparse.ArgumentParser(description="Queyan local stdio MCP server")
    ap.add_argument("--records", type=str, default=None, help="Path to Queyan records directory")
    args = ap.parse_args()
    _RECORDS_DIR = resolve_records_dir(args.records)

    proto_in = sys.stdin.buffer
    proto_out = sys.stdout.buffer
    # Redirect Python sys.stdout -> sys.stderr so stray prints from imported modules never corrupt stdio framing.
    sys.stdout = sys.stderr

    try:
        while True:
            raw_bytes, framed = _read_stdio_message(proto_in)
            if raw_bytes is None:
                break
            try:
                req = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
                _write_stdio_message(proto_out, resp, framed)
                continue
            resp = handle_request(req)
            if resp is not None:
                _write_stdio_message(proto_out, resp, framed)
    finally:
        _cleanup()


if __name__ == "__main__":
    main()

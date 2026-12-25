"""Bidirectional Tenhou/6 JSON, Tenhou XML (.mjlog), and MJAI converter + external log importer.

Supports:
  - Export Queyan archived match JSON -> standard Tenhou/6 JSON
  - Parse external 4-player logs: Tenhou/6 JSON, Tenhou/6 URL, Tenhou XML (.mjlog / URL), MJAI JSONL
  - Preview 4 seats & scores, then replay through RiichiEnv and evaluate with Miai A/B/C (+ background PxR)
"""
import gzip
import hashlib
import json
import re
import time
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core import ActionType, GameRule, GameType, RiichiEnv, analyze, fmtRound, key, legal, pool, tile as tid_to_mjai, visible

MJAI_HONORS = "ESWNPFC"

# Tenhou/6 tile code <-> MJAI tile string
def mjai_to_t6(t):
    if t == "5mr": return 51
    if t == "5pr": return 52
    if t == "5sr": return 53
    if len(t) == 1: return 41 + MJAI_HONORS.index(t)
    return {"m": 10, "p": 20, "s": 30}[t[1]] + int(t[0])

def t6_to_mjai(code):
    c = int(code)
    if c == 51: return "5mr"
    if c == 52: return "5pr"
    if c == 53: return "5sr"
    if 11 <= c <= 19: return f"{c - 10}m"
    if 21 <= c <= 29: return f"{c - 20}p"
    if 31 <= c <= 39: return f"{c - 30}s"
    if 41 <= c <= 47: return MJAI_HONORS[c - 41]
    raise ValueError(f"无效天凤牌码: {code}")

def _t6_sort_key(c):
    if c == 51: return (15, 0)
    if c == 52: return (25, 0)
    if c == 53: return (35, 0)
    return (c, 1)

def _format_meld_t6(kind, actor, target, pai, consumed, added=None):
    rel = (target - actor) % 4
    if kind == "chi":
        cs = sorted((mjai_to_t6(x) for x in consumed), key=_t6_sort_key)
        return f"c{mjai_to_t6(pai)}{cs[0]}{cs[1]}"
    if kind == "pon":
        cs = sorted((mjai_to_t6(x) for x in consumed), key=_t6_sort_key)
        p = mjai_to_t6(pai)
        if rel == 3: return f"p{p}{cs[0]}{cs[1]}"
        if rel == 2: return f"{cs[0]}p{p}{cs[1]}"
        return f"{cs[0]}{cs[1]}p{p}"
    if kind == "daiminkan":
        cs = sorted((mjai_to_t6(x) for x in consumed), key=_t6_sort_key)
        p = mjai_to_t6(pai)
        if rel == 3: return f"m{p}{cs[0]}{cs[1]}{cs[2]}"
        if rel == 2: return f"{cs[0]}m{p}{cs[1]}{cs[2]}"
        return f"{cs[0]}{cs[1]}{cs[2]}m{p}"
    if kind == "ankan":
        cs = sorted((mjai_to_t6(x) for x in consumed), key=_t6_sort_key)
        return f"{cs[0]}{cs[1]}{cs[2]}a{cs[3]}"
    if kind == "kakan":
        cs = sorted((mjai_to_t6(x) for x in consumed), key=_t6_sort_key)
        p = mjai_to_t6(pai)
        a = mjai_to_t6(added)
        if rel == 3: return f"k{a}{p}{cs[0]}{cs[1]}"
        if rel == 2: return f"{cs[0]}k{a}{p}{cs[1]}"
        return f"{cs[0]}{cs[1]}k{a}{p}"
    raise ValueError(f"Unsupported meld kind: {kind}")

RYU_NAMES = {
    "exhaustive_draw": "流局",
    "nagashimangan": "流し満貫",
    "kyuushu": "九種九牌",
    "kyushu_kyuhai": "九種九牌",
    "four_winds": "四風連打",
    "sufuurenta": "四風連打",
    "four_riichis": "四家立直",
    "suucha_riichi": "四家立直",
    "four_kans": "四槓散了",
    "suukansanra": "四槓散了",
    "three_rons": "三家和了",
    "sanchaho": "三家和了",
}
RYU_FROM_T6 = {
    "流局": "exhaustive_draw",
    "全員聴牌": "exhaustive_draw",
    "全員不聴": "exhaustive_draw",
    "流し満貫": "nagashimangan",
    "九種九牌": "kyushu_kyuhai",
    "四風連打": "four_winds",
    "四家立直": "four_riichis",
    "四槓散了": "four_kans",
    "三家和了": "three_rons",
}


def export_tenhou6(raw):
    """Convert a Queyan archived match dict into standard Tenhou/6 JSON."""
    from handlab import sections

    events = raw.get("events") or []
    results = raw.get("results") or []
    seat = int(raw.get("seat", 0))
    if not events or events[0].get("type") != "start_game":
        raise ValueError("牌谱缺少开局事件")

    names = list(events[0].get("names") or ["自家", "Miai A", "Miai B", "Miai C"])
    while len(names) < 4:
        names.append(f"Player {len(names) + 1}")

    hands = sections(events)
    logs = []
    for j, h in enumerate(hands):
        head = h[0]
        round_no = "ESWN".index(head["bakaze"]) * 4 + (int(head["kyoku"]) - 1)
        doras = [mjai_to_t6(head["dora_marker"])]
        uras = []
        tehais = [sorted((mjai_to_t6(x) for x in row), key=_t6_sort_key) for row in head["tehais"]]
        draws = [[] for _ in range(4)]
        discards = [[] for _ in range(4)]
        pons = [[] for _ in range(4)]
        pending_riichi = [False] * 4
        hora_evs = []
        ryu_ev = None

        for ev in h[1:]:
            t = ev["type"]
            a = ev.get("actor")
            if t == "dora":
                doras.append(mjai_to_t6(ev["dora_marker"]))
            elif t == "tsumo":
                draws[a].append(mjai_to_t6(ev["pai"]))
            elif t == "reach":
                pending_riichi[a] = True
            elif t == "dahai":
                code = 60 if ev.get("tsumogiri") else mjai_to_t6(ev["pai"])
                if pending_riichi[a]:
                    discards[a].append(f"r{code}")
                    pending_riichi[a] = False
                else:
                    discards[a].append(code)
            elif t in ("chi", "pon"):
                mstr = _format_meld_t6(t, a, ev["target"], ev["pai"], ev["consumed"])
                draws[a].append(mstr)
                if t == "pon":
                    pons[a].append((ev["target"], ev["pai"], list(ev["consumed"])))
            elif t == "daiminkan":
                mstr = _format_meld_t6(t, a, ev["target"], ev["pai"], ev["consumed"])
                draws[a].append(mstr)
                discards[a].append(0)
            elif t == "ankan":
                mstr = _format_meld_t6(t, a, a, None, ev["consumed"])
                discards[a].append(mstr)
            elif t == "kakan":
                base_p = ev["pai"].rstrip("r")
                matched = next((p for p in pons[a] if p[1].rstrip("r") == base_p), None)
                if matched:
                    tgt, mpai, mcons = matched
                    mstr = _format_meld_t6("kakan", a, tgt, mpai, mcons, added=ev["pai"])
                else:
                    mstr = _format_meld_t6("kakan", a, (a + 3) % 4, ev["pai"], [ev["pai"], ev["pai"]], added=ev["pai"])
                discards[a].append(mstr)
            elif t == "hora":
                hora_evs.append(ev)
                if not uras and ev.get("ura_markers"):
                    uras = [mjai_to_t6(u) for u in ev["ura_markers"]]
            elif t == "ryukyoku":
                ryu_ev = ev

        # Match result metadata (viewer-relative in results[j]) -> absolute seats
        res_ev_map = {}
        if j < len(results):
            for re_ev in results[j].get("events") or []:
                if re_ev.get("type") == "hora":
                    abs_actor = (int(re_ev["actor"]) + seat) % 4
                    res_ev_map[abs_actor] = re_ev

        outcome = []
        if hora_evs:
            outcome.append("和了")
            for hev in hora_evs:
                w = int(hev["actor"])
                tgt = int(hev["target"])
                deltas = list(hev["deltas"])
                info = res_ev_map.get(w, {})
                pao = info.get("pao")
                pao_abs = (int(pao) + seat) % 4 if pao is not None else w
                han = info.get("han")
                fu = info.get("fu")
                gain = deltas[w]
                if info.get("yakuman"):
                    score_txt = f"役満{gain}点"
                elif han and fu:
                    score_txt = f"{fu}符{han}飜{gain}点"
                else:
                    score_txt = f"{gain}点"
                detail = [w, tgt, pao_abs, score_txt]
                for y in info.get("yaku") or []:
                    detail.append(str(y))
                outcome.append(deltas)
                outcome.append(detail)
        elif ryu_ev:
            reason_str = RYU_NAMES.get(ryu_ev.get("reason", "exhaustive_draw"), "流局")
            outcome.append(reason_str)
            deltas = list(ryu_ev.get("deltas") or [0, 0, 0, 0])
            if any(deltas):
                outcome.append(deltas)
        else:
            outcome.append("流局")

        logs.append([
            [round_no, int(head["honba"]), int(head["kyotaku"])],
            list(head["scores"]),
            doras,
            uras,
            tehais[0], draws[0], discards[0],
            tehais[1], draws[1], discards[1],
            tehais[2], draws[2], discards[2],
            tehais[3], draws[3], discards[3],
            outcome,
        ])

    rule_disp = "雀魂南喰赤" if raw.get("rule") == "mjsoul" else "般南喰赤"
    return {
        "title": [f"雀研 · Queyan ({raw.get('id', '')})", raw.get("bots", "ABC")],
        "name": names[:4],
        "rule": {"disp": rule_disp, "aka51": 1, "aka52": 1, "aka53": 1},
        "log": logs,
    }


def _parse_t6_meld_str(s):
    """Parse a Tenhou/6 meld string into (kind, called_tile, all_tiles, rel_hint)."""
    m = re.search(r"[cpmka]", s)
    if not m:
        raise ValueError(f"无法解析天凤鸣牌编码: {s}")
    ch = m.group(0)
    idx = m.start()
    before = [int(s[i:i + 2]) for i in range(0, idx, 2)]
    after = [int(s[i:i + 2]) for i in range(idx + 1, len(s), 2)]
    if not after:
        raise ValueError(f"天凤鸣牌编码缺少牌号: {s}")
    called = t6_to_mjai(after[0])
    all_tiles = [t6_to_mjai(c) for c in (before + after)]
    consumed = list(all_tiles)
    if ch in ("c", "p", "m"):
        consumed.remove(called)
    if ch == "c":
        return "chi", called, consumed, 3
    if ch == "p":
        rel = 3 if len(before) == 0 else (2 if len(before) == 1 else 1)
        return "pon", called, consumed, rel
    if ch == "m":
        rel = 3 if len(before) == 0 else (2 if len(before) == 1 else 1)
        return "daiminkan", called, consumed, rel
    if ch == "a":
        return "ankan", None, all_tiles, 0
    if ch == "k":
        # kakan: the tile immediately after 'k' is the added tile (or called tile in some exporters).
        return "kakan", called, all_tiles, 0
    raise ValueError(f"未知天凤鸣牌类型: {s}")


def parse_tenhou6(obj):
    """Parse Tenhou/6 JSON (from Tenhou web or Majsoul exporters) into MJAI events + metadata."""
    if not isinstance(obj, dict) or not isinstance(obj.get("log"), list) or not obj["log"]:
        raise ValueError("不是有效的 Tenhou/6 JSON 牌谱")
    names = list(obj.get("name") or ["东家", "南家", "西家", "北家"])
    rule_obj = obj.get("rule") or {}
    disp = str(rule_obj.get("disp", ""))
    if len(names) == 3 or "三" in disp or len(obj["log"][0]) < 17:
        raise ValueError("暂仅支持四人麻将，不支持三麻牌谱")
    while len(names) < 4:
        names.append(f"Player {len(names) + 1}")

    title_raw = obj.get("title")
    title = " · ".join(str(x) for x in title_raw if x) if isinstance(title_raw, list) else str(title_raw or "")
    joined_meta = (title + " " + disp + " " + str(obj.get("ref", ""))).lower()
    is_mjsoul = any(k in joined_meta for k in ("雀魂", "mjsoul", "majsoul", "mahjong soul", "玉の間", "金の間", "王座の間", "jade", "throne"))
    origin = "mjsoul" if is_mjsoul else "tenhou"
    rule = "mjsoul" if is_mjsoul else "tenhou"

    events = [{"type": "start_game", "names": names[:4]}]
    for rnd in obj["log"]:
        if len(rnd) < 17:
            raise ValueError("小局字段数不足（仅支持四麻）")
        rno, honba, kyotaku = int(rnd[0][0]), int(rnd[0][1]), int(rnd[0][2])
        bakaze = "ESWN"[min(3, rno // 4)]
        kyoku = (rno % 4) + 1
        oya = rno % 4
        scores = [int(x) for x in rnd[1]]
        doras = [t6_to_mjai(x) for x in rnd[2]]
        uras = [t6_to_mjai(x) for x in (rnd[3] or [])]
        tehais = [[t6_to_mjai(x) for x in rnd[4 + 3 * i]] for i in range(4)]
        draws = [list(rnd[5 + 3 * i]) for i in range(4)]
        discards = [list(rnd[6 + 3 * i]) for i in range(4)]
        outcome = rnd[16] or []

        events.append({
            "type": "start_kyoku",
            "bakaze": bakaze,
            "dora_marker": doras[0],
            "kyoku": kyoku,
            "honba": honba,
            "kyotaku": kyotaku,
            "oya": oya,
            "scores": scores,
            "tehais": tehais,
        })

        pos = [0, 0, 0, 0]
        dpos = [0, 0, 0, 0]
        last_draw = [None] * 4
        actor = oya
        pending_riichi = None
        dora_i = 1
        pending_kan_dora = 0
        last_discard = None
        pons = [[] for _ in range(4)]

        def flush_dora():
            nonlocal dora_i, pending_kan_dora
            while pending_kan_dora > 0 and dora_i < len(doras):
                events.append({"type": "dora", "dora_marker": doras[dora_i]})
                dora_i += 1
                pending_kan_dora -= 1

        def flush_riichi():
            nonlocal pending_riichi
            if pending_riichi is not None:
                events.append({"type": "reach_accepted", "actor": pending_riichi})
                pending_riichi = None

        steps_guard = 0
        while steps_guard < 500:
            steps_guard += 1
            if pos[actor] >= len(draws[actor]):
                break
            ev = draws[actor][pos[actor]]
            pos[actor] += 1

            if isinstance(ev, int):
                pai = t6_to_mjai(ev)
                last_draw[actor] = pai
                events.append({"type": "tsumo", "actor": actor, "pai": pai})
            elif isinstance(ev, str):
                flush_riichi()
                kind, called, consumed, _ = _parse_t6_meld_str(ev)
                tgt = last_discard[0] if last_discard else (actor + 3) % 4
                events.append({"type": kind, "actor": actor, "target": tgt, "pai": called, "consumed": consumed})
                if kind == "pon":
                    pons[actor].append((called, list(consumed)))
                if kind == "daiminkan":
                    if dpos[actor] < len(discards[actor]) and discards[actor][dpos[actor]] == 0:
                        dpos[actor] += 1
                    pending_kan_dora += 1
                    continue
            else:
                raise ValueError(f"无法识别的摸牌事件: {ev!r}")

            if dpos[actor] >= len(discards[actor]):
                break
            dev = discards[actor][dpos[actor]]
            dpos[actor] += 1

            if isinstance(dev, str) and not dev.startswith("r"):
                kind, called, all_tiles, _ = _parse_t6_meld_str(dev)
                if kind == "ankan":
                    events.append({"type": "ankan", "actor": actor, "consumed": all_tiles})
                    if dora_i < len(doras):
                        events.append({"type": "dora", "dora_marker": doras[dora_i]})
                        dora_i += 1
                elif kind == "kakan":
                    # Determine the actual added tile (in case of red-5 difference)
                    base_p = called.rstrip("r")
                    prior = next((p for p in pons[actor] if p[0].rstrip("r") == base_p), None)
                    added = called
                    if prior:
                        existing = [prior[0]] + list(prior[1])
                        rem = list(all_tiles)
                        for x in existing:
                            if x in rem:
                                rem.remove(x)
                        if rem:
                            added = rem[0]
                    cons = list(all_tiles)
                    if added in cons:
                        cons.remove(added)
                    events.append({"type": "kakan", "actor": actor, "pai": added, "consumed": cons[:3]})
                    pending_kan_dora += 1
                else:
                    raise ValueError(f"意外的出牌栏鸣牌编码: {dev}")
                continue

            is_ri = isinstance(dev, str) and dev.startswith("r")
            dcode = int(dev[1:]) if is_ri else int(dev)
            ts = dcode == 60
            pai = last_draw[actor] if ts else t6_to_mjai(dcode)
            flush_dora()
            if is_ri:
                events.append({"type": "reach", "actor": actor})
                pending_riichi = actor
            events.append({"type": "dahai", "actor": actor, "pai": pai, "tsumogiri": ts})
            last_discard = (actor, pai)

            # Check if another seat called this discard (in Tenhou/6, only the actual caller has a string next in draws)
            caller = None
            for off in (1, 2, 3):
                j = (actor + off) % 4
                if pos[j] < len(draws[j]) and isinstance(draws[j][pos[j]], str):
                    ckind, ccalled, _, _ = _parse_t6_meld_str(draws[j][pos[j]])
                    if ccalled == pai and (ckind != "chi" or j == (actor + 1) % 4):
                        caller = j
                        break
            if caller is not None:
                actor = caller
                continue

            nxt = (actor + 1) % 4
            if pos[nxt] >= len(draws[nxt]):
                break
            flush_riichi()
            actor = nxt

        # Handle end-of-hand outcome
        tag = str(outcome[0]) if outcome else "流局"
        if tag == "和了":
            wins = []
            k = 1
            while k + 1 < len(outcome):
                deltas = [int(x) for x in outcome[k]]
                det = outcome[k + 1]
                w, tgt = int(det[0]), int(det[1])
                wins.append((w, tgt, deltas))
                k += 2
            if pending_riichi is not None and not any(tgt == pending_riichi and w != tgt for w, tgt, _ in wins):
                flush_riichi()
            if len(wins) >= 3:
                rule = "mjsoul"
            for w, tgt, deltas in wins:
                events.append({
                    "type": "hora",
                    "actor": w,
                    "target": tgt,
                    "deltas": deltas,
                    "ura_markers": uras,
                })
        else:
            if pending_riichi is not None:
                flush_riichi()
            reason = RYU_FROM_T6.get(tag, "exhaustive_draw")
            deltas = [int(x) for x in outcome[1]] if len(outcome) > 1 and isinstance(outcome[1], list) else [0, 0, 0, 0]
            events.append({"type": "ryukyoku", "reason": reason, "deltas": deltas})

        events.append({"type": "end_kyoku"})

    events.append({"type": "end_game"})
    return dict(events=events, origin=origin, rule=rule, names=names[:4], title=title or "Tenhou/6")


def _decode_tenhou_xml_meld(m):
    """Decode Tenhou 16-bit XML meld integer into (kind, from_rel, called_tid, consumed_tids)."""
    from_rel = m & 3
    if m & (1 << 2):
        # Chi
        t = (m >> 10) & 0x3F
        r = t % 3
        t //= 3
        t = (t // 7) * 9 + (t % 7)
        t *= 4
        h = [
            t + 4 * 0 + ((m >> 3) & 3),
            t + 4 * 1 + ((m >> 5) & 3),
            t + 4 * 2 + ((m >> 7) & 3),
        ]
        called = h[r]
        consumed = [x for i, x in enumerate(h) if i != r]
        return "chi", 3, called, consumed
    if m & (1 << 3):
        # Pon
        unused = (m >> 5) & 3
        t = (m >> 9) & 0x7F
        r = t % 3
        t //= 3
        t *= 4
        h = [t + i for i in range(4) if i != unused]
        called = h[r]
        consumed = [x for i, x in enumerate(h) if i != r]
        return "pon", from_rel, called, consumed
    if m & (1 << 4):
        # Kakan
        added_off = (m >> 5) & 3
        t = (m >> 9) & 0x7F
        t //= 3
        t *= 4
        added = t + added_off
        consumed = [t + i for i in range(4) if i != added_off]
        return "kakan", from_rel, added, consumed
    if m & (1 << 5):
        raise ValueError("暂仅支持四人麻将，不支持三麻拔北")
    # Ankan or Daiminkan
    hai = (m >> 8) & 0xFF
    base = (hai // 4) * 4
    if from_rel == 0:
        return "ankan", 0, None, [base, base + 1, base + 2, base + 3]
    consumed = [base + i for i in range(4) if base + i != hai]
    return "daiminkan", from_rel, hai, consumed


def parse_tenhou_xml(xml_text):
    """Parse Tenhou .mjlog XML string into MJAI events + metadata."""
    root = ET.fromstring(xml_text.strip())
    if root.tag != "mjloggm":
        raise ValueError("不是有效的天凤 XML (.mjlog) 文件")
    names = ["东家", "南家", "西家", "北家"]
    events = [{"type": "start_game", "names": names}]
    in_hand = False
    last_draw = [None] * 4
    last_discard_actor = 0

    for el in root:
        tag = el.tag
        if tag == "GO":
            gtype = int(el.attrib.get("type", "0"))
            if gtype & 0x10:
                raise ValueError("暂仅支持四人麻将，不支持三麻牌谱")
        elif tag == "UN":
            if "n0" in el.attrib:
                for i in range(4):
                    v = el.attrib.get(f"n{i}", "")
                    if v:
                        names[i] = urllib.parse.unquote(v)
                events[0]["names"] = list(names)
        elif tag == "INIT":
            if in_hand:
                events.append({"type": "end_kyoku"})
            in_hand = True
            last_draw = [None] * 4
            seed = [int(x) for x in el.attrib["seed"].split(",")]
            rno, honba, kyotaku, dora_tid = seed[0], seed[1], seed[2], seed[5]
            scores = [int(x) * 100 for x in el.attrib["ten"].split(",")]
            oya = int(el.attrib["oya"])
            tehais = [
                [tid_to_mjai(int(x)) for x in el.attrib[f"hai{i}"].split(",") if x]
                for i in range(4)
            ]
            events.append({
                "type": "start_kyoku",
                "bakaze": "ESWN"[min(3, rno // 4)],
                "dora_marker": tid_to_mjai(dora_tid),
                "kyoku": (rno % 4) + 1,
                "honba": honba,
                "kyotaku": kyotaku,
                "oya": oya,
                "scores": scores,
                "tehais": tehais,
            })
        elif len(tag) >= 2 and tag[0] in "TUVW" and tag[1:].isdigit():
            actor = "TUVW".index(tag[0])
            tid = int(tag[1:])
            last_draw[actor] = tid
            events.append({"type": "tsumo", "actor": actor, "pai": tid_to_mjai(tid)})
        elif len(tag) >= 2 and tag[0] in "DEFG" and tag[1:].isdigit():
            actor = "DEFG".index(tag[0])
            tid = int(tag[1:])
            ts = tid == last_draw[actor]
            last_discard_actor = actor
            events.append({"type": "dahai", "actor": actor, "pai": tid_to_mjai(tid), "tsumogiri": ts})
        elif tag == "REACH":
            actor = int(el.attrib["who"])
            step = el.attrib.get("step", "1")
            events.append({"type": "reach" if step == "1" else "reach_accepted", "actor": actor})
        elif tag == "N":
            actor = int(el.attrib["who"])
            kind, from_rel, called_tid, consumed_tids = _decode_tenhou_xml_meld(int(el.attrib["m"]))
            if kind == "ankan":
                events.append({"type": "ankan", "actor": actor, "consumed": [tid_to_mjai(x) for x in consumed_tids]})
            elif kind == "kakan":
                events.append({"type": "kakan", "actor": actor, "pai": tid_to_mjai(called_tid), "consumed": [tid_to_mjai(x) for x in consumed_tids]})
            else:
                tgt = (actor + from_rel) % 4 if from_rel else last_discard_actor
                events.append({"type": kind, "actor": actor, "target": tgt, "pai": tid_to_mjai(called_tid), "consumed": [tid_to_mjai(x) for x in consumed_tids]})
        elif tag == "DORA":
            events.append({"type": "dora", "dora_marker": tid_to_mjai(int(el.attrib["hai"]))})
        elif tag == "AGARI":
            who = int(el.attrib["who"])
            from_who = int(el.attrib["fromWho"])
            sc = [int(x) * 100 for x in el.attrib["sc"].split(",")]
            deltas = [sc[1], sc[3], sc[5], sc[7]]
            uras = [tid_to_mjai(int(x)) for x in el.attrib.get("doraHaiUra", "").split(",") if x]
            events.append({"type": "hora", "actor": who, "target": from_who, "deltas": deltas, "ura_markers": uras})
        elif tag == "RYUUKYOKU":
            sc = [int(x) * 100 for x in el.attrib.get("sc", "0,0,0,0,0,0,0,0").split(",")]
            deltas = [sc[1], sc[3], sc[5], sc[7]] if len(sc) >= 8 else [0, 0, 0, 0]
            rtype = el.attrib.get("type", "")
            reason_map = {
                "nm": "nagashimangan",
                "yao9": "kyushu_kyuhai",
                "kaze4": "four_winds",
                "reach4": "four_riichis",
                "kan4": "four_kans",
                "ron3": "three_rons",
            }
            events.append({"type": "ryukyoku", "reason": reason_map.get(rtype, "exhaustive_draw"), "deltas": deltas})

    if in_hand:
        events.append({"type": "end_kyoku"})
    events.append({"type": "end_game"})
    return dict(events=events, origin="tenhou", rule="tenhou", names=names, title="天凤 XML")


def parse_mjai_lines(text):
    """Parse MJAI JSONL or JSON array into normalized MJAI events."""
    s = text.strip()
    if s.startswith("["):
        evs = json.loads(s)
    else:
        evs = [json.loads(line) for line in s.splitlines() if line.strip()]
    if not isinstance(evs, list) or not evs:
        raise ValueError("空的 MJAI 牌谱")
    if evs[0].get("type") != "start_game":
        evs.insert(0, {"type": "start_game", "names": ["东家", "南家", "西家", "北家"]})
    if evs[-1].get("type") != "end_game":
        evs.append({"type": "end_game"})
    names = list(evs[0].get("names") or ["东家", "南家", "西家", "北家"])
    while len(names) < 4:
        names.append(f"Player {len(names) + 1}")
    return dict(events=evs, origin="mjai", rule="tenhou", names=names[:4], title="MJAI")


def fetch_tenhou_url(url):
    """Fetch Tenhou log XML or extract embedded tenhou/6 JSON from a Tenhou URL (strict tenhou.net allowlist)."""
    u = urllib.parse.urlparse(url.strip())
    if u.scheme not in ("http", "https") or u.hostname not in ("tenhou.net", "www.tenhou.net"):
        raise ValueError("仅支持 tenhou.net 牌谱链接；雀魂请先导出 Tenhou/6 JSON 后粘贴或上传。")
    # 1. tenhou.net/6/#json=...
    if u.fragment and "json=" in u.fragment:
        frag = u.fragment.split("json=", 1)[1]
        if "&" in frag and not frag.lstrip().startswith("{"):
            frag = frag.split("&", 1)[0]
        raw_json = urllib.parse.unquote(frag)
        return raw_json, None
    # 2. tenhou.net/0/?log=... (or /3/?log=...)
    qs = urllib.parse.parse_qs(u.query)
    log_id = (qs.get("log") or [None])[0]
    if not log_id or not re.fullmatch(r"[0-9a-zA-Z_-]{16,80}", log_id):
        raise ValueError("未能从链接中识别天凤 log 编号")
    default_seat = None
    if qs.get("tw") and qs["tw"][0].isdigit():
        tw = int(qs["tw"][0])
        if tw in range(4):
            default_seat = tw
    fetch_url = f"https://tenhou.net/0/log/?{log_id}"
    req = urllib.request.Request(fetch_url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = resp.read()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data.decode("utf-8", errors="replace"), default_seat


def parse_external(text=None, url=None, raw_bytes=None):
    """Auto-detect and parse Tenhou/6 JSON, Tenhou URL/.mjlog XML, or MJAI JSONL."""
    default_seat = 0
    if raw_bytes is not None:
        if raw_bytes[:2] == b"\x1f\x8b":
            raw_bytes = gzip.decompress(raw_bytes)
        text = raw_bytes.decode("utf-8", errors="replace")

    if url and (not text or not text.strip()):
        text, tw = fetch_tenhou_url(url)
        if tw is not None:
            default_seat = tw
    elif text and re.match(r"^https?://(www\.)?tenhou\.net/", text.strip()):
        text, tw = fetch_tenhou_url(text.strip())
        if tw is not None:
            default_seat = tw

    if not text or not text.strip():
        raise ValueError("请粘贴牌谱内容、天凤链接，或选择牌谱文件")
    s = text.strip()

    if s.startswith("<"):
        parsed = parse_tenhou_xml(s)
    elif s.startswith("{"):
        first_line = s.splitlines()[0].strip()
        # Distinguish multi-line MJAI JSONL from single JSON object
        if len(s.splitlines()) > 1 and first_line.endswith("}"):
            try:
                first_obj = json.loads(first_line)
                if "type" in first_obj and "log" not in first_obj:
                    parsed = parse_mjai_lines(s)
                else:
                    parsed = parse_tenhou6(json.loads(s))
            except json.JSONDecodeError:
                parsed = parse_tenhou6(json.loads(s))
        else:
            obj = json.loads(s)
            if "log" in obj:
                parsed = parse_tenhou6(obj)
            elif "type" in obj:
                parsed = parse_mjai_lines(s)
            else:
                raise ValueError("不支持的 JSON 格式（请使用 Tenhou/6 JSON、天凤 XML 或 MJAI JSONL）")
    elif s.startswith("["):
        parsed = parse_mjai_lines(s)
    else:
        raise ValueError("无法识别的牌谱格式（支持 Tenhou/6 JSON、天凤链接/.mjlog XML、MJAI JSONL）")

    parsed["default_seat"] = default_seat
    return parsed


# In-memory preview cache for two-step preview -> choose seat -> import
_PREVIEWS = {}


def _final_scores_from_events(events):
    from handlab import sections

    hands = sections(events)
    if not hands:
        raise ValueError("牌谱中未包含任何小局")
    last_h = hands[-1]
    scores = list(last_h[0]["scores"])
    for ev in last_h[1:]:
        if ev["type"] == "reach_accepted":
            scores[ev["actor"]] -= 1000
        elif ev["type"] in ("hora", "ryukyoku") and ev.get("deltas"):
            for i in range(4):
                scores[i] += int(ev["deltas"][i])
    order = sorted(range(4), key=lambda i: (-scores[i], i))
    ranks = [0] * 4
    for r, i in enumerate(order, 1):
        ranks[i] = r
    return scores, ranks, len(hands)


def preview_external(text=None, url=None):
    parsed = parse_external(text=text, url=url)
    scores, ranks, hand_count = _final_scores_from_events(parsed["events"])
    if len(_PREVIEWS) >= 16:
        _PREVIEWS.pop(next(iter(_PREVIEWS)))
    token = uuid.uuid4().hex[:16]
    _PREVIEWS[token] = parsed
    return {
        "token": token,
        "origin": parsed["origin"],
        "rule": parsed["rule"],
        "title": parsed["title"],
        "names": parsed["names"],
        "hands": hand_count,
        "scores": scores,
        "ranks": ranks,
        "defaultSeat": parsed["default_seat"],
    }


def _step_external_hand(h, deck, rule_name):
    """Step RiichiEnv through an external hand's action stream tolerating dora/reach_accepted ordering."""
    from handlab import single

    # Keep only player-decision/terminal events; RiichiEnv generates canonical tsumo/dora/reach_accepted.
    acts = [a for a in h[1:] if a["type"] not in ("tsumo", "dora", "reach_accepted", "end_kyoku")]
    e = single(h[0], deck, rule=rule_name)
    idx = 0
    guard = 0
    while not e.done() and guard < 800:
        guard += 1
        if idx >= len(acts):
            # Exhaustive draw or forced final passes
            batch = {i: legal(e, i)["none"][1][0] for i in e.active_players if "none" in legal(e, i)}
            if len(batch) == len(e.active_players) and batch:
                e.step(batch)
                continue
            raise ValueError("外部牌谱动作流提前结束")
        ev = acts[idx]
        t = ev["type"]

        # Peek simultaneous multi-ron or reach+dahai without consuming yet
        winners = []
        advance = 1
        if t == "hora":
            k_end = idx
            while k_end < len(acts) and acts[k_end]["type"] == "hora":
                winners.append(acts[k_end]["actor"])
                k_end += 1
            advance = k_end - idx
        elif t == "reach":
            if idx + 1 >= len(acts) or acts[idx + 1]["type"] != "dahai":
                raise ValueError("立直后缺少宣言切牌")
            ev = dict(acts[idx + 1], type="reach_dahai")
            advance = 2

        batch = {}
        follow = {}
        consumed_ev = False
        for i in e.active_players:
            opts = legal(e, i)
            if winners and i in winners and "hora" in opts:
                k = "hora"
                consumed_ev = True
            elif t == "ryukyoku" and ev.get("reason") in ("sanchaho", "three_rons") and "hora" in opts:
                k = "hora"
                consumed_ev = True
            elif t == "ryukyoku" and ev.get("reason") in ("kyuushu", "kyushu_kyuhai") and ev.get("actor", i) == i and "ryukyoku" in opts:
                k = "ryukyoku"
                consumed_ev = True
            elif not winners and ev.get("actor") == i and ev["type"] not in ("hora", "ryukyoku"):
                cand = key(ev)
                if cand not in opts and ev["type"] in ("dahai", "reach_dahai"):
                    alt_k = cand[:-1] + ("0" if cand.endswith("1") else "1")
                    if alt_k in opts:
                        cand = alt_k
                if cand in opts:
                    k = cand
                    consumed_ev = True
                elif "none" in opts:
                    k = "none"
                else:
                    raise ValueError(f"非法动作: seat={i}, k={cand}, opts={list(opts)}")
            elif "none" in opts:
                k = "none"
            elif len(opts) == 1:
                k = next(iter(opts))
            else:
                raise ValueError(f"无法匹配动作: seat={i}, ev={ev}, opts={list(opts)}")
            steps = opts[k][1]
            batch[i] = steps[0]
            if len(steps) == 2:
                follow[i] = steps[1]
        if consumed_ev:
            idx += advance
        e.step(batch)
        if follow:
            e.step(follow)
    if not e.done():
        raise ValueError("牌局未正常结束")
    return e


def _replay_hand_for_import(h, seat, rule_name):
    """Replay one hand through RiichiEnv and extract canonical MJAI, frames, and result."""
    from handlab import blocked, build_wall, public_end, replay

    deck, _ = build_wall(h)
    used_rule = rule_name
    try:
        e = _step_external_hand(h, deck, used_rule)
    except Exception:
        alt = "mjsoul" if used_rule == "tenhou" else "tenhou"
        e = _step_external_hand(h, deck, alt)
        used_rule = alt

    canon_h = [x for x in e.mjai_log[1:] if x.get("type") != "end_game"]
    if not canon_h or canon_h[-1]["type"] != "end_kyoku":
        canon_h.append({"type": "end_kyoku"})

    # Second pass: capture every actionable frame for `seat`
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

    frames = []
    head = canon_h[0]

    def capture(eng, n):
        if seat not in eng.active_players:
            return
        opts = legal(eng, seat)
        if len(opts) == 1 and "none" in opts:
            return
        # Determine chosen action from canon_h at index n-1
        seek = next((a for a in canon_h[n - 1:] if a["type"] not in ("dora", "reach_accepted")), None)
        if not seek:
            return
        winners = [v["actor"] for v in canon_h[n - 1:] if v["type"] == "hora"] if seek["type"] == "hora" else []
        if seat in winners or (seek.get("reason") in ("sanchaho", "three_rons") and "hora" in opts):
            chosen = "hora"
        elif seek["type"] == "reach" and seek.get("actor") == seat:
            chosen = key(dict(canon_h[n], type="reach_dahai"))
        elif seek["type"] == "ryukyoku" and seek.get("reason") in ("kyuushu", "kyushu_kyuhai") and seek.get("actor", seat) == seat and "ryukyoku" in opts:
            chosen = "ryukyoku"
        elif seek.get("actor") == seat and seek["type"] not in ("tsumo", "hora"):
            chosen = key(seek)
        elif "none" in opts:
            chosen = "none"
        else:
            return
        if chosen not in opts:
            return

        hist_prefix = [{"type": "start_game"}] + canon_h[: n - 1]
        rs, ms, last = visible(hist_prefix)
        cards = sorted(eng.hands[seat])
        drawn = eng.drawn_tile is not None and eng.drawn_tile in cards
        if drawn:
            cards.remove(eng.drawn_tile)
            cards.append(eng.drawn_tile)
        draw_seat = next(
            (rel(a["actor"]) if a["type"] == "tsumo" else -1 for a in reversed(hist_prefix) if a["type"] in ("tsumo", "chi", "pon", "dahai", "kakan", "ankan", "daiminkan")),
            -1,
        )
        view = dict(
            handNo=0,  # filled by caller
            round=fmtRound(head),
            dealer=rel(head["oya"]),
            scores=rot(eng.scores()),
            honba=head["honba"],
            sticks=eng.riichi_sticks,
            reach=rot(eng.riichi_declared),
            drawn=drawn,
            drawSeat=draw_seat,
            cards=list(map(tid_to_mjai, cards)),
            sizes=rot(list(map(len, eng.hands))),
            rivers=rot(rs),
            melds=[[ev_rel(a) for a in row] for row in rot(ms)],
            last=rel(last),
            left=len(eng.wall) - 14,
            dora=list(map(tid_to_mjai, eng.dora_indicators)),
            turn=sum(a["type"] == "dahai" and a["actor"] == seat for a in hist_prefix) + 1,
            active=rel(eng.current_player),
            options={k: ev_rel(v[0]) for k, v in opts.items()},
            incoming=ev_rel(hist_prefix[-1]) if hist_prefix[-1]["type"] in ("dahai", "ankan", "kakan") else None,
        )
        # Check if interrupted
        interrupted = False
        blk = None
        if chosen == "none":
            order = {"hora": 3, "daiminkan": 2, "pon": 2, "chi": 1}
            if seek.get("reason") in ("three_rons", "sanchaho"):
                interrupted = True
            claim = order.get(seek["type"], 0)
            if claim and any(order.get(x[0]["type"], 0) < claim for k2, x in opts.items() if k2 != "none"):
                interrupted = True
            if interrupted:
                blk = blocked(canon_h[n - 1:], seat, chosen)

        frames.append(dict(seq=0, view=view, chosen=chosen, at=n, skip=interrupted, blocked=blk, inputSource="manual"))

    e2, _ = replay(canon_h, deck, audit=capture, rule=used_rule)

    # Build result entry identical to Match.settle()
    detail = {i: dict(han=w.han, fu=w.fu, yaku=[x.name for x in w.yaku_list()]) for i, w in e2.win_results.items()}
    info = [{**a, **detail.get(a.get("actor"), {})} for a in canon_h if a["type"] in ("hora", "ryukyoku")]
    res = dict(
        round=fmtRound(head),
        honba=head["honba"],
        before=rot(head["scores"]),
        scores=rot(e2.scores()),
        ranks=rot(e2.ranks()),
        events=[ev_rel(a) for a in info],
        handNo=0,
    )
    public_end(res, [{"type": "start_game"}] + canon_h, seat, e2)
    return canon_h, frames, res, used_rule


_IMPORT_JOBS = {}
_IMPORT_POOL = ThreadPoolExecutor(max_workers=4)


def _prepare_import(token, seat, folder):
    from handlab import sections

    parsed = _PREVIEWS.get(token)
    if not parsed:
        raise ValueError("导入预览已过期，请重新粘贴或选择文件")
    seat = int(seat)
    if seat not in range(4):
        raise ValueError("无效座位")

    raw_hands = sections(parsed["events"])
    all_events = [{"type": "start_game", "names": list(parsed["names"])}]
    all_frames = []
    all_results = []
    used_rules = set()
    seq_counter = 1
    hand_tasks = []

    for j, h in enumerate(raw_hands):
        canon_h, h_frames, h_res, used_rule = _replay_hand_for_import(h, seat, parsed["rule"])
        used_rules.add(used_rule)
        h_res["handNo"] = j
        start_idx = len(all_frames)
        for f in h_frames:
            f["view"]["handNo"] = j
            f["seq"] = seq_counter
            seq_counter += 1
            all_frames.append(f)
        all_results.append(h_res)
        all_events.extend(canon_h)

        items = [(start_idx + k, f["at"]) for k, f in enumerate(h_frames) if not f["skip"]]
        if items:
            hand_hist = [{"type": "start_game", "names": list(parsed["names"])}] + canon_h
            for b in "ABC":
                hand_tasks.append((b, hand_hist, items))

    all_events.append({"type": "end_game"})
    sig = json.dumps({"seat": seat, "events": all_events}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    mid = hashlib.sha256(sig.encode("utf8")).hexdigest()[:12]
    final_rule = "mjsoul" if "mjsoul" in used_rules else parsed["rule"]
    return parsed, seat, mid, final_rule, all_events, all_frames, all_results, hand_tasks


def start_import_external(token, seat, folder, atomic):
    """Replay synchronously (<0.5s), then evaluate Miai A/B/C in background with live progress."""
    import threading

    parsed, seat, mid, final_rule, all_events, all_frames, all_results, hand_tasks = _prepare_import(token, seat, folder)
    dest = folder / f"{mid}.json"
    if dest.exists():
        _PREVIEWS.pop(token, None)
        return {"state": "done", "id": mid, "status": "duplicate", "hands": len(all_results), "frames": len(all_frames), "done": len(hand_tasks), "total": len(hand_tasks)}

    job_id = uuid.uuid4().hex[:16]
    state = {
        "state": "working",
        "job": job_id,
        "id": mid,
        "status": "added",
        "hands": len(all_results),
        "frames": len(all_frames),
        "done": 0,
        "total": len(hand_tasks),
        "error": "",
    }
    _IMPORT_JOBS[job_id] = state
    _PREVIEWS.pop(token, None)

    def worker():
        stop = threading.Event()
        try:
            from concurrent.futures import as_completed
            futs = {_IMPORT_POOL.submit(analyze, hist, b, items, seat, stop): b for b, hist, items in hand_tasks}
            for fut in as_completed(futs):
                b = futs[fut]
                for frame_i, d in fut.result():
                    all_frames[frame_i].setdefault("models", {})[b] = d
                state["done"] += 1
            record = dict(
                id=mid,
                seat=seat,
                origin=parsed["origin"],
                rule=final_rule,
                title=parsed["title"],
                decks={},
                frames=all_frames,
                results=all_results,
                events=all_events,
                errors=[],
                at=int(time.time()),
            )
            atomic(dest, record)
            try:
                from pxr_review import CONFIG, review
                if CONFIG.is_file():
                    review(folder, record)
            except Exception:
                pass
            state["state"] = "done"
        except Exception as exc:
            state["error"] = str(exc)
            state["state"] = "error"

    threading.Thread(target=worker, daemon=True).start()
    return dict(state)


def poll_import_external(job_id):
    st = _IMPORT_JOBS.get(job_id)
    if not st:
        raise ValueError("导入任务不存在或已过期")
    out = dict(st)
    if st["state"] in ("done", "error"):
        _IMPORT_JOBS.pop(job_id, None)
    return out


def import_external(token, seat, folder, atomic):
    """Synchronous convenience wrapper (used by tests/CLI)."""
    st = start_import_external(token, seat, folder, atomic)
    if st["state"] == "done":
        return st
    jid = st["job"]
    while True:
        cur = _IMPORT_JOBS.get(jid)
        if not cur or cur["state"] != "working":
            out = poll_import_external(jid)
            if out["state"] == "error":
                raise RuntimeError(out["error"])
            return out
        time.sleep(0.1)

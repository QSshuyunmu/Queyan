"""Bidirectional Tenhou/6 JSON, Tenhou XML (.mjlog), and MJAI converter + external log importer.

Supports:
  - Export Queyan archived match JSON -> standard Tenhou/6 JSON (and tenhou.net/6/#json=... URL)
  - Parse external 4-player logs: Tenhou/6 JSON, Tenhou/6 URL, Tenhou XML (.mjlog / URL), MJAI JSONL
  - Preview 4 seats & scores, then replay through RiichiEnv and evaluate with Miai A/B/C (+ background PxR)
"""
import gzip
import hashlib
import io
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zlib
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed

from core import ActionType, GameRule, GameType, RiichiEnv, analyze, fmtRound, key, legal, pool, tile as tid_to_mjai, visible

MJAI_HONORS = "ESWNPFC"
ALLOWED_TENHOU_HOSTS = frozenset({"tenhou.net", "www.tenhou.net", "log.tenhou.net"})
MAX_FETCH_BYTES = 16 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 32 * 1024 * 1024
_PREVIEW_TTL = 1800.0
_PREVIEW_MAX = 16
_JOB_TTL = 600.0
_JOB_MAX = 32

_VALID_MJAI_TILES = frozenset(
    [f"{n}{s}" for s in "mps" for n in range(1, 10)]
    + ["5mr", "5pr", "5sr"]
    + list(MJAI_HONORS)
)


def _sanitize_text(val, max_len=128, default=""):
    if val is None:
        return default
    s = str(val).replace("\x00", "")
    s = re.sub(r"[\r\n\t]+", " ", s).strip()
    if len(s) > max_len:
        s = s[:max_len].rstrip()
    return s if s else default


def _normalize_mjai_tile(t):
    """Normalize canonical MJAI or MPSZ tile string to canonical MJAI."""
    if not isinstance(t, str) or not t:
        raise ValueError(f"无效牌面: {t!r}")
    if t == "?":
        raise ValueError("牌谱包含隐藏牌面 '?'，仅支持完整四家明牌牌谱")
    if t in _VALID_MJAI_TILES:
        return t
    if t == "0m":
        return "5mr"
    if t == "0p":
        return "5pr"
    if t == "0s":
        return "5sr"
    if len(t) == 2 and t[1] == "z" and "1" <= t[0] <= "7":
        return MJAI_HONORS[int(t[0]) - 1]
    raise ValueError(f"无效牌面: {t!r}")


# Tenhou/6 tile code <-> MJAI tile string
def mjai_to_t6(t):
    nt = _normalize_mjai_tile(t)
    if nt == "5mr":
        return 51
    if nt == "5pr":
        return 52
    if nt == "5sr":
        return 53
    if len(nt) == 1:
        return 41 + MJAI_HONORS.index(nt)
    return {"m": 10, "p": 20, "s": 30}[nt[1]] + int(nt[0])


def t6_to_mjai(code):
    if isinstance(code, bool):
        raise ValueError(f"无效天凤牌码: {code!r}")
    try:
        c = int(code)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"无效天凤牌码: {code!r}") from exc
    if c == 51:
        return "5mr"
    if c == 52:
        return "5pr"
    if c == 53:
        return "5sr"
    if 11 <= c <= 19:
        return f"{c - 10}m"
    if 21 <= c <= 29:
        return f"{c - 20}p"
    if 31 <= c <= 39:
        return f"{c - 30}s"
    if 41 <= c <= 47:
        return MJAI_HONORS[c - 41]
    raise ValueError(f"无效天凤牌码: {code}")


def _parse_t6_tile(val):
    """Parse a Tenhou/6 tile slot (int 11..53, numeric string, or MPSZ/MJAI string)."""
    if isinstance(val, bool):
        raise ValueError(f"无效天凤牌码: {val!r}")
    if isinstance(val, int):
        return t6_to_mjai(val)
    if isinstance(val, str):
        s = val.strip()
        if s.isdigit():
            return t6_to_mjai(int(s))
        return _normalize_mjai_tile(s)
    raise ValueError(f"无效天凤牌码: {val!r}")


def _t6_sort_key(c):
    if c == 51:
        return (15, 0)
    if c == 52:
        return (25, 0)
    if c == 53:
        return (35, 0)
    return (c, 1)


def _format_meld_t6(kind, actor, target, pai, consumed, added=None):
    rel = (target - actor) % 4
    if kind == "chi":
        if len(consumed) != 2:
            raise ValueError(f"无效吃牌组成: {consumed!r}")
        cs = sorted((mjai_to_t6(x) for x in consumed), key=_t6_sort_key)
        return f"c{mjai_to_t6(pai)}{cs[0]}{cs[1]}"
    if kind == "pon":
        if len(consumed) != 2:
            raise ValueError(f"无效碰牌组成: {consumed!r}")
        cs = sorted((mjai_to_t6(x) for x in consumed), key=_t6_sort_key)
        p = mjai_to_t6(pai)
        if rel == 3:
            return f"p{p}{cs[0]}{cs[1]}"
        if rel == 2:
            return f"{cs[0]}p{p}{cs[1]}"
        if rel == 1:
            return f"{cs[0]}{cs[1]}p{p}"
        raise ValueError(f"无效碰牌相对位置: rel={rel}")
    if kind == "daiminkan":
        if len(consumed) != 3:
            raise ValueError(f"无效大明杠组成: {consumed!r}")
        cs = sorted((mjai_to_t6(x) for x in consumed), key=_t6_sort_key)
        p = mjai_to_t6(pai)
        if rel == 3:
            return f"m{p}{cs[0]}{cs[1]}{cs[2]}"
        if rel == 2:
            return f"{cs[0]}m{p}{cs[1]}{cs[2]}"
        if rel == 1:
            return f"{cs[0]}{cs[1]}{cs[2]}m{p}"
        raise ValueError(f"无效大明杠相对位置: rel={rel}")
    if kind == "ankan":
        if len(consumed) != 4:
            raise ValueError(f"无效暗杠组成: {consumed!r}")
        cs = sorted((mjai_to_t6(x) for x in consumed), key=_t6_sort_key)
        return f"{cs[0]}{cs[1]}{cs[2]}a{cs[3]}"
    if kind == "kakan":
        if len(consumed) != 2:
            raise ValueError(f"无效加杠组成: {consumed!r}")
        cs = sorted((mjai_to_t6(x) for x in consumed), key=_t6_sort_key)
        p = mjai_to_t6(pai)
        a = mjai_to_t6(added)
        if rel == 3:
            return f"k{a}{p}{cs[0]}{cs[1]}"
        if rel == 2:
            return f"{cs[0]}k{a}{p}{cs[1]}"
        if rel == 1:
            return f"{cs[0]}{cs[1]}k{a}{p}"
        raise ValueError(f"无效加杠相对位置: rel={rel}")
    raise ValueError(f"Unsupported meld kind: {kind}")


RYU_NAMES = {
    "exhaustive_draw": "流局",
    "nagashimangan": "流し満貫",
    "nagashi_mangan": "流し満貫",
    "kyuushu": "九種九牌",
    "kyushu_kyuhai": "九種九牌",
    "kyuushu_kyuhai": "九種九牌",
    "four_winds": "四風連打",
    "sufuurenta": "四風連打",
    "suufon_renda": "四風連打",
    "four_riichis": "四家立直",
    "suucha_riichi": "四家立直",
    "four_kans": "四槓散了",
    "suukansanra": "四槓散了",
    "suukaikan": "四槓散了",
    "three_rons": "三家和了",
    "sanchaho": "三家和了",
    "sanchahou": "三家和了",
}
RYU_FROM_T6 = {
    "流局": "exhaustive_draw",
    "荒牌流局": "exhaustive_draw",
    "途中流局": "exhaustive_draw",
    "全員聴牌": "exhaustive_draw",
    "全員不聴": "exhaustive_draw",
    "流し満貫": "nagashimangan",
    "九種九牌": "kyushu_kyuhai",
    "九種九牌倒牌": "kyushu_kyuhai",
    "四風連打": "sufuurenta",
    "四家立直": "suucha_riichi",
    "四槓散了": "suukansanra",
    "四開槓": "suukansanra",
    "三家和": "sanchaho",
    "三家和了": "sanchaho",
}


def export_tenhou6(raw):
    """Convert a Queyan archived match dict into standard Tenhou/6 JSON."""
    from handlab import sections

    if not isinstance(raw, dict):
        raise ValueError("无效牌谱数据")
    events = raw.get("events") or []
    results = raw.get("results") or []
    seat = int(raw.get("seat", 0))
    if seat not in range(4):
        raise ValueError("无效座位")
    if not events or events[0].get("type") != "start_game":
        raise ValueError("牌谱缺少开局事件")

    raw_names = list(events[0].get("names") or ["自家", "Miai A", "Miai B", "Miai C"])
    names = [_sanitize_text(x, 64, f"Player {i + 1}") for i, x in enumerate(raw_names[:4])]
    while len(names) < 4:
        names.append(f"Player {len(names) + 1}")

    hands = sections(events)
    if not hands:
        raise ValueError("牌谱中未包含任何小局")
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
                base_p = _normalize_mjai_tile(ev["pai"]).rstrip("r")
                matched = next((p for p in pons[a] if _normalize_mjai_tile(p[1]).rstrip("r") == base_p), None)
                if matched:
                    tgt, mpai, mcons = matched
                    mstr = _format_meld_t6("kakan", a, tgt, mpai, mcons, added=ev["pai"])
                else:
                    ev_cons = list(ev.get("consumed") or [])
                    if len(ev_cons) == 3:
                        mstr = _format_meld_t6("kakan", a, (a + 3) % 4, ev_cons[0], ev_cons[1:3], added=ev["pai"])
                    else:
                        mstr = _format_meld_t6("kakan", a, (a + 3) % 4, base_p, [base_p, base_p], added=ev["pai"])
                discards[a].append(mstr)
            elif t == "hora":
                hora_evs.append(ev)
                if not uras and ev.get("ura_markers"):
                    uras = [mjai_to_t6(u) for u in ev["ura_markers"] if u]
            elif t == "ryukyoku":
                ryu_ev = ev

        # Match result metadata (viewer-relative in results[j]) -> absolute seats
        res_ev_map = {}
        res_ryu = None
        if j < len(results) and isinstance(results[j], dict):
            for re_ev in results[j].get("events") or []:
                if re_ev.get("type") == "hora":
                    abs_actor = (int(re_ev["actor"]) + seat) % 4
                    res_ev_map[abs_actor] = re_ev
                elif re_ev.get("type") == "ryukyoku":
                    res_ryu = re_ev

        outcome = []
        if hora_evs:
            outcome.append("和了")
            for hev in hora_evs:
                w = int(hev["actor"])
                tgt = int(hev["target"])
                deltas = [int(x) for x in hev["deltas"]]
                info = res_ev_map.get(w, {})
                pao = info.get("pao")
                pao_abs = (int(pao) + seat) % 4 if pao is not None else w
                han = info.get("han")
                fu = info.get("fu")
                gain = deltas[w]
                ym = info.get("yakuman")
                if ym:
                    ym_n = int(ym) if isinstance(ym, int) and not isinstance(ym, bool) else 1
                    score_txt = f"{ym_n}倍役満{gain}点" if ym_n > 1 else f"役満{gain}点"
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
            reason_key = ryu_ev.get("reason", "exhaustive_draw")
            reason_str = RYU_NAMES.get(reason_key, "流局")
            deltas = [int(x) for x in (ryu_ev.get("deltas") or [0, 0, 0, 0])]
            if reason_str == "流局" and not any(deltas) and isinstance(res_ryu, dict) and isinstance(res_ryu.get("ready"), list):
                if len(res_ryu["ready"]) == 4:
                    reason_str = "全員聴牌"
                elif len(res_ryu["ready"]) == 0:
                    reason_str = "全員不聴"
            outcome.append(reason_str)
            if any(deltas):
                outcome.append(deltas)
        else:
            outcome.append("流局")

        logs.append([
            [round_no, int(head["honba"]), int(head["kyotaku"])],
            [int(x) for x in head["scores"]],
            doras,
            uras,
            tehais[0], draws[0], discards[0],
            tehais[1], draws[1], discards[1],
            tehais[2], draws[2], discards[2],
            tehais[3], draws[3], discards[3],
            outcome,
        ])

    rule_disp = "雀魂南喰赤" if raw.get("rule") == "mjsoul" else "般南喰赤"
    title_main = _sanitize_text(raw.get("title"), 160) or f"雀研 · Queyan ({raw.get('id', '')})"
    title_sub = _sanitize_text(raw.get("bots") or raw.get("origin"), 64, "ABC")
    return {
        "title": [title_main, title_sub],
        "name": names[:4],
        "rule": {"disp": rule_disp, "aka51": 1, "aka52": 1, "aka53": 1},
        "log": logs,
    }


to_tenhou6 = export_tenhou6


def export_tenhou6_url(raw):
    """Build a direct https://tenhou.net/6/#json=... viewer URL for a match."""
    payload = json.dumps(export_tenhou6(raw), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return "https://tenhou.net/6/#json=" + urllib.parse.quote(payload, safe="")


def _parse_t6_meld_str(s):
    """Parse a Tenhou/6 meld string into (kind, called_tile, all_tiles, rel_hint)."""
    if not isinstance(s, str) or not s:
        raise ValueError(f"无法解析天凤鸣牌编码: {s!r}")
    if "f" in s:
        raise ValueError("暂仅支持四人麻将，不支持三麻拔北")
    matches = list(re.finditer(r"[cpmka]", s))
    if len(matches) != 1:
        raise ValueError(f"无法解析天凤鸣牌编码: {s}")
    m = matches[0]
    ch = m.group(0)
    idx = m.start()
    left = s[:idx]
    right = s[idx + 1:]
    if not right or len(left) % 2 != 0 or len(right) % 2 != 0:
        raise ValueError(f"天凤鸣牌编码格式无效: {s}")
    if (left and not left.isdigit()) or not right.isdigit():
        raise ValueError(f"天凤鸣牌编码包含非法字符: {s}")
    before = [int(left[i:i + 2]) for i in range(0, len(left), 2)]
    after = [int(right[i:i + 2]) for i in range(0, len(right), 2)]
    called = t6_to_mjai(after[0])
    all_tiles = [t6_to_mjai(c) for c in (before + after)]
    expected_len = 3 if ch in ("c", "p") else 4
    if len(all_tiles) != expected_len:
        raise ValueError(f"天凤鸣牌张数异常: {s}")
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


def _unwrap_tenhou6(obj):
    """Unwrap common Majsoul / API wrapper dicts around Tenhou/6 JSON."""
    cur = obj
    for _ in range(3):
        if not isinstance(cur, dict):
            break
        if isinstance(cur.get("log"), list):
            return cur
        unwrapped = None
        for wrapper_key in ("data", "tenhou", "game", "record", "paipu"):
            cand = cur.get(wrapper_key)
            if isinstance(cand, dict):
                unwrapped = cand
                break
        if unwrapped is None:
            break
        cur = unwrapped
    return cur


def _is_single_t6_round(log_list):
    """Detect a bare single-hand Tenhou/6 array passed directly as `log`."""
    return (
        isinstance(log_list, list)
        and len(log_list) >= 17
        and isinstance(log_list[0], list)
        and len(log_list[0]) >= 3
        and all(isinstance(x, int) and not isinstance(x, bool) for x in log_list[0][:3])
        and isinstance(log_list[1], list)
        and len(log_list[1]) == 4
        and all(isinstance(x, int) and not isinstance(x, bool) for x in log_list[1])
        and isinstance(log_list[16], list)
    )


def parse_tenhou6(obj):
    """Parse Tenhou/6 JSON (from Tenhou web or Majsoul exporters) into MJAI events + metadata."""
    obj = _unwrap_tenhou6(obj)
    if not isinstance(obj, dict) or not isinstance(obj.get("log"), list) or not obj["log"]:
        raise ValueError("不是有效的 Tenhou/6 JSON 牌谱")

    raw_log = [obj["log"]] if _is_single_t6_round(obj["log"]) else obj["log"]
    raw_names = obj.get("name")
    if raw_names is not None and not isinstance(raw_names, list):
        raise ValueError("Tenhou/6 牌谱玩家名称格式无效")
    names_in = list(raw_names or ["东家", "南家", "西家", "北家"])
    rule_obj = obj.get("rule") if isinstance(obj.get("rule"), dict) else {}
    disp = str(rule_obj.get("disp", ""))

    title_raw = obj.get("title")
    if isinstance(title_raw, list):
        title = " · ".join(_sanitize_text(x, 120) for x in title_raw if _sanitize_text(x, 120))
    else:
        title = _sanitize_text(title_raw, 200)
    joined_meta = (title + " " + disp + " " + str(obj.get("ref", ""))).lower()

    if (
        len(names_in) == 3
        or "三" in disp
        or "三麻" in title
        or re.search(r"\b(sanma|3p|3-player)\b", joined_meta)
    ):
        raise ValueError("暂仅支持四人麻将，不支持三麻牌谱")

    first_rnd = raw_log[0]
    if not isinstance(first_rnd, list) or len(first_rnd) < 17:
        raise ValueError("暂仅支持四人麻将，不支持三麻牌谱" if isinstance(first_rnd, list) and len(first_rnd) == 14 else "小局字段数不足（仅支持四麻）")

    defaults = ["东家", "南家", "西家", "北家"]
    names = [_sanitize_text(names_in[i] if i < len(names_in) else "", 64, defaults[i]) for i in range(4)]

    is_mjsoul = any(k in joined_meta for k in ("雀魂", "mjsoul", "majsoul", "mahjong soul", "玉の間", "金の間", "王座の間", "jade", "throne"))
    origin = "mjsoul" if is_mjsoul else "tenhou"
    rule = "mjsoul" if is_mjsoul else "tenhou"

    events = [{"type": "start_game", "names": names[:4]}]
    for r_idx, rnd in enumerate(raw_log):
        if not isinstance(rnd, list):
            raise ValueError(f"第 {r_idx + 1} 局数据结构无效")
        if len(rnd) == 14:
            raise ValueError("暂仅支持四人麻将，不支持三麻牌谱")
        if len(rnd) < 17:
            raise ValueError(f"第 {r_idx + 1} 局字段数不足（仅支持四麻）")
        if not isinstance(rnd[0], list) or len(rnd[0]) < 3:
            raise ValueError(f"第 {r_idx + 1} 局缺少局次/本场/供托信息")
        try:
            rno, honba, kyotaku = int(rnd[0][0]), int(rnd[0][1]), int(rnd[0][2])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"第 {r_idx + 1} 布局次信息格式无效") from exc
        if rno < 0 or honba < 0 or kyotaku < 0:
            raise ValueError(f"第 {r_idx + 1} 布局次/本场/供托数值无效")
        if not isinstance(rnd[1], list):
            raise ValueError(f"第 {r_idx + 1} 局点数列表格式无效")
        if len(rnd[1]) == 3:
            raise ValueError("暂仅支持四人麻将，不支持三麻牌谱")
        if len(rnd[1]) != 4:
            raise ValueError(f"第 {r_idx + 1} 局点数列表长度不是 4")
        try:
            scores = [int(x) for x in rnd[1]]
        except (TypeError, ValueError) as exc:
            raise ValueError(f"第 {r_idx + 1} 局点数格式无效") from exc
        if not isinstance(rnd[2], list) or not rnd[2]:
            raise ValueError(f"第 {r_idx + 1} 局缺少宝牌指示牌")
        doras = [_parse_t6_tile(x) for x in rnd[2]]
        uras = [_parse_t6_tile(x) for x in (rnd[3] or []) if x is not None and x != ""]

        tehais = []
        for i in range(4):
            row = rnd[4 + 3 * i]
            if not isinstance(row, list):
                raise ValueError(f"第 {r_idx + 1} 局配牌格式无效")
            if i == 3 and len(row) == 0:
                raise ValueError("暂仅支持四人麻将，不支持三麻牌谱")
            if len(row) != 13:
                raise ValueError(f"第 {r_idx + 1} 局第 {i + 1} 家配牌张数异常（应为 13 张，实际 {len(row)} 张）")
            tehais.append([_parse_t6_tile(x) for x in row])

        draws = [list(rnd[5 + 3 * i]) if isinstance(rnd[5 + 3 * i], list) else [] for i in range(4)]
        discards = [list(rnd[6 + 3 * i]) if isinstance(rnd[6 + 3 * i], list) else [] for i in range(4)]
        outcome = rnd[16] if isinstance(rnd[16], list) else []

        # Early scan for Sanma nukidora markers ('f...')
        for seat_i in range(4):
            for seq in (draws[seat_i], discards[seat_i]):
                for item in seq:
                    if isinstance(item, str) and "f" in item:
                        raise ValueError("暂仅支持四人麻将，不支持三麻拔北")

        bakaze = "ESWN"[min(3, rno // 4)]
        kyoku = (rno % 4) + 1
        oya = rno % 4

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

            is_meld_draw = isinstance(ev, str) and not ev.strip().isdigit() and ev.strip() not in _VALID_MJAI_TILES and ev.strip() not in ("0m", "0p", "0s")
            if not is_meld_draw:
                pai = _parse_t6_tile(ev)
                last_draw[actor] = pai
                events.append({"type": "tsumo", "actor": actor, "pai": pai})
            else:
                flush_riichi()
                last_draw[actor] = None
                kind, called, consumed, crel = _parse_t6_meld_str(ev)
                tgt = last_discard[0] if last_discard else (actor + crel) % 4
                events.append({"type": kind, "actor": actor, "target": tgt, "pai": called, "consumed": consumed})
                if kind == "pon":
                    pons[actor].append((called, list(consumed)))
                if kind == "daiminkan":
                    if dpos[actor] < len(discards[actor]) and discards[actor][dpos[actor]] in (0, "0"):
                        dpos[actor] += 1
                    flush_dora()
                    pending_kan_dora += 1
                    continue

            if dpos[actor] >= len(discards[actor]):
                break
            dev = discards[actor][dpos[actor]]
            dpos[actor] += 1

            if dev in (0, "0"):
                raise ValueError(f"第 {r_idx + 1} 局出牌栏存在异常占位符 0")

            if isinstance(dev, str) and not dev.startswith("r") and not dev.strip().isdigit() and dev.strip() not in _VALID_MJAI_TILES and dev.strip() not in ("0m", "0p", "0s"):
                kind, called, all_tiles, _ = _parse_t6_meld_str(dev)
                last_draw[actor] = None
                if kind == "ankan":
                    events.append({"type": "ankan", "actor": actor, "consumed": all_tiles})
                    flush_dora()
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
                    flush_dora()
                    pending_kan_dora += 1
                else:
                    raise ValueError(f"意外的出牌栏鸣牌编码: {dev}")
                continue

            is_ri = isinstance(dev, str) and dev.startswith("r")
            raw_d = dev[1:] if is_ri else dev
            if raw_d == "" or isinstance(raw_d, bool):
                raise ValueError(f"第 {r_idx + 1} 局无效出牌编码: {dev!r}")
            if raw_d in (60, "60"):
                ts = True
                if last_draw[actor] is None:
                    raise ValueError(f"第 {r_idx + 1} 局鸣牌后出现非法摸切编码 60")
                pai = last_draw[actor]
            else:
                ts = False
                pai = _parse_t6_tile(raw_d)
            last_draw[actor] = None
            flush_dora()
            if is_ri:
                events.append({"type": "reach", "actor": actor})
                pending_riichi = actor
            events.append({"type": "dahai", "actor": actor, "pai": pai, "tsumogiri": ts})
            last_discard = (actor, pai)

            # Check if another seat called this discard (match BOTH tile AND relative seat direction).
            candidates = []
            for off in (1, 2, 3):
                j = (actor + off) % 4
                if pos[j] < len(draws[j]) and isinstance(draws[j][pos[j]], str):
                    nxt_ev = draws[j][pos[j]].strip()
                    if nxt_ev.isdigit() or nxt_ev in _VALID_MJAI_TILES or nxt_ev in ("0m", "0p", "0s"):
                        continue
                    ckind, ccalled, _, crel = _parse_t6_meld_str(nxt_ev)
                    if ccalled == pai and crel == (actor - j) % 4 and (ckind != "chi" or off == 1):
                        candidates.append((j, ckind))

            caller = None
            if len(candidates) == 1:
                caller = candidates[0][0]
            elif len(candidates) > 1:
                chi_seat = next((j for j, ck in candidates if ck == "chi"), None)
                pon_seat = next((j for j, ck in candidates if ck != "chi"), None)
                if chi_seat is not None and pon_seat is not None:
                    if pos[actor] < len(draws[actor]) and isinstance(draws[actor][pos[actor]], str) and not draws[actor][pos[actor]].strip().isdigit():
                        caller = chi_seat
                    else:
                        caller = pon_seat
                else:
                    caller = candidates[0][0]

            if caller is not None:
                actor = caller
                continue

            nxt = (actor + 1) % 4
            if pos[nxt] >= len(draws[nxt]):
                break
            flush_riichi()
            actor = nxt
        else:
            raise ValueError(f"第 {r_idx + 1} 局动作流超过最大步数限制，牌谱可能损坏")

        # Preserve any revealed kan dora markers in the wall even if hand ended on rinshan/chankan
        if pending_kan_dora > 0:
            flush_dora()

        # Handle end-of-hand outcome
        tag = str(outcome[0]) if outcome else "流局"
        if tag == "和了":
            wins = []
            k = 1
            while k + 1 < len(outcome):
                if not isinstance(outcome[k], list) or len(outcome[k]) != 4:
                    raise ValueError(f"第 {r_idx + 1} 局和了点数变动格式无效")
                deltas = [int(x) for x in outcome[k]]
                det = outcome[k + 1]
                if not isinstance(det, list) or len(det) < 2:
                    raise ValueError(f"第 {r_idx + 1} 局和了详情格式无效")
                w, tgt = int(det[0]), int(det[1])
                if w not in range(4) or tgt not in range(4):
                    raise ValueError(f"第 {r_idx + 1} 局和了座位越界")
                wins.append((w, tgt, deltas))
                k += 2
            if not wins:
                raise ValueError(f"第 {r_idx + 1} 局缺少和了者信息")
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
            reason = RYU_FROM_T6.get(tag, "exhaustive_draw")
            if pending_riichi is not None and reason not in ("sanchaho", "three_rons"):
                flush_riichi()
            deltas = [int(x) for x in outcome[1]] if len(outcome) > 1 and isinstance(outcome[1], list) and len(outcome[1]) == 4 else [0, 0, 0, 0]
            ryu_obj = {"type": "ryukyoku", "reason": reason, "deltas": deltas}
            if reason == "kyushu_kyuhai":
                ryu_obj["actor"] = actor
            events.append(ryu_obj)

        events.append({"type": "end_kyoku"})

    events.append({"type": "end_game"})
    return dict(events=events, origin=origin, rule=rule, names=names[:4], title=title or "Tenhou/6")


def _safe_tid_to_mjai(tid):
    if not isinstance(tid, int) or not (0 <= tid < 136):
        raise ValueError(f"天凤 XML 牌号越界: {tid!r}")
    return tid_to_mjai(tid)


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
        if any(x < 0 or x >= 136 for x in h):
            raise ValueError(f"天凤 XML 吃牌编码越界: {m}")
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
        if any(x < 0 or x >= 136 for x in h):
            raise ValueError(f"天凤 XML 碰牌编码越界: {m}")
        called = h[r]
        consumed = [x for i, x in enumerate(h) if i != r]
        return "pon", from_rel, called, consumed
    if m & (1 << 4):
        # Kakan
        added_off = (m >> 5) & 3
        t = (m >> 9) & 0x7F
        t //= 3
        t *= 4
        if t < 0 or t + 3 >= 136:
            raise ValueError(f"天凤 XML 加杠编码越界: {m}")
        added = t + added_off
        consumed = [t + i for i in range(4) if i != added_off]
        return "kakan", from_rel, added, consumed
    if m & (1 << 5):
        raise ValueError("暂仅支持四人麻将，不支持三麻拔北")
    # Ankan or Daiminkan
    hai = (m >> 8) & 0xFF
    if hai < 0 or hai >= 136:
        raise ValueError(f"天凤 XML 杠牌编码越界: {m}")
    base = (hai // 4) * 4
    if from_rel == 0:
        return "ankan", 0, None, [base, base + 1, base + 2, base + 3]
    consumed = [base + i for i in range(4) if base + i != hai]
    return "daiminkan", from_rel, hai, consumed


def _parse_int_csv(val, label):
    if not val:
        return []
    try:
        return [int(x) for x in val.split(",") if x != ""]
    except ValueError as exc:
        raise ValueError(f"天凤 XML 属性 {label} 数值无效") from exc


def parse_tenhou_xml(xml_text):
    """Parse Tenhou .mjlog XML string into MJAI events + metadata."""
    cleaned = xml_text.lstrip("\ufeff").strip()
    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError as exc:
        raise ValueError("天凤 XML (.mjlog) 格式损坏，无法解析") from exc
    if root.tag != "mjloggm":
        raise ValueError("不是有效的天凤 XML (.mjlog) 文件")
    names = ["东家", "南家", "西家", "北家"]
    events = [{"type": "start_game", "names": list(names)}]
    in_hand = False
    hand_count = 0
    last_draw = [None] * 4
    last_discard_actor = 0
    last_tsumo_actor = 0

    for el in root:
        tag = el.tag
        if tag == "GO":
            try:
                gtype = int(el.attrib.get("type", "0"))
            except ValueError as exc:
                raise ValueError("天凤 XML GO 属性无效") from exc
            if gtype & 0x10:
                raise ValueError("暂仅支持四人麻将，不支持三麻牌谱")
        elif tag == "UN":
            changed = False
            for i in range(4):
                v = el.attrib.get(f"n{i}", "")
                if v:
                    names[i] = _sanitize_text(urllib.parse.unquote(v), 64, names[i])
                    changed = True
            if changed:
                events[0]["names"] = list(names)
        elif tag == "INIT":
            if in_hand:
                events.append({"type": "end_kyoku"})
            in_hand = True
            hand_count += 1
            last_draw = [None] * 4
            seed = _parse_int_csv(el.attrib.get("seed", ""), "seed")
            if len(seed) < 6:
                raise ValueError("天凤 XML INIT 缺少 seed 信息")
            rno, honba, kyotaku, dora_tid = seed[0], seed[1], seed[2], seed[5]
            ten = _parse_int_csv(el.attrib.get("ten", ""), "ten")
            if len(ten) == 3:
                raise ValueError("暂仅支持四人麻将，不支持三麻牌谱")
            if len(ten) != 4:
                raise ValueError("天凤 XML INIT 点数格式无效")
            scores = [x * 100 for x in ten]
            try:
                oya = int(el.attrib["oya"])
            except (KeyError, ValueError) as exc:
                raise ValueError("天凤 XML INIT 缺少庄家信息") from exc
            if oya not in range(4):
                raise ValueError("天凤 XML INIT 庄家座位越界")
            if not el.attrib.get("hai3"):
                raise ValueError("暂仅支持四人麻将，不支持三麻牌谱")
            tehais = []
            for i in range(4):
                h_tids = _parse_int_csv(el.attrib.get(f"hai{i}", ""), f"hai{i}")
                if len(h_tids) != 13:
                    raise ValueError(f"天凤 XML 第 {hand_count} 局第 {i + 1} 家配牌张数异常")
                tehais.append([_safe_tid_to_mjai(x) for x in h_tids])
            events.append({
                "type": "start_kyoku",
                "bakaze": "ESWN"[min(3, max(0, rno) // 4)],
                "dora_marker": _safe_tid_to_mjai(dora_tid),
                "kyoku": (max(0, rno) % 4) + 1,
                "honba": max(0, honba),
                "kyotaku": max(0, kyotaku),
                "oya": oya,
                "scores": scores,
                "tehais": tehais,
            })
        elif len(tag) >= 2 and tag[0] in "TUVW" and tag[1:].isdigit():
            actor = "TUVW".index(tag[0])
            tid = int(tag[1:])
            last_draw[actor] = tid
            last_tsumo_actor = actor
            events.append({"type": "tsumo", "actor": actor, "pai": _safe_tid_to_mjai(tid)})
        elif len(tag) >= 2 and tag[0] in "DEFG" and tag[1:].isdigit():
            actor = "DEFG".index(tag[0])
            tid = int(tag[1:])
            ts = tid == last_draw[actor]
            last_draw[actor] = None
            last_discard_actor = actor
            events.append({"type": "dahai", "actor": actor, "pai": _safe_tid_to_mjai(tid), "tsumogiri": ts})
        elif tag == "REACH":
            try:
                actor = int(el.attrib["who"])
            except (KeyError, ValueError) as exc:
                raise ValueError("天凤 XML REACH 缺少座位信息") from exc
            if actor not in range(4):
                raise ValueError("天凤 XML REACH 座位越界")
            step = el.attrib.get("step", "1")
            events.append({"type": "reach" if step == "1" else "reach_accepted", "actor": actor})
        elif tag == "N":
            try:
                actor = int(el.attrib["who"])
                m_val = int(el.attrib["m"])
            except (KeyError, ValueError) as exc:
                raise ValueError("天凤 XML N 鸣牌属性缺失或无效") from exc
            if actor not in range(4):
                raise ValueError("天凤 XML N 鸣牌座位越界")
            last_draw[actor] = None
            kind, from_rel, called_tid, consumed_tids = _decode_tenhou_xml_meld(m_val)
            if kind == "ankan":
                events.append({"type": "ankan", "actor": actor, "consumed": [_safe_tid_to_mjai(x) for x in consumed_tids]})
            elif kind == "kakan":
                events.append({"type": "kakan", "actor": actor, "pai": _safe_tid_to_mjai(called_tid), "consumed": [_safe_tid_to_mjai(x) for x in consumed_tids]})
            else:
                tgt = (actor + from_rel) % 4 if from_rel else last_discard_actor
                events.append({"type": kind, "actor": actor, "target": tgt, "pai": _safe_tid_to_mjai(called_tid), "consumed": [_safe_tid_to_mjai(x) for x in consumed_tids]})
        elif tag == "DORA":
            try:
                hai = int(el.attrib["hai"])
            except (KeyError, ValueError) as exc:
                raise ValueError("天凤 XML DORA 缺少牌号") from exc
            events.append({"type": "dora", "dora_marker": _safe_tid_to_mjai(hai)})
        elif tag == "AGARI":
            try:
                who = int(el.attrib["who"])
                from_who = int(el.attrib["fromWho"])
            except (KeyError, ValueError) as exc:
                raise ValueError("天凤 XML AGARI 缺少和了座位信息") from exc
            if who not in range(4) or from_who not in range(4):
                raise ValueError("天凤 XML AGARI 座位越界")
            sc = [x * 100 for x in _parse_int_csv(el.attrib.get("sc", ""), "sc")]
            if len(sc) < 8:
                raise ValueError("天凤 XML AGARI 点数信息不完整")
            deltas = [sc[1], sc[3], sc[5], sc[7]]
            uras = [_safe_tid_to_mjai(x) for x in _parse_int_csv(el.attrib.get("doraHaiUra", ""), "doraHaiUra")]
            events.append({"type": "hora", "actor": who, "target": from_who, "deltas": deltas, "ura_markers": uras})
        elif tag == "RYUUKYOKU":
            sc = [x * 100 for x in _parse_int_csv(el.attrib.get("sc", "0,0,0,0,0,0,0,0"), "sc")]
            deltas = [sc[1], sc[3], sc[5], sc[7]] if len(sc) >= 8 else [0, 0, 0, 0]
            rtype = el.attrib.get("type", "")
            reason_map = {
                "nm": "nagashimangan",
                "yao9": "kyushu_kyuhai",
                "kaze4": "sufuurenta",
                "reach4": "suucha_riichi",
                "kan4": "suukansanra",
                "ron3": "sanchaho",
            }
            reason = reason_map.get(rtype, "exhaustive_draw")
            ryu_obj = {"type": "ryukyoku", "reason": reason, "deltas": deltas}
            if reason == "kyushu_kyuhai":
                ryu_obj["actor"] = last_tsumo_actor
            events.append(ryu_obj)

    if hand_count == 0:
        raise ValueError("天凤 XML 中未包含任何小局")
    if in_hand:
        events.append({"type": "end_kyoku"})
    events.append({"type": "end_game"})
    return dict(events=events, origin="tenhou", rule="tenhou", names=names, title="天凤 XML")


def parse_mjai_lines(text):
    """Parse MJAI JSONL or JSON array into normalized 4-player MJAI events."""
    s = text.lstrip("\ufeff").strip()
    if not s:
        raise ValueError("空的 MJAI 牌谱")
    if s.startswith("["):
        try:
            raw_evs = json.loads(s)
        except json.JSONDecodeError as exc:
            raise ValueError("MJAI JSON 数组格式错误") from exc
    else:
        raw_evs = []
        for lineno, line in enumerate(s.splitlines(), 1):
            ls = line.strip()
            if not ls:
                continue
            try:
                raw_evs.append(json.loads(ls))
            except json.JSONDecodeError as exc:
                raise ValueError(f"MJAI 第 {lineno} 行 JSON 格式错误") from exc
    if not isinstance(raw_evs, list) or not raw_evs:
        raise ValueError("空的 MJAI 牌谱")

    defaults = ["东家", "南家", "西家", "北家"]
    names = list(defaults)
    events = []
    in_hand = False
    hand_count = 0
    consec_horas = 0
    rule = "tenhou"

    for idx, ev in enumerate(raw_evs):
        if not isinstance(ev, dict) or not isinstance(ev.get("type"), str):
            raise ValueError(f"MJAI 第 {idx + 1} 条事件格式无效")
        t = ev["type"]
        if t in ("hello", "join", "none"):
            continue
        if t in ("nukidora", "kita"):
            raise ValueError("暂仅支持四人麻将，不支持三麻拔北")
        if t == "start_game":
            raw_names = ev.get("names")
            if isinstance(raw_names, list):
                if len(raw_names) == 3:
                    raise ValueError("暂仅支持四人麻将，不支持三麻牌谱")
                for i in range(min(4, len(raw_names))):
                    names[i] = _sanitize_text(raw_names[i], 64, defaults[i])
            continue
        if t == "end_game":
            if in_hand:
                events.append({"type": "end_kyoku"})
                in_hand = False
            continue

        if t == "start_kyoku":
            if in_hand:
                events.append({"type": "end_kyoku"})
            in_hand = True
            hand_count += 1
            consec_horas = 0
            tehais_raw = ev.get("tehais")
            scores_raw = ev.get("scores")
            if not isinstance(tehais_raw, list) or not isinstance(scores_raw, list):
                raise ValueError(f"MJAI 第 {hand_count} 局缺少配牌或点数")
            if len(tehais_raw) == 3 or len(scores_raw) == 3 or (len(tehais_raw) == 4 and len(tehais_raw[3]) == 0):
                raise ValueError("暂仅支持四人麻将，不支持三麻牌谱")
            if len(tehais_raw) != 4 or len(scores_raw) != 4:
                raise ValueError(f"MJAI 第 {hand_count} 局座位数不是 4")
            tehais = []
            for p_i, row in enumerate(tehais_raw):
                if not isinstance(row, list) or len(row) != 13:
                    raise ValueError(f"MJAI 第 {hand_count} 局第 {p_i + 1} 家配牌张数异常")
                tehais.append([_normalize_mjai_tile(x) for x in row])
            try:
                scores = [int(x) for x in scores_raw]
                kyoku = int(ev["kyoku"])
                oya = int(ev["oya"])
                honba = int(ev.get("honba", 0))
                kyotaku = int(ev.get("kyotaku", ev.get("riichi_sticks", 0)))
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"MJAI 第 {hand_count} 局开局字段无效") from exc
            bakaze = str(ev.get("bakaze", ""))
            if bakaze not in ("E", "S", "W", "N") or kyoku not in range(1, 5) or oya not in range(4):
                raise ValueError(f"MJAI 第 {hand_count} 局场风/局次/庄家无效")
            events.append({
                "type": "start_kyoku",
                "bakaze": bakaze,
                "dora_marker": _normalize_mjai_tile(ev.get("dora_marker")),
                "kyoku": kyoku,
                "honba": max(0, honba),
                "kyotaku": max(0, kyotaku),
                "oya": oya,
                "scores": scores,
                "tehais": tehais,
            })
            continue

        if t == "end_kyoku":
            if in_hand:
                events.append({"type": "end_kyoku"})
                in_hand = False
            consec_horas = 0
            continue

        # Normalize per-event fields (strip extraneous non-JSON or unknown issues while preserving valid fields)
        out = dict(ev)
        for seat_key in ("actor", "target"):
            if seat_key in out and out[seat_key] is not None:
                try:
                    sv = int(out[seat_key])
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"MJAI 事件 {t} 座位号无效") from exc
                if sv not in range(4):
                    raise ValueError(f"MJAI 事件 {t} 座位号越界: {sv}")
                out[seat_key] = sv
        if "pai" in out and out["pai"] is not None:
            out["pai"] = _normalize_mjai_tile(out["pai"])
        if "dora_marker" in out and out["dora_marker"] is not None:
            out["dora_marker"] = _normalize_mjai_tile(out["dora_marker"])
        if isinstance(out.get("consumed"), list):
            out["consumed"] = [_normalize_mjai_tile(x) for x in out["consumed"]]
        if isinstance(out.get("ura_markers"), list):
            out["ura_markers"] = [_normalize_mjai_tile(x) for x in out["ura_markers"] if x]
        if isinstance(out.get("deltas"), list):
            if len(out["deltas"]) == 3:
                raise ValueError("暂仅支持四人麻将，不支持三麻牌谱")
            out["deltas"] = [int(x) for x in out["deltas"]]

        if t == "hora":
            consec_horas += 1
            if consec_horas >= 3:
                rule = "mjsoul"
        else:
            consec_horas = 0

        events.append(out)

    if hand_count == 0:
        raise ValueError("MJAI 牌谱中未包含任何小局")
    if in_hand:
        events.append({"type": "end_kyoku"})

    full_events = [{"type": "start_game", "names": names[:4]}] + events + [{"type": "end_game"}]
    return dict(events=full_events, origin="mjai", rule=rule, names=names[:4], title="MJAI")


def _validate_tenhou_url_parts(u):
    if u.scheme not in ("http", "https"):
        raise ValueError("仅支持 tenhou.net 牌谱链接；不允许访问本地路径或其他协议。")
    host = (u.hostname or "").lower()
    if host not in ALLOWED_TENHOU_HOSTS:
        if any(k in host for k in ("maj-soul", "mahjongsoul", "majsoul")):
            raise ValueError("暂不支持直接拉取雀魂链接，请先通过牌谱屋或导出工具保存为 Tenhou/6 JSON 后粘贴或上传。")
        raise ValueError("仅支持 tenhou.net 牌谱链接；雀魂请先导出 Tenhou/6 JSON 后粘贴或上传。")
    if u.username or u.password or u.port not in (None, 80, 443):
        raise ValueError("天凤链接包含不支持的端口或认证信息")


class _SafeTenhouRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Enforce strict tenhou.net host/scheme allowlist on every HTTP redirect."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        u = urllib.parse.urlparse(resolved)
        _validate_tenhou_url_parts(u)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _safe_gzip_decompress(raw_bytes):
    """Decompress gzip payload with a strict output size cap to prevent gzip bombs."""
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw_bytes)) as gz:
            chunks = []
            total = 0
            while True:
                buf = gz.read(65536)
                if not buf:
                    break
                total += len(buf)
                if total > MAX_DECOMPRESSED_BYTES:
                    raise ValueError("压缩牌谱解压后体积过大（超过 32 MB 限制）")
                chunks.append(buf)
            return b"".join(chunks)
    except ValueError:
        raise
    except (OSError, EOFError, zlib.error) as exc:
        raise ValueError("压缩牌谱文件损坏，无法解压") from exc


def _extract_seat_hint(qs, frag=""):
    if qs.get("tw") and qs["tw"][0].isdigit():
        tw = int(qs["tw"][0])
        if tw in range(4):
            return tw
    if frag:
        m = re.search(r"(?:^|&)tw=([0-3])(?:&|$)", frag)
        if m:
            return int(m.group(1))
    return None


def fetch_tenhou_url(url):
    """Fetch Tenhou log XML or extract embedded tenhou/6 JSON from a Tenhou URL (strict tenhou.net allowlist)."""
    u = urllib.parse.urlparse(url.strip())
    _validate_tenhou_url_parts(u)
    qs = urllib.parse.parse_qs(u.query)
    default_seat = _extract_seat_hint(qs, u.fragment)

    # 1. tenhou.net/6/#json=... (URL-encoded or raw JSON, with optional &tw= / &ts= params)
    if u.fragment and "json=" in u.fragment:
        frag_after = u.fragment.split("json=", 1)[1]
        cand = frag_after
        if not cand.lstrip().startswith("{") and "&" in cand:
            cand = cand.split("&", 1)[0]
        raw_json = urllib.parse.unquote(cand).strip()
        # Handle unencoded JSON followed by extra fragment params like {...}&tw=1
        if raw_json.startswith("{"):
            try:
                _, end_idx = json.JSONDecoder().raw_decode(raw_json)
                trailing = raw_json[end_idx:].lstrip("&")
                if default_seat is None and trailing:
                    default_seat = _extract_seat_hint({}, trailing)
                raw_json = raw_json[:end_idx]
            except json.JSONDecodeError:
                pass
        return raw_json, default_seat

    # 2. tenhou.net/0/?log=... (or /3/?log=..., or direct /0/log/?<id>)
    log_id = (qs.get("log") or [None])[0]
    if not log_id and u.path.startswith("/0/log") and u.query:
        bare = u.query.split("&", 1)[0]
        if re.fullmatch(r"[0-9a-zA-Z_-]{16,80}", bare):
            log_id = bare
    if not log_id or not re.fullmatch(r"[0-9a-zA-Z_-]{16,80}", log_id):
        raise ValueError("未能从链接中识别天凤 log 编号")

    fetch_url = f"https://tenhou.net/0/log/?{log_id}"
    req = urllib.request.Request(fetch_url, headers={"User-Agent": "Mozilla/5.0"})
    opener = urllib.request.build_opener(
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(),
        _SafeTenhouRedirectHandler(),
    )
    try:
        with opener.open(req, timeout=20) as resp:
            data = resp.read(MAX_FETCH_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise ValueError(f"天凤牌谱拉取失败（HTTP {exc.code}），请检查链接是否有效或已过期") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ValueError("无法连接天凤服务器（网络超时或受限），可改用本地 .mjlog / Tenhou/6 JSON 文件导入") from exc

    if len(data) > MAX_FETCH_BYTES:
        raise ValueError("天凤牌谱体积超过限制（16 MB）")
    if data[:2] == b"\x1f\x8b":
        data = _safe_gzip_decompress(data)
    return data.decode("utf-8", errors="replace"), default_seat


def parse_external(text=None, url=None, raw_bytes=None):
    """Auto-detect and parse Tenhou/6 JSON, Tenhou URL/.mjlog XML, or MJAI JSONL."""
    default_seat = 0
    if raw_bytes is not None:
        if len(raw_bytes) > MAX_FETCH_BYTES:
            raise ValueError("牌谱文件体积超过限制（16 MB）")
        if raw_bytes[:2] == b"\x1f\x8b":
            raw_bytes = _safe_gzip_decompress(raw_bytes)
        text = raw_bytes.decode("utf-8", errors="replace")

    if url and (not text or not text.strip()):
        text, tw = fetch_tenhou_url(url)
        if tw is not None:
            default_seat = tw
    elif text and re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", text.strip()):
        text, tw = fetch_tenhou_url(text.strip())
        if tw is not None:
            default_seat = tw

    if not text or not text.strip():
        raise ValueError("请粘贴牌谱内容、天凤链接，或选择牌谱文件")
    s = text.lstrip("\ufeff").strip()

    if s.startswith("<"):
        parsed = parse_tenhou_xml(s)
    elif s.startswith("{"):
        lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
        first_line = lines[0]
        # Distinguish multi-line MJAI JSONL from single JSON object
        if len(lines) > 1 and first_line.endswith("}"):
            try:
                first_obj = json.loads(first_line)
                if isinstance(first_obj, dict) and "type" in first_obj and "log" not in first_obj:
                    parsed = parse_mjai_lines(s)
                else:
                    parsed = parse_tenhou6(_loads_json_strict(s))
            except json.JSONDecodeError:
                parsed = parse_tenhou6(_loads_json_strict(s))
        else:
            obj = _loads_json_strict(s)
            unwrapped = _unwrap_tenhou6(obj)
            if isinstance(unwrapped, dict) and "log" in unwrapped:
                parsed = parse_tenhou6(unwrapped)
            elif isinstance(obj, dict) and "type" in obj:
                parsed = parse_mjai_lines(s)
            else:
                raise ValueError("不支持的 JSON 格式（请使用 Tenhou/6 JSON、天凤 XML 或 MJAI JSONL）")
    elif s.startswith("["):
        parsed = parse_mjai_lines(s)
    else:
        raise ValueError("无法识别的牌谱格式（支持 Tenhou/6 JSON、天凤链接/.mjlog XML、MJAI JSONL）")

    parsed["default_seat"] = default_seat
    return parsed


def _loads_json_strict(s):
    try:
        return json.loads(s)
    except json.JSONDecodeError as exc:
        raise ValueError("JSON 牌谱格式错误，请检查内容是否完整") from exc


# In-memory preview cache & async import job manager (protected by _STATE_LOCK)
_STATE_LOCK = threading.Lock()
_PREVIEWS = {}  # token -> (monotonic_ts, parsed)


def _prune_previews_locked(now=None):
    if now is None:
        now = time.monotonic()
    expired = [k for k, (ts, _) in _PREVIEWS.items() if now - ts > _PREVIEW_TTL]
    for k in expired:
        _PREVIEWS.pop(k, None)
    while len(_PREVIEWS) >= _PREVIEW_MAX:
        oldest = min(_PREVIEWS.items(), key=lambda kv: kv[1][0])[0]
        _PREVIEWS.pop(oldest, None)


def _final_scores_from_events(events):
    from handlab import sections

    hands = sections(events)
    if not hands:
        raise ValueError("牌谱中未包含任何小局")
    last_h = hands[-1]
    scores = [int(x) for x in last_h[0]["scores"]]
    remaining_kyotaku = int(last_h[0].get("kyotaku", 0))
    had_hora = False
    for ev in last_h[1:]:
        t = ev["type"]
        if t == "reach_accepted":
            scores[ev["actor"]] -= 1000
            remaining_kyotaku += 1
        elif t == "hora":
            had_hora = True
            if ev.get("deltas"):
                for i in range(4):
                    scores[i] += int(ev["deltas"][i])
        elif t == "ryukyoku" and ev.get("deltas"):
            for i in range(4):
                scores[i] += int(ev["deltas"][i])
    order = sorted(range(4), key=lambda i: (-scores[i], i))
    if not had_hora and remaining_kyotaku > 0:
        scores[order[0]] += remaining_kyotaku * 1000
    ranks = [0] * 4
    for r, i in enumerate(order, 1):
        ranks[i] = r
    return scores, ranks, len(hands)


def preview_external(text=None, url=None, raw_bytes=None):
    parsed = parse_external(text=text, url=url, raw_bytes=raw_bytes)
    scores, ranks, hand_count = _final_scores_from_events(parsed["events"])
    token = uuid.uuid4().hex[:16]
    with _STATE_LOCK:
        now = time.monotonic()
        _prune_previews_locked(now)
        _PREVIEWS[token] = (now, parsed)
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
    acts = [a for a in h[1:] if a["type"] not in ("tsumo", "dora", "reach_accepted", "end_kyoku", "end_game")]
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


def _outcome_matches_hand(env, h):
    """Check whether RiichiEnv terminal events match the hand's expected hora/sanchaho outcome."""
    exp_horas = sum(1 for a in h if a.get("type") == "hora")
    exp_sanchaho = any(a.get("type") == "ryukyoku" and a.get("reason") in ("sanchaho", "three_rons") for a in h)
    act_horas = sum(1 for a in env.mjai_log if a.get("type") == "hora")
    act_sanchaho = any(a.get("type") == "ryukyoku" and a.get("reason") in ("sanchaho", "three_rons") for a in env.mjai_log)
    if exp_sanchaho != act_sanchaho:
        return False
    if exp_horas and act_horas != exp_horas:
        return False
    return True


def _replay_hand_for_import(h, seat, rule_name, is_final=False):
    """Replay one hand through RiichiEnv and extract canonical MJAI, frames, and result."""
    from handlab import blocked, build_wall, public_end, replay

    deck, _ = build_wall(h)
    exp_horas = sum(1 for a in h if a.get("type") == "hora")
    exp_sanchaho = any(a.get("type") == "ryukyoku" and a.get("reason") in ("sanchaho", "three_rons") for a in h)
    used_rule = "tenhou" if exp_sanchaho else ("mjsoul" if exp_horas >= 3 else rule_name)

    try:
        e = _step_external_hand(h, deck, used_rule)
        if not _outcome_matches_hand(e, h):
            raise ValueError("规则终局类型不匹配")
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
        # Determine chosen action from canon_h at or after index n-1
        seek_pair = next(
            ((idx_s, a) for idx_s, a in enumerate(canon_h[n - 1:], n - 1) if a["type"] not in ("dora", "reach_accepted")),
            None,
        )
        if not seek_pair:
            return
        seek_idx, seek = seek_pair
        winners = [v["actor"] for v in canon_h[seek_idx:] if v["type"] == "hora"] if seek["type"] == "hora" else []
        if seat in winners or (seek.get("reason") in ("sanchaho", "three_rons") and "hora" in opts):
            chosen = "hora"
        elif seek["type"] == "reach" and seek.get("actor") == seat and seek_idx + 1 < len(canon_h):
            chosen = key(dict(canon_h[seek_idx + 1], type="reach_dahai"))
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
    if is_final and not any(a["type"] == "hora" for a in canon_h) and e2.riichi_sticks > 0:
        res["scores"][res["ranks"].index(1)] += int(e2.riichi_sticks) * 1000
    public_end(res, [{"type": "start_game"}] + canon_h, seat, e2)
    return canon_h, frames, res, used_rule


_IMPORT_JOBS = {}  # job_id -> public state dict
_JOB_META = {}     # job_id -> {"stop": Event, "futures": list, "created_at": float, "finished_at": float | None}
_IMPORT_POOL = ThreadPoolExecutor(max_workers=4)
_TERMINAL_STATES = frozenset({"done", "error", "cancelled"})


def _prune_jobs_locked(now=None):
    if now is None:
        now = time.monotonic()
    # 1. TTL eviction for finished/failed/cancelled jobs
    expired = []
    for jid, st in _IMPORT_JOBS.items():
        if st.get("state") in _TERMINAL_STATES:
            meta = _JOB_META.get(jid)
            fin = meta.get("finished_at") if meta else None
            if fin is None or now - fin > _JOB_TTL:
                expired.append(jid)
    for jid in expired:
        _IMPORT_JOBS.pop(jid, None)
        _JOB_META.pop(jid, None)

    # 2. Cap eviction (evict oldest terminal jobs first)
    if len(_IMPORT_JOBS) >= _JOB_MAX:
        terminal = [
            (jid, (_JOB_META.get(jid) or {}).get("finished_at") or (_JOB_META.get(jid) or {}).get("created_at") or 0.0)
            for jid, st in _IMPORT_JOBS.items()
            if st.get("state") in _TERMINAL_STATES
        ]
        terminal.sort(key=lambda x: x[1])
        for jid, _ in terminal:
            if len(_IMPORT_JOBS) < _JOB_MAX:
                break
            _IMPORT_JOBS.pop(jid, None)
            _JOB_META.pop(jid, None)


def _prepare_import(token, seat, folder):
    from handlab import sections

    with _STATE_LOCK:
        _prune_previews_locked()
        entry = _PREVIEWS.get(token)
        parsed = entry[1] if entry else None
    if not parsed:
        raise ValueError("导入预览已过期，请重新粘贴或选择文件")
    try:
        seat = int(seat)
    except (TypeError, ValueError) as exc:
        raise ValueError("无效座位") from exc
    if seat not in range(4):
        raise ValueError("无效座位")

    raw_hands = sections(parsed["events"])
    if not raw_hands:
        raise ValueError("牌谱中未包含任何小局")
    all_events = [{"type": "start_game", "names": list(parsed["names"])}]
    all_frames = []
    all_results = []
    used_rules = set()
    seq_counter = 1
    hand_tasks = []

    last_idx = len(raw_hands) - 1
    for j, h in enumerate(raw_hands):
        try:
            canon_h, h_frames, h_res, used_rule = _replay_hand_for_import(h, seat, parsed["rule"], is_final=(j == last_idx))
        except Exception as exc:
            rlabel = fmtRound(h[0]) if h and isinstance(h[0], dict) and "bakaze" in h[0] and "kyoku" in h[0] else f"#{j + 1}"
            raise ValueError(f"第 {j + 1} 局（{rlabel}）重放失败：{exc}") from exc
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
    parsed, seat, mid, final_rule, all_events, all_frames, all_results, hand_tasks = _prepare_import(token, seat, folder)
    dest = folder / f"{mid}.json"
    if dest.exists():
        with _STATE_LOCK:
            _PREVIEWS.pop(token, None)
            _prune_jobs_locked()
        return {
            "state": "done",
            "id": mid,
            "status": "duplicate",
            "hands": len(all_results),
            "frames": len(all_frames),
            "done": len(hand_tasks),
            "total": len(hand_tasks),
        }

    with _STATE_LOCK:
        now = time.monotonic()
        _prune_jobs_locked(now)
        # If an identical match+seat import is already in progress, attach to it rather than duplicating work
        for existing in _IMPORT_JOBS.values():
            if existing.get("id") == mid and existing.get("state") == "working":
                _PREVIEWS.pop(token, None)
                return dict(existing)

        job_id = uuid.uuid4().hex[:16]
        stop = threading.Event()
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
        meta = {"stop": stop, "futures": [], "created_at": now, "finished_at": None}
        _IMPORT_JOBS[job_id] = state
        _JOB_META[job_id] = meta
        _PREVIEWS.pop(token, None)

    def worker():
        futs = {}
        try:
            for b, hist, items in hand_tasks:
                if stop.is_set():
                    break
                fut = _IMPORT_POOL.submit(analyze, hist, b, items, seat, stop)
                futs[fut] = b
                with _STATE_LOCK:
                    meta["futures"].append(fut)

            if stop.is_set():
                for fut in futs:
                    fut.cancel()
                with _STATE_LOCK:
                    state["state"] = "cancelled"
                    state["error"] = "导入已取消"
                    meta["finished_at"] = time.monotonic()
                return

            for fut in as_completed(futs):
                if stop.is_set():
                    break
                b = futs[fut]
                rows = fut.result()
                if stop.is_set():
                    break
                for frame_i, d in rows:
                    all_frames[frame_i].setdefault("models", {})[b] = d
                with _STATE_LOCK:
                    state["done"] += 1

            if stop.is_set():
                for fut in futs:
                    fut.cancel()
                with _STATE_LOCK:
                    state["state"] = "cancelled"
                    state["error"] = "导入已取消"
                    meta["finished_at"] = time.monotonic()
                return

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
            with _STATE_LOCK:
                state["state"] = "done"
                meta["finished_at"] = time.monotonic()
                meta["futures"].clear()
        except CancelledError:
            stop.set()
            for fut in futs:
                fut.cancel()
            with _STATE_LOCK:
                state["state"] = "cancelled"
                state["error"] = "导入已取消"
                meta["finished_at"] = time.monotonic()
                meta["futures"].clear()
        except Exception as exc:
            stop.set()
            for fut in futs:
                fut.cancel()
            with _STATE_LOCK:
                if stop.is_set() and state.get("state") == "cancelled":
                    meta["finished_at"] = meta.get("finished_at") or time.monotonic()
                else:
                    state["error"] = str(exc) or "导入评估失败"
                    state["state"] = "error"
                    meta["finished_at"] = time.monotonic()
                meta["futures"].clear()

    threading.Thread(target=worker, daemon=True).start()
    return dict(state)


def poll_import_external(job_id):
    with _STATE_LOCK:
        _prune_jobs_locked()
        st = _IMPORT_JOBS.get(job_id)
        if not st:
            raise ValueError("导入任务不存在或已过期")
        out = dict(st)
        if st["state"] in _TERMINAL_STATES:
            _IMPORT_JOBS.pop(job_id, None)
            _JOB_META.pop(job_id, None)
    return out


def cancel_import_external(job_id):
    """Cancel an active background import job cleanly without writing partial output."""
    with _STATE_LOCK:
        _prune_jobs_locked()
        st = _IMPORT_JOBS.get(job_id)
        meta = _JOB_META.get(job_id)
        if not st:
            return {"state": "cancelled", "job": job_id, "cancelled": False}
        if st["state"] == "working":
            if meta:
                meta["stop"].set()
                for fut in meta["futures"]:
                    fut.cancel()
                meta["finished_at"] = time.monotonic()
            st["state"] = "cancelled"
            st["error"] = "导入已取消"
        out = dict(st)
        out["cancelled"] = True
    return out


def cancel_all_imports():
    """Cancel all active background import jobs (safe to call on shutdown)."""
    with _STATE_LOCK:
        now = time.monotonic()
        for jid, st in list(_IMPORT_JOBS.items()):
            meta = _JOB_META.get(jid)
            if st.get("state") == "working":
                if meta:
                    meta["stop"].set()
                    for fut in meta["futures"]:
                        fut.cancel()
                    meta["finished_at"] = now
                st["state"] = "cancelled"
                st["error"] = "导入已取消"
        _PREVIEWS.clear()


def import_external(token, seat, folder, atomic):
    """Synchronous convenience wrapper (used by tests/CLI)."""
    st = start_import_external(token, seat, folder, atomic)
    if st["state"] == "done":
        return st
    jid = st["job"]
    while True:
        with _STATE_LOCK:
            cur = _IMPORT_JOBS.get(jid)
            cur_state = cur["state"] if cur else None
        if cur_state != "working":
            out = poll_import_external(jid)
            if out["state"] in ("error", "cancelled"):
                raise RuntimeError(out["error"] or "导入失败")
            return out
        time.sleep(0.1)

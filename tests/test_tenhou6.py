"""Tenhou/6 JSON export/import, melds, multi-ron, abortive draws, XML, MJAI, URL & Sanma tests."""
import gzip
import json
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
from _fixtures import (
    build_custom_deck,
    default_tsumogiri_chooser,
    make_archived_record,
    run_scripted_hand,
)


def _encode_xml_chi(suit_idx, low_idx, r, offs):
    t = (suit_idx * 7 + low_idx) * 3 + r
    return (t << 10) | (offs[2] << 7) | (offs[1] << 5) | (offs[0] << 3) | (1 << 2) | 3


def _encode_xml_pon(kind, unused, r, from_rel):
    t = kind * 3 + r
    return (t << 9) | (unused << 5) | (1 << 3) | from_rel


def _encode_xml_kakan(kind, added_off, from_rel):
    t = kind * 3
    return (t << 9) | (added_off << 5) | (1 << 4) | from_rel


class TestTenhou6AndExternalImport(unittest.TestCase):
    def test_tile_code_roundtrip_and_red_fives(self):
        from tenhou6 import mjai_to_t6, t6_to_mjai

        self.assertEqual(mjai_to_t6("5mr"), 51)
        self.assertEqual(mjai_to_t6("5pr"), 52)
        self.assertEqual(mjai_to_t6("5sr"), 53)
        self.assertEqual(t6_to_mjai(51), "5mr")
        self.assertEqual(t6_to_mjai(52), "5pr")
        self.assertEqual(t6_to_mjai(53), "5sr")

        all_tiles = [f"{n}{s}" for s in "mps" for n in range(1, 10)] + [
            "5mr",
            "5pr",
            "5sr",
            "E",
            "S",
            "W",
            "N",
            "P",
            "F",
            "C",
        ]
        for t in all_tiles:
            code = mjai_to_t6(t)
            self.assertEqual(t6_to_mjai(code), t)

        for bad in (0, 10, 20, 48, 50, 54, 99):
            with self.assertRaises(ValueError):
                t6_to_mjai(bad)

    def test_export_import_roundtrip_with_red5_and_riichi(self):
        from handlab import sections
        from tenhou6 import _step_external_hand, export_tenhou6, parse_tenhou6

        rec = make_archived_record(with_riichi_win=True)
        t6 = export_tenhou6(rec)
        self.assertEqual(len(t6["log"]), 1)
        self.assertEqual(len(t6["name"]), 4)
        self.assertEqual(t6["rule"]["aka51"], 1)
        self.assertIn(51, t6["log"][0][4])  # red 5m in seat 0's starting hand
        self.assertEqual(t6["log"][0][16][0], "和了")

        parsed = parse_tenhou6(t6)
        self.assertEqual(parsed["origin"], "tenhou")
        self.assertEqual(parsed["rule"], "tenhou")
        hands = sections(parsed["events"])
        self.assertEqual(len(hands), 1)
        h = hands[0]
        self.assertIn("5mr", h[0]["tehais"][0])
        self.assertTrue(any(ev["type"] == "reach" and ev["actor"] == 0 for ev in h))
        self.assertTrue(any(ev["type"] == "hora" and ev["actor"] == 0 for ev in h))

        # Replay parsed events back through RiichiEnv using original wall
        e = _step_external_hand(h, rec["decks"]["0"], "tenhou")
        self.assertTrue(e.done())
        self.assertEqual(e.scores(), rec["results"][0]["scores"])

    def test_melds_chi_pon_daiminkan_kakan_ankan_roundtrip(self):
        """All 5 meld types (chi, pon, kakan w/ red5, daiminkan, ankan) survive export -> parse -> replay."""
        from handlab import build_wall, sections
        from tenhou6 import _step_external_hand, export_tenhou6, parse_tenhou6

        # Construct one scripted hand exercising:
        # - Seat 0 does ankan (E,E,E,E), then discards 2m
        # - Seat 1 chis 2m with 1m,3m, then discards 5p
        # - Seat 2 pons 5p with 5p,5p (later draws 5pr -> kakan!), discards 8s
        # - Seat 3 daiminkans 8s with 8s,8s,8s, draws rinshan, discards
        tehais = [
            ["E", "E", "E", "E", "2m", "4m", "6m", "2p", "3p", "7p", "1s", "2s", "3s"],
            ["1m", "3m", "5p", "7m", "8m", "9m", "1p", "2p", "3p", "4s", "5s", "6s", "S"],
            ["5p", "5p", "8s", "1m", "2m", "3m", "6p", "7p", "8p", "1s", "2s", "3s", "W"],
            ["8s", "8s", "8s", "1m", "9m", "1p", "9p", "4p", "6p", "4s", "6s", "N", "P"],
        ]
        # Draws:
        # live[0]=9s (seat 0 initial draw -> does ankan E, draws rinshan[0]=9m, cuts 2m)
        # Seat 1 chis 2m (1m,3m) -> cuts 5p
        # Seat 2 pons 5p (5p,5p) -> cuts 8s
        # Seat 3 daiminkans 8s (8s,8s,8s) -> draws rinshan[1]=9p -> cuts 9p
        # live[1]=7s (seat 0 cuts), live[2]=6s (seat 1 cuts), live[3]=5pr (seat 2 -> kakan 5pr!, draws rinshan[2]=C, cuts C)
        deck = build_custom_deck(
            tehais,
            oya=0,
            live_draws=["9s", "7s", "6s", "5pr"],
            dora_markers=["1m", "2p", "3s", "4m"],
            rinshan=["9m", "9p", "C"],
        )
        done_flags = {"ankan": False, "chi": False, "pon": False, "daiminkan": False, "kakan": False}

        def chooser(env, actor, opts, step_no):
            if actor == 0 and not done_flags["ankan"] and "ankan:E,E,E,E" in opts:
                done_flags["ankan"] = True
                return "ankan:E,E,E,E"
            if actor == 0 and done_flags["ankan"] and "dahai:2m:0" in opts and not done_flags["chi"]:
                return "dahai:2m:0"
            if actor == 1 and not done_flags["chi"] and "chi:1m,3m" in opts:
                done_flags["chi"] = True
                return "chi:1m,3m"
            if actor == 1 and done_flags["chi"] and not done_flags["pon"] and "dahai:5p:0" in opts:
                return "dahai:5p:0"
            if actor == 2 and not done_flags["pon"] and "pon:5p,5p" in opts:
                done_flags["pon"] = True
                return "pon:5p,5p"
            if actor == 2 and done_flags["pon"] and not done_flags["daiminkan"] and "dahai:8s:0" in opts:
                return "dahai:8s:0"
            if actor == 3 and not done_flags["daiminkan"] and "daiminkan:8s,8s,8s" in opts:
                done_flags["daiminkan"] = True
                return "daiminkan:8s,8s,8s"
            if actor == 2 and not done_flags["kakan"] and "kakan:5pr" in opts:
                done_flags["kakan"] = True
                return "kakan:5pr"
            return default_tsumogiri_chooser(env, actor, opts, step_no)

        hand = run_scripted_hand(deck, chooser, oya=0, seat=0)
        self.assertTrue(all(done_flags.values()), f"Not all melds triggered: {done_flags}")

        raw = {
            "id": "1234567890ab",
            "seat": 0,
            "rule": "tenhou",
            "decks": {"0": deck},
            "events": [{"type": "start_game", "names": ["A", "B", "C", "D"]}]
            + hand["events"]
            + [{"type": "end_game"}],
            "results": [hand["result"]],
            "frames": hand["frames"],
        }
        t6 = export_tenhou6(raw)
        parsed = parse_tenhou6(t6)
        p_hand = sections(parsed["events"])[0]
        seen_types = {ev["type"] for ev in p_hand}
        for kind in ("ankan", "chi", "pon", "daiminkan", "kakan"):
            self.assertIn(kind, seen_types, f"Missing {kind} after Tenhou/6 round-trip")
        # Red-5 kakan specifically preserved
        kakan_evs = [ev for ev in p_hand if ev["type"] == "kakan"]
        self.assertEqual(kakan_evs[0]["pai"], "5pr")

        # Full RiichiEnv replay of the round-tripped hand succeeds with identical final scores
        re_deck, _ = build_wall(p_hand, deck)
        re_env = _step_external_hand(p_hand, re_deck, "tenhou")
        self.assertTrue(re_env.done())
        self.assertEqual(re_env.scores(), hand["env"].scores())

    def test_multi_ron_double_and_triple_rules(self):
        """Double ron exports/parses cleanly; triple ron is abortive in Tenhou and 3x hora in Majsoul."""
        from handlab import sections
        from tenhou6 import _step_external_hand, export_tenhou6, parse_tenhou6

        # Seats 1, 2, 3 are all waiting on 1m with tanyao/yakuhai or pinfu? Let's give them simple yakuhai (P/F/C) + wait on 1m!
        tehais = [
            ["1m", "9m", "1p", "9p", "1s", "9s", "2m", "8m", "2p", "8p", "2s", "8s", "E"],
            ["2m", "3m", "4p", "5p", "6p", "2s", "3s", "4s", "P", "P", "P", "S", "S"],
            ["2m", "3m", "4p", "5p", "6p", "3s", "4s", "5s", "F", "F", "F", "W", "W"],
            ["2m", "3m", "4p", "5p", "6p", "5s", "6s", "7s", "C", "C", "C", "N", "N"],
        ]
        deck = build_custom_deck(tehais, oya=0, live_draws=["E"])

        # Double ron (seats 1 and 2 ron seat 0's 1m, seat 3 passes)
        def double_ron_chooser(env, actor, opts, step_no):
            if step_no == 1 and actor == 0:
                return "dahai:1m:0"
            if actor in (1, 2) and "hora" in opts:
                return "hora"
            return "none" if "none" in opts else next(iter(opts))

        hand2 = run_scripted_hand(deck, double_ron_chooser, oya=0, seat=0, rule="tenhou")
        horas = [ev for ev in hand2["events"] if ev["type"] == "hora"]
        self.assertEqual(len(horas), 2)
        raw2 = {
            "id": "abcdef012345",
            "seat": 0,
            "rule": "tenhou",
            "events": [{"type": "start_game", "names": ["A", "B", "C", "D"]}]
            + hand2["events"]
            + [{"type": "end_game"}],
            "results": [hand2["result"]],
            "frames": hand2["frames"],
        }
        t6_2 = export_tenhou6(raw2)
        self.assertEqual(t6_2["log"][0][16][0], "和了")
        self.assertEqual(len(t6_2["log"][0][16]), 5)  # "和了" + 2*(deltas, detail)
        parsed2 = parse_tenhou6(t6_2)
        p_horas = [ev for ev in sections(parsed2["events"])[0] if ev["type"] == "hora"]
        self.assertEqual(len(p_horas), 2)
        e2 = _step_external_hand(sections(parsed2["events"])[0], deck, "tenhou")
        self.assertEqual(e2.scores(), hand2["env"].scores())

        # Triple ron under Tenhou rule -> three_rons abortive draw
        def triple_ron_chooser(env, actor, opts, step_no):
            if step_no == 1 and actor == 0:
                return "dahai:1m:0"
            if "hora" in opts:
                return "hora"
            return "none" if "none" in opts else next(iter(opts))

        hand3_t = run_scripted_hand(deck, triple_ron_chooser, oya=0, seat=0, rule="tenhou")
        ryus = [ev for ev in hand3_t["events"] if ev["type"] == "ryukyoku"]
        self.assertEqual(len(ryus), 1)
        self.assertIn(ryus[0]["reason"], ("three_rons", "sanchaho"))

        # Triple ron under Majsoul rule -> 3 hora events, and parse_tenhou6 detects rule='mjsoul'
        hand3_m = run_scripted_hand(deck, triple_ron_chooser, oya=0, seat=0, rule="mjsoul")
        horas3 = [ev for ev in hand3_m["events"] if ev["type"] == "hora"]
        self.assertEqual(len(horas3), 3)
        raw3 = {
            "id": "fedcba987654",
            "seat": 0,
            "rule": "mjsoul",
            "events": [{"type": "start_game", "names": ["A", "B", "C", "D"]}]
            + hand3_m["events"]
            + [{"type": "end_game"}],
            "results": [hand3_m["result"]],
            "frames": hand3_m["frames"],
        }
        t6_3 = export_tenhou6(raw3)
        parsed3 = parse_tenhou6(t6_3)
        self.assertEqual(parsed3["rule"], "mjsoul")
        e3 = _step_external_hand(sections(parsed3["events"])[0], deck, "mjsoul")
        self.assertEqual(e3.scores(), hand3_m["env"].scores())

    def test_abortive_draws_roundtrip(self):
        """Nine terminals (kyushu_kyuhai), four winds (four_winds), and all RYU tags round-trip."""
        from handlab import sections
        from tenhou6 import RYU_FROM_T6, RYU_NAMES, _step_external_hand, export_tenhou6, parse_tenhou6

        # 1) Nine terminals (seat 0 has 9 distinct terminals/honors)
        tehais_9 = [
            ["1m", "9m", "1p", "9p", "1s", "9s", "E", "S", "W", "2m", "3m", "4m", "5m"],
            ["2m", "3m", "4m", "2p", "3p", "4p", "2s", "3s", "4s", "6m", "7m", "8m", "6p"],
            ["5p", "6p", "7p", "5s", "6s", "7s", "2m", "3m", "4m", "7s", "8s", "8p", "8p"],
            ["2p", "3p", "4p", "2s", "3s", "4s", "6s", "7s", "8s", "6m", "7m", "8m", "N"],
        ]
        deck9 = build_custom_deck(tehais_9, oya=0, live_draws=["P"])

        def choose_kyuushu(env, actor, opts, step_no):
            if "ryukyoku" in opts:
                return "ryukyoku"
            return default_tsumogiri_chooser(env, actor, opts, step_no)

        h9 = run_scripted_hand(deck9, choose_kyuushu, oya=0, seat=0)
        raw9 = {
            "id": "111111111111",
            "seat": 0,
            "rule": "tenhou",
            "events": [{"type": "start_game", "names": ["A", "B", "C", "D"]}]
            + h9["events"]
            + [{"type": "end_game"}],
            "results": [h9["result"]],
            "frames": h9["frames"],
        }
        t6_9 = export_tenhou6(raw9)
        self.assertEqual(t6_9["log"][0][16][0], "九種九牌")
        parsed9 = parse_tenhou6(t6_9)
        ryu9 = [ev for ev in sections(parsed9["events"])[0] if ev["type"] == "ryukyoku"]
        self.assertEqual(ryu9[0]["reason"], "kyushu_kyuhai")
        e9 = _step_external_hand(sections(parsed9["events"])[0], deck9, "tenhou")
        self.assertTrue(e9.done())

        # 2) Four winds (all 4 seats have non-tenpai hands and discard E on turn 1)
        tehais_fw = [
            ["E", "1m", "4m", "7m", "2p", "5p", "8p", "3s", "6s", "9s", "S", "W", "N"],
            ["E", "1m", "4m", "7m", "2p", "5p", "8p", "3s", "6s", "9s", "S", "W", "P"],
            ["E", "1m", "4m", "7m", "2p", "5p", "8p", "3s", "6s", "9s", "S", "W", "F"],
            ["E", "2m", "5m", "8m", "3p", "6p", "9p", "1s", "4s", "7s", "N", "P", "C"],
        ]
        deck_fw = build_custom_deck(tehais_fw, oya=0, live_draws=["9m", "9p", "8s", "F"])

        def choose_east(env, actor, opts, step_no):
            if "dahai:E:0" in opts:
                return "dahai:E:0"
            return default_tsumogiri_chooser(env, actor, opts, step_no)

        hfw = run_scripted_hand(deck_fw, choose_east, oya=0, seat=0)
        raw_fw = {
            "id": "222222222222",
            "seat": 0,
            "rule": "tenhou",
            "events": [{"type": "start_game", "names": ["A", "B", "C", "D"]}]
            + hfw["events"]
            + [{"type": "end_game"}],
            "results": [hfw["result"]],
            "frames": hfw["frames"],
        }
        t6_fw = export_tenhou6(raw_fw)
        self.assertEqual(t6_fw["log"][0][16][0], "四風連打")
        parsed_fw = parse_tenhou6(t6_fw)
        ryu_fw = [ev for ev in sections(parsed_fw["events"])[0] if ev["type"] == "ryukyoku"]
        self.assertIn(ryu_fw[0]["reason"], ("four_winds", "sufuurenta"))
        e_fw = _step_external_hand(sections(parsed_fw["events"])[0], deck_fw, "tenhou")
        self.assertTrue(e_fw.done())

        # 3) Verify mapping symmetry for all abortive draw labels
        for jp_tag in ("流局", "流し満貫", "九種九牌", "四風連打", "四家立直", "四槓散了", "三家和了"):
            reason = RYU_FROM_T6[jp_tag]
            self.assertEqual(RYU_NAMES[reason], jp_tag)

    def test_mjlog_xml_parsing_melds_and_gzip(self):
        """parse_tenhou_xml decodes UN, INIT, draws/discards, REACH, N (all 5 melds), DORA, AGARI, RYUUKYOKU, gzip."""
        from tenhou6 import _decode_tenhou_xml_meld, parse_external, parse_tenhou_xml

        # Unit check all 5 meld decoders
        # Chi: 4m(13), 5mr(16, called), 6m(21)
        m_chi = _encode_xml_chi(0, 3, 1, [1, 0, 1])
        kind, rel, called, consumed = _decode_tenhou_xml_meld(m_chi)
        self.assertEqual((kind, rel, called, sorted(consumed)), ("chi", 3, 16, [13, 21]))

        # Pon: 5p (kind=13), unused=3, called=52(5pr), from_rel=2
        m_pon = _encode_xml_pon(13, 3, 0, 2)
        kind, rel, called, consumed = _decode_tenhou_xml_meld(m_pon)
        self.assertEqual((kind, rel, called, sorted(consumed)), ("pon", 2, 52, [53, 54]))

        # Kakan: 5p (kind=13), added_off=3 (tid=55), from_rel=2
        m_kakan = _encode_xml_kakan(13, 3, 2)
        kind, rel, added, consumed = _decode_tenhou_xml_meld(m_kakan)
        self.assertEqual((kind, rel, added, sorted(consumed)), ("kakan", 2, 55, [52, 53, 54]))

        # Ankan: E (kind=27, base=108)
        m_ankan = 108 << 8
        kind, rel, called, consumed = _decode_tenhou_xml_meld(m_ankan)
        self.assertEqual((kind, rel, called, consumed), ("ankan", 0, None, [108, 109, 110, 111]))

        # Daiminkan: 5sr (tid=88) from kamicha (rel=3)
        m_dm = (88 << 8) | 3
        kind, rel, called, consumed = _decode_tenhou_xml_meld(m_dm)
        self.assertEqual((kind, rel, called, consumed), ("daiminkan", 3, 88, [89, 90, 91]))

        xml = (
            '<mjloggm ver="2.3">'
            '<GO type="169" lobby="0"/>'
            '<UN n0="%E7%8E%A9%E5%AE%B6A" n1="BotB" n2="BotC" n3="BotD"/>'
            '<INIT seed="0,0,0,1,1,0" ten="250,250,250,250" oya="0" '
            'hai0="0,4,8,12,16,20,36,40,44,72,76,80,108" '
            'hai1="1,5,9,13,17,21,37,41,45,73,77,81,109" '
            'hai2="2,6,10,14,18,22,38,42,46,74,78,82,110" '
            'hai3="3,7,11,15,19,23,39,43,47,75,79,83,111"/>'
            '<T112/><REACH who="0" step="1"/><D112/><REACH who="0" step="2"/>'
            f'<U113/><E16/><N who="2" m="{m_chi}"/>'
            '<DORA hai="52"/>'
            '<AGARI who="0" fromWho="0" sc="250,40,250,-20,250,-10,250,-10" doraHaiUra="4"/>'
            '<INIT seed="1,0,0,1,1,4" ten="290,230,240,240" oya="1" '
            'hai0="0,4,8,12,16,20,36,40,44,72,76,80,108" '
            'hai1="1,5,9,13,17,21,37,41,45,73,77,81,109" '
            'hai2="2,6,10,14,18,22,38,42,46,74,78,82,110" '
            'hai3="3,7,11,15,19,23,39,43,47,75,79,83,111"/>'
            '<RYUUKYOKU type="kaze4" sc="290,0,230,0,240,0,240,0"/>'
            "</mjloggm>"
        )
        parsed = parse_tenhou_xml(xml)
        self.assertEqual(parsed["origin"], "tenhou")
        self.assertEqual(parsed["names"], ["玩家A", "BotB", "BotC", "BotD"])
        ev_types = [e["type"] for e in parsed["events"]]
        self.assertIn("reach", ev_types)
        self.assertIn("reach_accepted", ev_types)
        self.assertIn("chi", ev_types)
        self.assertIn("dora", ev_types)
        self.assertIn("hora", ev_types)
        self.assertIn("ryukyoku", ev_types)
        hora = next(e for e in parsed["events"] if e["type"] == "hora")
        self.assertEqual(hora["deltas"], [4000, -2000, -1000, -1000])
        self.assertEqual(hora["ura_markers"], ["2m"])
        ryu = next(e for e in parsed["events"] if e["type"] == "ryukyoku")
        self.assertIn(ryu["reason"], ("four_winds", "sufuurenta"))

        # Gzip auto-decompression via parse_external(raw_bytes=...)
        gz_parsed = parse_external(raw_bytes=gzip.compress(xml.encode("utf8")))
        self.assertEqual(gz_parsed["names"], ["玩家A", "BotB", "BotC", "BotD"])

    def test_mjai_jsonl_and_json_array_parsing(self):
        from tenhou6 import parse_external, parse_mjai_lines

        rec = make_archived_record(with_riichi_win=True)
        # Strip start_game and end_game to verify auto-wrapping
        inner = rec["events"][1:-1]
        jsonl = "\n".join(json.dumps(ev, ensure_ascii=False) for ev in inner)
        p_jsonl = parse_external(text=jsonl)
        self.assertEqual(p_jsonl["origin"], "mjai")
        self.assertEqual(p_jsonl["events"][0]["type"], "start_game")
        self.assertEqual(p_jsonl["events"][-1]["type"], "end_game")

        arr_text = json.dumps(rec["events"], ensure_ascii=False)
        p_arr = parse_mjai_lines(arr_text)
        self.assertEqual(len(p_arr["events"]), len(rec["events"]))

    def test_tenhou_url_parsing_and_ssrf_rejection(self):
        from tenhou6 import export_tenhou6, fetch_tenhou_url, parse_external

        rec = make_archived_record(with_riichi_win=True)
        t6 = export_tenhou6(rec)
        frag_url = "https://tenhou.net/6/#json=" + urllib.parse.quote(json.dumps(t6, ensure_ascii=False))
        parsed = parse_external(url=frag_url)
        self.assertEqual(parsed["origin"], "tenhou")
        self.assertEqual(len(parsed["events"]), len(rec["events"]))

        # SSRF / non-tenhou domain allowlist enforcement
        for bad_url in (
            "http://127.0.0.1:18687/ping",
            "https://evil.example/6/#json={}",
            "file:///C:/Windows/win.ini",
            "https://tenhou.net.evil.com/0/?log=2020010100gm-00a9-0000-00000000",
            "https://tenhou.net/0/?log=../../etc/passwd",
        ):
            with self.assertRaises(ValueError, msg=f"URL should be rejected: {bad_url}"):
                fetch_tenhou_url(bad_url)

    def test_strict_sanma_rejection(self):
        from tenhou6 import _decode_tenhou_xml_meld, parse_tenhou6, parse_tenhou_xml

        # 1) Tenhou/6 JSON with 3 players
        with self.assertRaises(ValueError):
            parse_tenhou6({"name": ["A", "B", "C"], "rule": {"disp": "三般南喰赤"}, "log": [[0] * 14]})
        # 2) Tenhou/6 JSON with "三" in rule.disp even if 4 names supplied
        with self.assertRaises(ValueError):
            parse_tenhou6({"name": ["A", "B", "C", ""], "rule": {"disp": "三鳳南喰赤"}, "log": [[0] * 17]})
        # 3) Tenhou XML with sanma flag (0x10) in <GO type="...">
        with self.assertRaises(ValueError):
            parse_tenhou_xml('<mjloggm><GO type="16"/></mjloggm>')
        # 4) Tenhou XML kita/nuki meld bit (1 << 5)
        with self.assertRaises(ValueError):
            _decode_tenhou_xml_meld(1 << 5)

    def test_preview_and_import_external_end_to_end(self):
        from serve import atomic
        from tenhou6 import export_tenhou6, import_external, preview_external
        from vault import validate

        rec = make_archived_record(with_riichi_win=True)
        t6_json = json.dumps(export_tenhou6(rec), ensure_ascii=False)
        prev = preview_external(text=t6_json)
        self.assertEqual(prev["hands"], 1)
        self.assertEqual(len(prev["scores"]), 4)
        self.assertEqual(sorted(prev["ranks"]), [1, 2, 3, 4])

        import pxr_review

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            orig_cfg = pxr_review.CONFIG
            pxr_review.CONFIG = folder / "no-pxr-config"
            try:
                res = import_external(prev["token"], seat=0, folder=folder, atomic=atomic)
                self.assertEqual(res["state"], "done")
                self.assertEqual(res["status"], "added")
                saved = folder / f"{res['id']}.json"
                self.assertTrue(saved.is_file())
                loaded = json.loads(saved.read_text("utf8"))
                self.assertEqual(loaded["origin"], "tenhou")
                self.assertGreater(len(loaded["frames"]), 0)
                self.assertIn("A", loaded["frames"][0]["models"])
                self.assertIn("B", loaded["frames"][0]["models"])
                self.assertIn("C", loaded["frames"][0]["models"])
                # Must pass vault validation!
                validate(loaded)

                # Re-importing identical log returns duplicate
                prev2 = preview_external(text=t6_json)
                res2 = import_external(prev2["token"], seat=0, folder=folder, atomic=atomic)
                self.assertEqual(res2["status"], "duplicate")
            finally:
                pxr_review.CONFIG = orig_cfg

    def test_chained_kan_dora_riichi_sanchaho_and_caller_disambiguation(self):
        """Chained kans flush dora properly, riichi sanchaho omits reach_accepted, and rel_hint disambiguates callers."""
        from handlab import sections
        from tenhou6 import _step_external_hand, export_tenhou6, parse_tenhou6

        # 1) Chained kan: seat 0 calls daiminkan on 8s, draws rinshan 9m (actually draws 4th E -> ankan E!) before discarding!
        tehais_ck = [
            ["8s", "8s", "8s", "E", "E", "E", "1m", "2m", "3m", "4p", "5p", "6p", "9m"],
            ["1m", "9m", "1p", "9p", "1s", "9s", "S", "W", "N", "P", "F", "C", "2s"],
            ["2p", "3p", "4p", "2s", "3s", "4s", "6m", "7m", "8m", "S", "W", "N", "P"],
            ["8s", "1m", "2m", "3m", "7m", "8m", "9m", "1p", "2p", "3p", "4s", "5s", "6s"],
        ]
        deck_ck = build_custom_deck(
            tehais_ck,
            oya=3,
            live_draws=["9s", "7s", "6s", "5s"],
            dora_markers=["1m", "2p", "3s"],
            rinshan=["E", "9p"],
        )
        ck_flags = {"dm": False, "an": False}

        def ck_chooser(env, actor, opts, step_no):
            if step_no == 1 and actor == 3:
                return "dahai:8s:0"
            if actor == 0 and not ck_flags["dm"] and "daiminkan:8s,8s,8s" in opts:
                ck_flags["dm"] = True
                return "daiminkan:8s,8s,8s"
            if actor == 0 and ck_flags["dm"] and not ck_flags["an"] and "ankan:E,E,E,E" in opts:
                ck_flags["an"] = True
                return "ankan:E,E,E,E"
            return default_tsumogiri_chooser(env, actor, opts, step_no)

        h_ck = run_scripted_hand(deck_ck, ck_chooser, oya=3, seat=0)
        self.assertTrue(all(ck_flags.values()), f"Chained kans did not fire: {ck_flags}")
        raw_ck = {
            "id": "aa11bb22cc33",
            "seat": 0,
            "rule": "tenhou",
            "events": [{"type": "start_game", "names": ["A", "B", "C", "D"]}]
            + h_ck["events"]
            + [{"type": "end_game"}],
            "results": [h_ck["result"]],
            "frames": h_ck["frames"],
        }
        t6_ck = export_tenhou6(raw_ck)
        parsed_ck = parse_tenhou6(t6_ck)
        p_ck = sections(parsed_ck["events"])[0]
        dora_evs = [ev for ev in p_ck if ev["type"] == "dora"]
        self.assertEqual(len(dora_evs), 2)
        e_ck = _step_external_hand(p_ck, deck_ck, "tenhou")
        self.assertEqual(e_ck.scores(), h_ck["env"].scores())

        # 2) Riichi sanchaho: seat 0 riichi-declares 1m, seats 1,2,3 all ron -> sanchaho, NO reach_accepted!
        tehais_rs = [
            ["1m", "2m", "3m", "4m", "5m", "6m", "2p", "3p", "4p", "6s", "7s", "8s", "E"],
            ["2m", "3m", "4p", "5p", "6p", "2s", "3s", "4s", "P", "P", "P", "S", "S"],
            ["2m", "3m", "4p", "5p", "6p", "3s", "4s", "5s", "F", "F", "F", "W", "W"],
            ["2m", "3m", "4p", "5p", "6p", "5s", "6s", "7s", "C", "C", "C", "N", "N"],
        ]
        deck_rs = build_custom_deck(tehais_rs, oya=0, live_draws=["E"])

        def rs_chooser(env, actor, opts, step_no):
            if step_no == 1 and actor == 0 and "reach_dahai:1m:0" in opts:
                return "reach_dahai:1m:0"
            if "hora" in opts:
                return "hora"
            return "none" if "none" in opts else next(iter(opts))

        h_rs = run_scripted_hand(deck_rs, rs_chooser, oya=0, seat=0, rule="tenhou")
        raw_rs = {
            "id": "bb22cc33dd44",
            "seat": 0,
            "rule": "tenhou",
            "events": [{"type": "start_game", "names": ["A", "B", "C", "D"]}]
            + h_rs["events"]
            + [{"type": "end_game"}],
            "results": [h_rs["result"]],
            "frames": h_rs["frames"],
        }
        t6_rs = export_tenhou6(raw_rs)
        parsed_rs = parse_tenhou6(t6_rs)
        p_rs = sections(parsed_rs["events"])[0]
        self.assertTrue(any(ev["type"] == "reach" for ev in p_rs))
        self.assertFalse(any(ev["type"] == "reach_accepted" for ev in p_rs))
        self.assertTrue(any(ev["type"] == "ryukyoku" and ev["reason"] in ("sanchaho", "three_rons") for ev in p_rs))

        # 3) Caller disambiguation via rel_hint:
        # Seat 0 discards 1m (code 11).
        # Seat 1's next draw is "11p1111" (rel_hint=2 -> across=seat 3, NOT seat 0!).
        # Seat 2's next draw is "11p1111" (rel_hint=2 -> across=seat 0 -> TRUE caller!).
        synthetic_t6 = {
            "name": ["P0", "P1", "P2", "P3"],
            "rule": {"disp": "般南喰赤", "aka51": 1, "aka52": 1, "aka53": 1},
            "log": [[
                [0, 0, 0],
                [25000, 25000, 25000, 25000],
                [19],
                [],
                [11, 12, 13, 14, 15, 16, 22, 23, 24, 32, 33, 34, 41], [19], [11],
                [11, 11, 14, 15, 16, 21, 22, 23, 31, 32, 33, 42, 43], ["11p1111"], [42],
                [11, 11, 17, 18, 19, 24, 25, 26, 34, 35, 36, 44, 45], ["11p1111"], [44],
                [12, 13, 14, 25, 26, 27, 35, 36, 37, 41, 42, 43, 46], [], [],
                ["流局"],
            ]],
        }
        parsed_dis = parse_tenhou6(synthetic_t6)
        pons = [ev for ev in parsed_dis["events"] if ev["type"] == "pon"]
        self.assertEqual(len(pons), 1)
        self.assertEqual(pons[0]["actor"], 2)
        self.assertEqual(pons[0]["target"], 0)

    def test_gzip_bomb_redirect_ssrf_cancel_ttl_and_export_url(self):
        """33 MB gzip bomb rejected, _SafeTenhouRedirectHandler blocks SSRF, cancel/TTL work, export_tenhou6_url round-trips."""
        import threading
        import time
        import urllib.request
        import tenhou6

        # 1) 33 MB gzip bomb rejected cleanly
        bomb = gzip.compress(b"A" * (33 * 1024 * 1024))
        self.assertLess(len(bomb), 200_000)
        with self.assertRaises(ValueError):
            tenhou6._safe_gzip_decompress(bomb)
        with self.assertRaises(ValueError):
            tenhou6.parse_external(raw_bytes=bomb)

        # 2) _SafeTenhouRedirectHandler blocks non-tenhou redirects, allows tenhou.net
        handler = tenhou6._SafeTenhouRedirectHandler()
        base_req = urllib.request.Request("https://tenhou.net/0/log/?2020010100gm-00a9-0000-00000000")
        for bad_target in (
            "https://evil.example/steal",
            "http://127.0.0.1:18687/ping",
            "file:///C:/Windows/win.ini",
            "https://tenhou.net.evil.example/0/log/?abc",
        ):
            with self.assertRaises(ValueError, msg=f"Redirect should be blocked: {bad_target}"):
                handler.redirect_request(base_req, None, 302, "Found", {}, bad_target)
        ok_req = handler.redirect_request(base_req, None, 302, "Found", {}, "https://tenhou.net/0/log/?2020010100gm-00a9-0000-11111111")
        self.assertEqual(ok_req.full_url, "https://tenhou.net/0/log/?2020010100gm-00a9-0000-11111111")

        # 3) cancel_import_external & TTL eviction
        job_id = "testcancel000001"
        stale_id = "teststale0000002"
        stop_ev = threading.Event()
        with tenhou6._STATE_LOCK:
            tenhou6._IMPORT_JOBS[job_id] = {
                "state": "working", "job": job_id, "id": "a1b2c3d4e5f6",
                "status": "added", "hands": 1, "frames": 1, "done": 0, "total": 3, "error": "",
            }
            tenhou6._JOB_META[job_id] = {"stop": stop_ev, "futures": [], "created_at": time.monotonic(), "finished_at": None}
            tenhou6._IMPORT_JOBS[stale_id] = {
                "state": "done", "job": stale_id, "id": "b1b2c3d4e5f6",
                "status": "added", "hands": 1, "frames": 1, "done": 3, "total": 3, "error": "",
            }
            tenhou6._JOB_META[stale_id] = {
                "stop": threading.Event(), "futures": [],
                "created_at": time.monotonic() - tenhou6._JOB_TTL - 10,
                "finished_at": time.monotonic() - tenhou6._JOB_TTL - 10,
            }
        try:
            cres = tenhou6.cancel_import_external(job_id)
            self.assertEqual(cres["state"], "cancelled")
            self.assertTrue(cres["cancelled"])
            self.assertTrue(stop_ev.is_set())
            # TTL pruning should have evicted stale_id automatically
            with tenhou6._STATE_LOCK:
                self.assertNotIn(stale_id, tenhou6._IMPORT_JOBS)
        finally:
            with tenhou6._STATE_LOCK:
                tenhou6._IMPORT_JOBS.pop(job_id, None)
                tenhou6._JOB_META.pop(job_id, None)
                tenhou6._IMPORT_JOBS.pop(stale_id, None)
                tenhou6._JOB_META.pop(stale_id, None)

        # 4) export_tenhou6_url round-trips through parse_external(url=...)
        rec = make_archived_record(with_riichi_win=True)
        viewer_url = tenhou6.export_tenhou6_url(rec)
        self.assertTrue(viewer_url.startswith("https://tenhou.net/6/#json="))
        parsed_u = tenhou6.parse_external(url=viewer_url)
        self.assertEqual(len(parsed_u["events"]), len(rec["events"]))

    def test_final_hand_unclaimed_kyotaku_award_and_tiebreak(self):
        """Final-hand unclaimed kyotaku goes to 1st (seat-order tie-break); untouched on non-final hands; not double-awarded on hora."""
        import tenhou6

        dummy_tehais = [["1m"] * 13 for _ in range(4)]

        # 1) Final draw with tied top score (seats 1 and 2 tied at 26000) + 1 initial kyotaku + 1 reach_accepted -> seat 1 wins +2000
        ev_tie = [
            {"type": "start_game", "names": ["A", "B", "C", "D"]},
            {
                "type": "start_kyoku", "bakaze": "S", "kyoku": 4, "honba": 0, "kyotaku": 1, "oya": 3,
                "dora_marker": "1m", "scores": [24000, 26000, 26000, 23000], "tehais": dummy_tehais,
            },
            {"type": "reach_accepted", "actor": 0},
            {"type": "ryukyoku", "reason": "exhaustive_draw", "deltas": [0, 0, 0, 0]},
            {"type": "end_kyoku"},
            {"type": "end_game"},
        ]
        scores_tie, ranks_tie, hands_n = tenhou6._final_scores_from_events(ev_tie)
        self.assertEqual(hands_n, 1)
        self.assertEqual(scores_tie, [23000, 28000, 26000, 23000])
        self.assertEqual(ranks_tie, [3, 1, 2, 4])

        # 2) Non-final draw does NOT award kyotaku; final hand ends in hora -> kyotaku NOT double-awarded
        rec_win = make_archived_record(with_riichi_win=True)
        h_win = rec_win["events"][1:-1]  # includes reach_accepted + hora
        # Build 2-hand record: hand 0 = draw with kyotaku=1, hand 1 = riichi win (hora)
        tehais_draw = [
            ["1m", "9m", "1p", "9p", "1s", "9s", "E", "S", "W", "2m", "3m", "4m", "5m"],
            ["2m", "3m", "4m", "2p", "3p", "4p", "2s", "3s", "4s", "6m", "7m", "8m", "6p"],
            ["5p", "6p", "7p", "5s", "6s", "7s", "2m", "3m", "4m", "7s", "8s", "8p", "8p"],
            ["2p", "3p", "4p", "2s", "3s", "4s", "6s", "7s", "8s", "6m", "7m", "8m", "N"],
        ]
        deck_draw = build_custom_deck(tehais_draw, oya=0, live_draws=["P"])
        h_draw = run_scripted_hand(
            deck_draw,
            lambda e, a, o, s: "ryukyoku" if "ryukyoku" in o else default_tsumogiri_chooser(e, a, o, s),
            oya=0, kyotaku=1, scores=[26000, 25000, 24000, 24000],
        )
        # Non-final hand result must NOT award kyotaku to seat 0
        self.assertEqual(h_draw["result"]["scores"], [26000, 25000, 24000, 24000])

        # Final hand ending in hora: _final_scores_from_events does not double-add kyotaku
        ev_two = [{"type": "start_game", "names": ["A", "B", "C", "D"]}] + h_draw["events"] + h_win + [{"type": "end_game"}]
        scores_win, _, hands_two = tenhou6._final_scores_from_events(ev_two)
        self.assertEqual(hands_two, 2)
        self.assertEqual(scores_win, rec_win["results"][0]["scores"])


if __name__ == "__main__":
    unittest.main()

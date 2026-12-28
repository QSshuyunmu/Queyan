"""Core engine, Miai agreement formula, blunder/tie/riichi-split, Match & Coach tests."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
from _fixtures import REPO_ROOT, build_custom_deck, find_node, run_scripted_hand


def _extract_js_function(source, name):
    """Extract a top-level JS function body by balanced brace matching."""
    marker = f"function {name}("
    start = source.find(marker)
    if start < 0:
        raise AssertionError(f"Could not find `{marker}` in live.html")
    brace_start = source.find("{", start)
    depth = 0
    in_str = None
    escaped = False
    for idx in range(brace_start, len(source)):
        ch = source[idx]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[start : idx + 1]
    raise AssertionError(f"Unbalanced braces while extracting `{name}`")


def _run_js_eval(frames, manual=False):
    """Execute the real dist(), pxrDist(), calcTotals() from live.html via Node.js."""
    node = find_node()
    if not node:
        raise unittest.SkipTest("node executable not found on PATH or NODE_EXE")
    html = (REPO_ROOT / "live.html").read_text("utf8")
    fn_dist = _extract_js_function(html, "dist")
    fn_pxr = _extract_js_function(html, "pxrDist")
    fn_totals = _extract_js_function(html, "calcTotals")

    script = (
        fn_dist
        + "\n"
        + fn_pxr
        + "\n"
        + fn_totals
        + "\n"
        + """
const fs = require('fs');
const payload = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const frames = payload.frames;
const manual = Boolean(payload.manual);
const stats = calcTotals(frames, null, manual);
const perFrame = frames.map(f => ({
  A: dist(f, 'A', false),
  A_cut: dist(f, 'A', true),
  P: dist(f, 'P', false),
  P_cut: dist(f, 'P', true),
}));
console.log(JSON.stringify({ stats, perFrame }));
"""
    )
    with tempfile.TemporaryDirectory() as tmp:
        js_path = Path(tmp) / "eval_harness.js"
        in_path = Path(tmp) / "input.json"
        js_path.write_text(script, encoding="utf8")
        in_path.write_text(json.dumps({"frames": frames, "manual": manual}), encoding="utf8")
        proc = subprocess.run(
            [node, str(js_path), str(in_path)],
            capture_output=True,
            text=True,
            encoding="utf8",
            timeout=15,
        )
        if proc.returncode != 0:
            raise AssertionError(f"JS eval harness failed:\n{proc.stderr}")
        return json.loads(proc.stdout)


def _mk_frame(options_keys, chosen, weights, skip=False, input_source="manual", pxr_row=None, error=False):
    opts = {k: {"type": k.split(":")[0]} for k in options_keys}
    if error:
        models = {"A": {"error": "inference timeout"}}
    elif weights is None:
        models = {}
    else:
        models = {"A": {k: [w, -idx * 0.5, 10.0 - idx * 0.5] for idx, (k, w) in enumerate(weights.items())}}
    f = {
        "view": {"options": opts},
        "chosen": chosen,
        "skip": skip,
        "inputSource": input_source,
        "models": models,
    }
    if pxr_row is not None:
        f["pxrRow"] = pxr_row
    return f


class TestMiaiAgreementFormula(unittest.TestCase):
    def test_agreement_formula_and_4decimal_sum_rounding(self):
        """Agreement is Math.round(sum(p[played]/max(p)) * 1e4) / 1e4 / n."""
        # Frame 1: played/best = 1/3 = 0.3333333...
        # Frame 2: played/best = 2/7 = 0.2857142...
        # Frame 3: played/best = 1/1 = 1.0
        # Exact credit sum = 1.619047619... -> rounded to 4 dec = 1.6190 -> / 3 = 0.539666666...
        frames = [
            _mk_frame(
                ["dahai:1m:0", "dahai:2m:0"],
                "dahai:2m:0",
                {"dahai:1m:0": 3.0, "dahai:2m:0": 1.0},
            ),
            _mk_frame(
                ["dahai:1p:0", "dahai:2p:0"],
                "dahai:2p:0",
                {"dahai:1p:0": 7.0, "dahai:2p:0": 2.0},
            ),
            _mk_frame(
                ["dahai:1s:0", "dahai:2s:0"],
                "dahai:1s:0",
                {"dahai:1s:0": 5.0, "dahai:2s:0": 1.0},
            ),
        ]
        res = _run_js_eval(frames)
        st = res["stats"]["A"]
        self.assertEqual(st["n"], 3)
        self.assertEqual(st["hits"], 1)
        expected_credit_rounded = round((1.0 / 3.0 + 2.0 / 7.0 + 1.0) * 1e4) / 1e4
        expected_agreement = expected_credit_rounded / 3.0
        self.assertAlmostEqual(st["agreement"], expected_agreement, places=12)
        # Verify it actually applied the 4-decimal rounding (distinct from raw average)
        raw_avg = (1.0 / 3.0 + 2.0 / 7.0 + 1.0) / 3.0
        self.assertNotAlmostEqual(st["agreement"], raw_avg, places=7)

    def test_blunder_threshold_strictly_below_001(self):
        """A move with p < 0.01 is a blunder; p == 0.01 and p > 0.01 are NOT blunders."""
        frames = [
            # p = 0.00999 -> blunder (and bad5, bad10)
            _mk_frame(
                ["dahai:1m:0", "dahai:9m:0"],
                "dahai:9m:0",
                {"dahai:1m:0": 0.99001, "dahai:9m:0": 0.00999},
            ),
            # p = 0.01 exactly -> NOT blunder, but IS bad5 (<0.05) and bad10 (<0.10)
            _mk_frame(
                ["dahai:1m:0", "dahai:8m:0"],
                "dahai:8m:0",
                {"dahai:1m:0": 0.99, "dahai:8m:0": 0.01},
            ),
            # p = 0.05 exactly -> NOT bad5, IS bad10 (<0.10)
            _mk_frame(
                ["dahai:1m:0", "dahai:7m:0"],
                "dahai:7m:0",
                {"dahai:1m:0": 0.95, "dahai:7m:0": 0.05},
            ),
            # p = 0.10 exactly -> NOT bad10
            _mk_frame(
                ["dahai:1m:0", "dahai:6m:0"],
                "dahai:6m:0",
                {"dahai:1m:0": 0.90, "dahai:6m:0": 0.10},
            ),
        ]
        res = _run_js_eval(frames)
        self.assertTrue(res["perFrame"][0]["A"]["bad"])
        self.assertFalse(res["perFrame"][1]["A"]["bad"])
        self.assertFalse(res["perFrame"][2]["A"]["bad"])
        self.assertFalse(res["perFrame"][3]["A"]["bad"])
        st = res["stats"]["A"]
        self.assertEqual(st["n"], 4)
        self.assertEqual(st["bad"], 1)
        self.assertEqual(st["bad5"], 2)
        self.assertEqual(st["bad10"], 3)

    def test_tie_top_pick_matching(self):
        """When multiple options tie for highest probability, playing ANY tied option counts as a hit."""
        frames = [
            _mk_frame(
                ["dahai:1m:0", "dahai:2m:0", "dahai:3m:0"],
                "dahai:2m:0",
                {"dahai:1m:0": 0.45, "dahai:2m:0": 0.45, "dahai:3m:0": 0.10},
            ),
            _mk_frame(
                ["dahai:1m:0", "dahai:2m:0", "dahai:3m:0"],
                "dahai:1m:0",
                {"dahai:1m:0": 0.45, "dahai:2m:0": 0.45, "dahai:3m:0": 0.10},
            ),
        ]
        res = _run_js_eval(frames)
        self.assertTrue(res["perFrame"][0]["A"]["agree"])
        self.assertTrue(res["perFrame"][1]["A"]["agree"])
        st = res["stats"]["A"]
        self.assertEqual(st["hits"], 2)
        self.assertAlmostEqual(st["agreement"], 1.0, places=9)

    def test_riichi_two_stage_split(self):
        """Riichi declaration and riichi discard are scored as two separate stages."""
        # Two reach_dahai options + one non-riichi option:
        # Stage 1 (!cut): 'reach' weight = 0.6 + 0.2 = 0.8 vs 'dahai:9m:0' = 0.2 -> played='reach' is top pick (credit 1.0)
        # Stage 2 (cut=true): conditional weights reach_dahai:1m:0 = 0.6 (p=0.75) vs reach_dahai:2m:0 = 0.2 (p=0.25)
        #   played = reach_dahai:2m:0 -> credit = 0.25 / 0.75 = 1/3
        frame_two_cuts = _mk_frame(
            ["reach_dahai:1m:0", "reach_dahai:2m:0", "dahai:9m:0"],
            "reach_dahai:2m:0",
            {"reach_dahai:1m:0": 0.6, "reach_dahai:2m:0": 0.2, "dahai:9m:0": 0.2},
        )
        res = _run_js_eval([frame_two_cuts])
        stage1 = res["perFrame"][0]["A"]
        stage2 = res["perFrame"][0]["A_cut"]
        self.assertEqual(stage1["played"], "reach")
        self.assertTrue(stage1["agree"])
        self.assertAlmostEqual(stage1["out"]["reach"]["p"], 0.8, places=9)
        self.assertEqual(stage2["played"], "reach_dahai:2m:0")
        self.assertFalse(stage2["agree"])
        self.assertAlmostEqual(stage2["out"]["reach_dahai:2m:0"]["p"], 0.25, places=9)
        st = res["stats"]["A"]
        self.assertEqual(st["n"], 2)
        self.assertEqual(st["hits"], 1)
        expected = round((1.0 + 1.0 / 3.0) * 1e4) / 1e4 / 2.0
        self.assertAlmostEqual(st["agreement"], expected, places=12)

        # Single reach_dahai option: stage 2 has only 1 option -> forced, excluded! Only stage 1 counts.
        frame_one_cut = _mk_frame(
            ["reach_dahai:1m:0", "dahai:9m:0"],
            "reach_dahai:1m:0",
            {"reach_dahai:1m:0": 0.7, "dahai:9m:0": 0.3},
        )
        res_one = _run_js_eval([frame_one_cut])
        self.assertEqual(res_one["stats"]["A"]["n"], 1)
        self.assertEqual(res_one["stats"]["A"]["hits"], 1)

    def test_forced_overridden_error_and_manual_exclusion(self):
        """Forced single-option, skip/overridden, error/missing models, and auto moves (when manual=true) are excluded."""
        frames = [
            # Forced (single option) -> excluded
            _mk_frame(["dahai:1m:1"], "dahai:1m:1", {"dahai:1m:1": 1.0}),
            # Overridden / preempted call (skip=True) -> excluded
            _mk_frame(
                ["chi:2m,3m", "none"],
                "chi:2m,3m",
                {"chi:2m,3m": 0.8, "none": 0.2},
                skip=True,
            ),
            # Error model -> excluded
            _mk_frame(["dahai:1m:0", "dahai:2m:0"], "dahai:1m:0", None, error=True),
            # Missing model -> excluded
            _mk_frame(["dahai:1m:0", "dahai:2m:0"], "dahai:1m:0", None, error=False),
            # Auto move (included when manual=False, excluded when manual=True)
            _mk_frame(
                ["dahai:1m:0", "dahai:2m:0"],
                "dahai:1m:0",
                {"dahai:1m:0": 0.8, "dahai:2m:0": 0.2},
                input_source="auto",
            ),
            # Valid manual move -> included
            _mk_frame(
                ["dahai:3m:0", "dahai:4m:0"],
                "dahai:4m:0",
                {"dahai:3m:0": 0.6, "dahai:4m:0": 0.4},
                input_source="manual",
            ),
        ]
        all_res = _run_js_eval(frames, manual=False)
        self.assertEqual(all_res["stats"]["A"]["n"], 2)
        manual_res = _run_js_eval(frames, manual=True)
        self.assertEqual(manual_res["stats"]["A"]["n"], 1)
        self.assertAlmostEqual(manual_res["stats"]["A"]["agreement"], round((0.4 / 0.6) * 1e4) / 1e4, places=10)

    def test_pxr_dist_merges_same_tile_tedashi_and_tsumogiri(self):
        """PxR scores map tsumogiri key (:1) to tedashi (:0) when player chose tedashi."""
        frame = _mk_frame(
            ["dahai:5m:0", "dahai:5m:1", "dahai:9p:0"],
            "dahai:5m:0",
            {"dahai:5m:0": 0.5, "dahai:5m:1": 0.3, "dahai:9p:0": 0.2},
            pxr_row={"dahai:5m:1": 0.85, "dahai:9p:0": 0.15},
        )
        res = _run_js_eval([frame])
        p_dist = res["perFrame"][0]["P"]
        self.assertTrue(p_dist["judge"])
        self.assertTrue(p_dist["agree"])
        self.assertAlmostEqual(p_dist["out"]["dahai:5m:0"]["p"], 0.85, places=9)
        self.assertEqual(res["stats"]["P"]["n"], 1)
        self.assertEqual(res["stats"]["P"]["hits"], 1)


class TestCoreAndLifecycle(unittest.TestCase):
    def test_tile_key_and_masked_helpers(self):
        from core import key, masked, tile

        # Red fives at tile IDs 16, 52, 88
        self.assertEqual(tile(16), "5mr")
        self.assertEqual(tile(52), "5pr")
        self.assertEqual(tile(88), "5sr")
        self.assertEqual(tile(17), "5m")
        self.assertEqual(tile(108), "E")
        self.assertEqual(tile(135), "C")

        # key() formatting
        self.assertEqual(key({"type": "dahai", "pai": "5mr", "tsumogiri": True}), "dahai:5mr:1")
        self.assertEqual(key({"type": "reach_dahai", "pai": "1p", "tsumogiri": False}), "reach_dahai:1p:0")
        self.assertEqual(key({"type": "chi", "consumed": ["6p", "4p"]}), "chi:4p,6p")
        self.assertEqual(key({"type": "pon", "consumed": ["5mr", "5m"]}), "pon:5m,5mr")
        self.assertEqual(key({"type": "kakan", "pai": "5pr"}), "kakan:5pr")
        self.assertEqual(key({"type": "hora"}), "hora")

        # masked() hides opponent hands and draws
        evs = [
            {"type": "start_game", "names": ["A", "B", "C", "D"]},
            {
                "type": "start_kyoku",
                "tehais": [["1m"] * 13, ["2m"] * 13, ["3m"] * 13, ["4m"] * 13],
            },
            {"type": "tsumo", "actor": 0, "pai": "5m"},
            {"type": "tsumo", "actor": 1, "pai": "6m"},
        ]
        m0 = masked(evs, 0)
        self.assertEqual(m0[0]["id"], 0)
        self.assertEqual(m0[1]["tehais"][0], ["1m"] * 13)
        self.assertEqual(m0[1]["tehais"][1], ["?"] * 13)
        self.assertEqual(m0[2]["pai"], "5m")
        self.assertEqual(m0[3]["pai"], "?")

    def test_visible_riichi_carryover_and_kakan(self):
        from core import visible

        hist = [
            {"type": "start_game"},
            {"type": "start_kyoku"},
            {"type": "reach", "actor": 0},
            {"type": "dahai", "actor": 0, "pai": "5m", "tsumogiri": False},
            # Seat 1 pons seat 0's riichi tile -> seat 0's next discard carries the sideways riichi flag!
            {"type": "pon", "actor": 1, "target": 0, "pai": "5m", "consumed": ["5m", "5mr"]},
            {"type": "dahai", "actor": 1, "pai": "9p", "tsumogiri": False},
            {"type": "dahai", "actor": 0, "pai": "1s", "tsumogiri": True},
            {"type": "kakan", "actor": 1, "pai": "5m", "consumed": ["5m", "5m", "5mr"]},
        ]
        rivers, melds, last = visible(hist)
        self.assertEqual(rivers[0], [["1s", True]])
        self.assertEqual(rivers[1], [["9p", False]])
        self.assertEqual(len(melds[1]), 1)
        self.assertEqual(melds[1][0]["added"], "5m")
        self.assertIsNone(last)

    def test_match_lifecycle_and_presets(self):
        from core import Match

        m = Match(seed=7, review=False, seat=1, bots="AAA")
        try:
            self.assertEqual(m.seat, 1)
            self.assertEqual(m.bots, "AAA")
            self.assertEqual(m.names[1], "自家")
            self.assertEqual([m.names[i] for i in (2, 3, 0)], ["Miai A", "Miai A", "Miai A"])

            st = m.status()
            self.assertEqual(st["id"], m.id)
            self.assertEqual(st["bots"], "AAA")
            self.assertNotIn("coach", st)

            # Advance until seat 1 is actionable
            for _ in range(8):
                if m.actionable:
                    break
                m.step()
            self.assertTrue(m.actionable)

            # Illegal action must raise ValueError
            with self.assertRaises(ValueError):
                m.step("dahai:INVALID:0")

            # Legal action advances seq and records a frame
            prev_seq = m.seq
            prev_frames = len(m.frames)
            legal_key = next(iter(m.opts[m.seat]))
            m.step(legal_key)
            self.assertEqual(m.seq, prev_seq + 1)
            self.assertEqual(len(m.frames), prev_frames + 1)
            self.assertEqual(m.frames[-1]["chosen"], legal_key)
            self.assertEqual(m.botErrors, [])
        finally:
            m.abandon()

    def test_coach_lifecycle_and_caching(self):
        from core import Match

        m = Match(seed=11, review=True, seat=0, bots="BBB", coach=True)
        try:
            # Coach mode forces review=False
            self.assertTrue(m.coach)
            self.assertFalse(m.review)
            self.assertTrue(m.actionable)

            st = m.status()
            self.assertIn("coach", st)
            coach_eval = st["coach"]
            self.assertEqual(set(coach_eval.keys()), {"A", "B", "C"})
            for b in "ABC":
                self.assertNotIn("error", coach_eval[b])
                self.assertTrue(set(m.opts[0]).issubset(coach_eval[b].keys()))

            # Second call on same seq returns cached object
            self.assertIs(m.coach_eval(), coach_eval)

            # coach_pxr_raw produces valid single-frame payload
            raw = m.coach_pxr_raw()
            self.assertEqual(raw["seat"], 0)
            self.assertEqual(len(raw["frames"]), 1)
            self.assertEqual(raw["frames"][0]["at"], len(m.history))

            # Stepping advances seq; on the next actionable turn coach_eval computes fresh results
            act_k = next(k for k in m.opts[0] if k.startswith("dahai:"))
            m.step(act_k)
            for _ in range(8):
                if m.actionable or m.hold:
                    break
                m.step()
            if m.actionable and not m.hold:
                next_eval = m.coach_eval()
                self.assertIsNot(next_eval, coach_eval)
                self.assertEqual(set(next_eval.keys()), {"A", "B", "C"})
        finally:
            m.abandon()

    def test_preempted_call_marks_skip_and_blocked(self):
        """When seat 0's chi is overridden by seat 2's pon, frame['skip'] is True and blocked is populated."""
        # Seat 3 (oya=3) discards 5m; Seat 0 can chi 4m,6m; Seat 2 can pon 5m,5m (higher priority!)
        tehais = [
            ["4m", "6m", "1p", "2p", "3p", "7p", "8p", "9p", "2s", "3s", "4s", "E", "S"],
            ["1m", "9m", "1p", "9p", "1s", "9s", "E", "S", "W", "N", "P", "F", "C"],
            ["5m", "5mr", "1p", "2p", "3p", "4p", "5p", "6p", "7s", "8s", "9s", "P", "F"],
            ["5m", "1m", "2m", "3m", "7m", "8m", "9m", "1s", "2s", "3s", "W", "N", "C"],
        ]
        deck = build_custom_deck(tehais, oya=3, live_draws=["9s", "8s", "7s", "6s"])

        def chooser(env, actor, opts, step_no):
            if step_no == 1 and actor == 3:
                return "dahai:5m:0"
            if actor == 0 and any(k.startswith("chi:") for k in opts):
                return next(k for k in opts if k.startswith("chi:"))
            if actor == 2 and any(k.startswith("pon:") for k in opts):
                return next(k for k in opts if k.startswith("pon:"))
            if "hora" in opts:
                return "hora"
            if "none" in opts:
                return "none"
            return next((k for k in opts if k.startswith("dahai:") and k.endswith(":1")), next(iter(opts)))

        hand = run_scripted_hand(deck, chooser, oya=3, seat=0)
        chi_frames = [f for f in hand["frames"] if f["chosen"].startswith("chi:")]
        self.assertEqual(len(chi_frames), 1)
        self.assertTrue(chi_frames[0]["skip"])
        self.assertIsNotNone(chi_frames[0]["blocked"])
        self.assertEqual(chi_frames[0]["blocked"]["choice"], "chi")
        self.assertEqual(chi_frames[0]["blocked"]["by"], [[2, "pon"]])

    def test_review_pool_workers_and_coach_prewarm_bit_identical(self):
        """Review pool uses >=2 workers (3 on >=4 cores) and coach_lanes pre-warming matches cold Reader bit-for-bit."""
        import os
        import core

        self.assertGreaterEqual(core.pool._max_workers, 2)
        if (os.cpu_count() or 1) >= 4:
            self.assertEqual(core.pool._max_workers, 3)
        self.assertTrue(hasattr(core, "coach_lanes"))

        m = core.Match(seed=13, review=False, seat=0, bots="ABC", coach=True)
        try:
            # Take one move and let opponent turns advance so coach_lanes pre-warms
            act_k = next(k for k in m.opts[0] if k.startswith("dahai:"))
            m.step(act_k)
            for _ in range(8):
                if m.actionable or m.hold:
                    break
                m.step()
            self.assertTrue(m.actionable and not m.hold)
            warm_out = m.coach_eval()
            hist = list(m.history)
            for b in "ABC":
                cold_r = core.Reader(0, b)
                try:
                    cold_out = cold_r.run(hist, True)
                finally:
                    cold_r.close()
                self.assertEqual(set(warm_out[b].keys()), set(cold_out.keys()))
                for k, vals in cold_out.items():
                    for wv, cv in zip(warm_out[b][k], vals):
                        self.assertAlmostEqual(wv, cv, places=6)
        finally:
            m.abandon()


if __name__ == "__main__":
    unittest.main()

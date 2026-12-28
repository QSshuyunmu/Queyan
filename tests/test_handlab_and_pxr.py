"""HandLab playback/mutations/continuations/rules, review_edits DAG, and pxr_review state tests."""
import json
import sys
import tempfile
import unittest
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


class TestHandlab(unittest.TestCase):
    def test_sections_build_wall_replay_enrich_and_timeline(self):
        import handlab

        rec = make_archived_record(with_riichi_win=True)
        hands = handlab.sections(rec["events"])
        self.assertEqual(len(hands), 1)
        h = hands[0]

        # Complete wall validation passes
        deck, known = handlab.build_wall(h, rec["decks"]["0"])
        self.assertEqual(deck, rec["decks"]["0"])
        self.assertNotIn(None, known)

        # Reconstructed wall without complete deck also replays cleanly
        rebuilt_deck, partial = handlab.build_wall(h, None)
        self.assertEqual(sorted(rebuilt_deck), list(range(136)))
        self.assertIn(None, partial)
        e, acts = handlab.replay(h, rebuilt_deck, rule="tenhou")
        self.assertTrue(e.done())
        self.assertGreater(len(acts), 0)

        # Tampered deck rejected (swap two slots with distinct tile faces)
        from core import tile

        bad_deck = list(rec["decks"]["0"])
        swap_i = next(i for i in range(1, 52) if tile(bad_deck[i]) != tile(bad_deck[0]))
        bad_deck[0], bad_deck[swap_i] = bad_deck[swap_i], bad_deck[0]
        with self.assertRaises(ValueError):
            handlab.build_wall(h, bad_deck)

        # enrich attaches mountains, peek, waitInfo
        enriched = handlab.enrich(json.loads(json.dumps(rec)))
        self.assertEqual(len(enriched["mountains"]), 1)
        self.assertIn("peek", enriched["frames"][0])
        self.assertIn("waitInfo", enriched["frames"][0])
        self.assertTrue(len(enriched["frames"][0]["waitInfo"]) > 0)

        # timeline returns full step-by-step trace
        tl = handlab.timeline(rec, 0)
        self.assertIn("steps", tl)
        self.assertGreater(len(tl["steps"]), 4)
        self.assertEqual(tl["steps"][0]["action"]["type"], "start_kyoku")

    def test_rule_switch_tenhou_vs_mjsoul_on_triple_ron(self):
        """Same triple-ron deck produces abortive draw under tenhou rule vs 3x hora under mjsoul rule."""
        import handlab

        tehais = [
            ["1m", "9m", "1p", "9p", "1s", "9s", "2m", "8m", "2p", "8p", "2s", "8s", "E"],
            ["2m", "3m", "4p", "5p", "6p", "2s", "3s", "4s", "P", "P", "P", "S", "S"],
            ["2m", "3m", "4p", "5p", "6p", "3s", "4s", "5s", "F", "F", "F", "W", "W"],
            ["2m", "3m", "4p", "5p", "6p", "5s", "6s", "7s", "C", "C", "C", "N", "N"],
        ]
        deck = build_custom_deck(tehais, oya=0, live_draws=["E"])

        def triple_ron_chooser(env, actor, opts, step_no):
            if step_no == 1 and actor == 0:
                return "dahai:1m:0"
            if "hora" in opts:
                return "hora"
            return "none" if "none" in opts else next(iter(opts))

        h_tenhou = run_scripted_hand(deck, triple_ron_chooser, oya=0, rule="tenhou")
        h_mjsoul = run_scripted_hand(deck, triple_ron_chooser, oya=0, rule="mjsoul")

        e_tenhou, _ = handlab.replay(h_tenhou["events"], deck, rule="tenhou")
        e_mjsoul, _ = handlab.replay(h_mjsoul["events"], deck, rule="mjsoul")

        self.assertEqual(e_tenhou.scores(), [25000, 25000, 25000, 25000])
        self.assertEqual(len(e_tenhou.win_results), 0)
        self.assertEqual(len(e_mjsoul.win_results), 3)
        self.assertLess(e_mjsoul.scores()[0], 25000)

    def test_practice_mutation_advance_and_undo(self):
        import handlab

        rec = make_archived_record(with_riichi_win=True)
        g = handlab.practice(rec, 0)
        g.undoStack = []
        g.branchLog = []
        try:
            self.assertTrue(g.isOriginal)
            self.assertTrue(g.actionable)

            # Undo at start raises ValueError
            with self.assertRaises(ValueError):
                handlab.undo_training(g)

            # Pick an alternative discard (not riichi) -> advances and records undo point
            alt_k = next(k for k in g.opts[0] if k.startswith("dahai:"))
            st = handlab.advance_training(g, alt_k)
            self.assertTrue(st["canUndo"])
            self.assertEqual(len(st["branchLog"]), 1)

            # Undo restores previous position
            u = handlab.undo_training(g)
            try:
                st_u = handlab.training_state(u)
                self.assertFalse(st_u["canUndo"])
                self.assertEqual(len(st_u["branchLog"]), 0)
                self.assertEqual(sorted(st_u["view"]["cards"]), sorted(rec["frames"][0]["view"]["cards"]))
            finally:
                u.close()
        finally:
            g.close()

    def test_continuation_follow_calls(self):
        """follow_calls evaluates post-call discard distributions for legal pon/chi options."""
        import handlab

        # Seat 3 (oya=3) discards 5m; Seat 0 has 4m, 6m (chi) and 5m, 5mr (pon)
        tehais = [
            ["4m", "5m", "5mr", "6m", "2p", "3p", "4p", "7p", "8p", "9p", "2s", "3s", "E"],
            ["1m", "9m", "1p", "9p", "1s", "9s", "E", "S", "W", "N", "P", "F", "C"],
            ["1m", "2m", "3m", "1p", "2p", "3p", "4s", "5s", "6s", "7s", "8s", "9s", "S"],
            ["5m", "7m", "8m", "9m", "5p", "6p", "7p", "1s", "2s", "3s", "W", "N", "C"],
        ]
        deck = build_custom_deck(tehais, oya=3, live_draws=["9s", "8s", "7s", "6s"])

        def chooser(env, actor, opts, step_no):
            if step_no == 1 and actor == 3:
                return "dahai:5m:0"
            return default_tsumogiri_chooser(env, actor, opts, step_no)

        hand = run_scripted_hand(deck, chooser, oya=3, seat=0)
        raw = {
            "id": "cafebabe0001",
            "seat": 0,
            "rule": "tenhou",
            "decks": {"0": deck},
            "events": [{"type": "start_game", "names": ["自家", "Miai A", "Miai B", "Miai C"]}]
            + hand["events"]
            + [{"type": "end_game"}],
            "results": [hand["result"]],
            "frames": hand["frames"],
        }
        call_idx = next(
            i for i, f in enumerate(raw["frames"]) if any(k.startswith(("pon:", "chi:")) for k in f["view"]["options"])
        )
        cont = handlab.follow_calls(raw, call_idx, tracks="A")
        self.assertTrue(any(k.startswith("pon:") for k in cont))
        self.assertTrue(any(k.startswith("chi:") for k in cont))
        for call_k, per_model in cont.items():
            self.assertIn("A", per_model)
            self.assertGreater(len(per_model["A"]), 0)
            self.assertIn("pai", per_model["A"][0])
            self.assertIn("p", per_model["A"][0])

    def test_shanten_accuracy_and_bool_rejection(self):
        import handlab

        # Complete standard hand (14 tiles) -> -1
        self.assertEqual(
            handlab.shanten(["1m", "2m", "3m", "4m", "5mr", "6m", "2p", "3p", "4p", "6s", "7s", "8s", "E", "E"]),
            -1,
        )
        # Tenpai standard hand (13 tiles) -> 0
        self.assertEqual(
            handlab.shanten(["1m", "2m", "3m", "4m", "5mr", "6m", "2p", "3p", "4p", "6s", "7s", "8s", "E"]),
            0,
        )
        # Complete chiitoitsu (14 tiles) -> -1; tenpai chiitoitsu (13 tiles) -> 0
        self.assertEqual(
            handlab.shanten(["1m", "1m", "3m", "3m", "5pr", "5p", "7p", "7p", "2s", "2s", "8s", "8s", "E", "E"]),
            -1,
        )
        self.assertEqual(
            handlab.shanten(["1m", "1m", "3m", "3m", "5pr", "5p", "7p", "7p", "2s", "2s", "8s", "8s", "E"]),
            0,
        )
        # Tenpai kokushi (13-wait) -> 0; complete kokushi -> -1
        kokushi13 = ["1m", "9m", "1p", "9p", "1s", "9s", "E", "S", "W", "N", "P", "F", "C"]
        self.assertEqual(handlab.shanten(kokushi13), 0)
        self.assertEqual(handlab.shanten(kokushi13 + ["1m"]), -1)
        # Open hand with meld_count=1 (10 tiles, tenpai) -> 0
        self.assertEqual(
            handlab.shanten(["1m", "2m", "3m", "4p", "5p", "6p", "7s", "8s", "9s", "P"], meld_count=1),
            0,
        )
        # bool meld_count strictly rejected
        with self.assertRaises(ValueError):
            handlab.shanten(kokushi13, meld_count=True)
        with self.assertRaises(ValueError):
            handlab.shanten(kokushi13, meld_count=False)

    def test_enrich_cache_key_isolation_with_need_end(self):
        import handlab

        rec_complete = make_archived_record(with_riichi_win=True)
        # Populate cache with need_end=False (deposits & pao already present)
        out1 = handlab.enrich(json.loads(json.dumps(rec_complete)))
        self.assertIn("deposits", out1["results"][0])

        # Strip deposits & pao so need_end=True on the same events/frames -> must NOT hit stale cache!
        rec_missing_end = json.loads(json.dumps(rec_complete))
        rec_missing_end["results"][0].pop("deposits", None)
        for ev in rec_missing_end["results"][0]["events"]:
            ev.pop("pao", None)
        out2 = handlab.enrich(rec_missing_end)
        self.assertIn("deposits", out2["results"][0])
        self.assertIn("pao", out2["results"][0]["events"][0])


class TestReviewEdits(unittest.TestCase):
    def test_validation_sequential_and_concurrent_note_merge(self):
        import review_edits

        self.assertTrue(review_edits.valid({"star:a1b2c3d4e5f6-0": True, "notes:a1b2c3d4e5f6-0": "hello"}))
        self.assertFalse(review_edits.valid({"badkind:a1b2c3d4e5f6-0": True}))
        self.assertFalse(review_edits.valid({"star:nothex-0": True}))
        self.assertFalse(review_edits.valid({"star:a1b2c3d4e5f6-0": "not-bool"}))
        self.assertFalse(review_edits.valid({"notes:a1b2c3d4e5f6-0": True}))
        self.assertFalse(review_edits.valid({"notes:a1b2c3d4e5f6-0": "x" * 160001}))

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            tok1 = "1" * 32
            tok2 = "2" * 32
            tok3 = "3" * 32

            # Invalid token rejected
            with self.assertRaises(ValueError):
                review_edits.commit(folder, {"token": "short", "changes": {}})

            # First note commit
            r1 = review_edits.commit(
                folder,
                {"token": tok1, "changes": {"notes:a1b2c3d4e5f6-0": "First note", "star:a1b2c3d4e5f6-0": True}},
            )
            self.assertEqual(r1["data"]["notes:a1b2c3d4e5f6-0"], "First note")
            self.assertTrue(r1["data"]["star:a1b2c3d4e5f6-0"])
            self.assertEqual(r1["versions"]["notes:a1b2c3d4e5f6-0"], [tok1])

            # Sequential edit with proper parent supersedes cleanly
            r2 = review_edits.commit(
                folder,
                {
                    "token": tok2,
                    "changes": {"notes:a1b2c3d4e5f6-0": "Updated note"},
                    "base": {"notes:a1b2c3d4e5f6-0": [tok1]},
                },
            )
            self.assertEqual(r2["data"]["notes:a1b2c3d4e5f6-0"], "Updated note")
            self.assertEqual(r2["versions"]["notes:a1b2c3d4e5f6-0"], [tok2])

            # Concurrent edit (stale base without tok2) merges BOTH notes without losing either
            r3 = review_edits.commit(
                folder,
                {
                    "token": tok3,
                    "changes": {"notes:a1b2c3d4e5f6-0": "Concurrent note"},
                    "base": {"notes:a1b2c3d4e5f6-0": [tok1]},
                },
            )
            merged = r3["data"]["notes:a1b2c3d4e5f6-0"]
            self.assertIn("Updated note", merged)
            self.assertIn("Concurrent note", merged)
            self.assertIn("另一端的笔记", merged)
            self.assertEqual(set(r3["versions"]["notes:a1b2c3d4e5f6-0"]), {tok2, tok3})

            # Unhashable base entries (nested list / dict) raise ValueError cleanly (never TypeError)
            tok4 = "4" * 32
            for bad_base in (
                {"notes:a1b2c3d4e5f6-0": [["nested"]]},
                {"notes:a1b2c3d4e5f6-0": [{"dict": 1}]},
            ):
                with self.assertRaises(ValueError):
                    review_edits.commit(
                        folder,
                        {"token": tok4, "changes": {"notes:a1b2c3d4e5f6-0": "x"}, "base": bad_base},
                    )

            # Malformed study/*.json files (corrupt JSON, JSON list, missing changes) are skipped cleanly
            study_dir = folder / "study"
            (study_dir / ("a" * 32 + ".json")).write_text("{corrupt", encoding="utf8")
            (study_dir / ("b" * 32 + ".json")).write_text("[1, 2, 3]", encoding="utf8")
            (study_dir / ("c" * 32 + ".json")).write_text('{"parents": {}}', encoding="utf8")
            r_after = review_edits.commit(folder, {"token": "5" * 32, "changes": {}})
            self.assertIn("Updated note", r_after["data"]["notes:a1b2c3d4e5f6-0"])


class TestPxrReview(unittest.TestCase):
    def test_prepare_location_check_and_review_states(self):
        import pxr_review

        rec = make_archived_record(with_riichi_win=True)

        # prepare() masks opponent hands/draws and strips ura_markers
        rows = pxr_review.prepare(rec)
        self.assertEqual(len(rows), len(rec["frames"]))
        seat, lines, opts, drawn = rows[0]
        self.assertEqual(seat, 0)
        start_kyoku = json.loads(lines[1])
        self.assertEqual(start_kyoku["tehais"][1], ["?"] * 13)
        self.assertEqual(len(start_kyoku["tehais"][0]), 13)
        self.assertIsNotNone(drawn)

        # Invalid event index raises ValueError
        bad_rec = json.loads(json.dumps(rec))
        bad_rec["frames"][0]["at"] = 9999
        with self.assertRaises(ValueError):
            pxr_review.prepare(bad_rec)

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            loc1 = pxr_review.location(folder, rec)
            loc2 = pxr_review.location(folder, rec)
            self.assertEqual(loc1, loc2)

            # Build valid scores matching frame options
            valid_scores = []
            for f in rec["frames"]:
                keys = list(f["view"]["options"].keys())
                p = 1.0 / len(keys)
                valid_scores.append({k: p for k in keys})
            self.assertEqual(pxr_review.check(rec, valid_scores), valid_scores)

            # check() rejects bad count, illegal key, out-of-range prob, bad sum
            with self.assertRaises(ValueError):
                pxr_review.check(rec, valid_scores[:-1])
            with self.assertRaises(ValueError):
                pxr_review.check(rec, [{"illegal:key": 1.0}] + valid_scores[1:])
            with self.assertRaises(ValueError):
                k0 = next(iter(rec["frames"][0]["view"]["options"]))
                pxr_review.check(rec, [{k0: 0.5}] + valid_scores[1:])
            with self.assertRaises(ValueError):
                k0 = next(iter(rec["frames"][0]["view"]["options"]))
                pxr_review.check(rec, [{k0: -0.1}] + valid_scores[1:])

            # Patch CONFIG to a non-existent path inside temp dir so we test deterministically
            orig_config = pxr_review.CONFIG
            orig_errors = pxr_review._errors.copy()
            try:
                pxr_review.CONFIG = folder / "no-pxr-config"
                pxr_review._errors.clear()

                # Off state when config absent and no cache
                self.assertEqual(pxr_review.review(folder, rec), {"state": "off"})
                if hasattr(pxr_review, "cached_review"):
                    self.assertEqual(pxr_review.cached_review(folder, rec), {"state": "off"})

                # Ready state when valid cache exists (even with CONFIG off)
                pxr_review.write(loc1, valid_scores)
                res_ready = pxr_review.review(folder, rec)
                self.assertEqual(res_ready["state"], "ready")
                self.assertEqual(len(res_ready["rows"]), len(rec["frames"]))
                if hasattr(pxr_review, "cached_review"):
                    self.assertEqual(pxr_review.cached_review(folder, rec)["state"], "ready")

                # Corrupted cache falls back cleanly to 'off'
                loc1.write_text("{corrupt", encoding="utf8")
                self.assertEqual(pxr_review.review(folder, rec), {"state": "off"})

                # Error state when CONFIG exists and path recorded in _errors
                pxr_review.CONFIG.write_text("native", encoding="utf8")
                if hasattr(pxr_review, "cached_review"):
                    self.assertEqual(pxr_review.cached_review(folder, rec), {"state": "missing"})
                if isinstance(pxr_review._errors, dict):
                    pxr_review._errors[loc1] = (99, float("inf"), "simulated failure")
                else:
                    pxr_review._errors.add(loc1)
                self.assertEqual(pxr_review.review(folder, rec), {"state": "error"})
            finally:
                pxr_review.CONFIG = orig_config
                pxr_review._errors.clear()
                pxr_review._errors.update(orig_errors)

    def test_pxr_shutdown_nonblocking_and_zero_respawn(self):
        """shutdown() must not block on a busy gate and must prevent terminated worker respawn."""
        import threading
        import time
        from unittest.mock import patch
        import pxr_review

        # 1) Hold _gate and verify shutdown() returns immediately without blocking
        pxr_review._gate.acquire("high")
        done = threading.Event()
        try:
            t0 = time.monotonic()
            th = threading.Thread(target=lambda: (pxr_review.shutdown(), done.set()), daemon=True)
            th.start()
            self.assertTrue(done.wait(timeout=1.5), "pxr_review.shutdown() blocked on busy _gate")
            self.assertLess(time.monotonic() - t0, 1.5)
        finally:
            pxr_review._gate.release()

        # 2) If shutdown() fires while native_run waits on _gate, native_run aborts with zero respawn
        spawn_calls = []

        def fake_spawn():
            spawn_calls.append(1)
            raise AssertionError("Should never spawn after shutdown")

        pxr_review._gate.acquire("high")
        exc_box = []

        def run_worker():
            try:
                pxr_review.native_run(b"[]\n", timeout=5, priority="low")
            except Exception as exc:
                exc_box.append(exc)

        with patch.object(pxr_review, "_spawn_native", side_effect=fake_spawn):
            th_run = threading.Thread(target=run_worker, daemon=True)
            th_run.start()
            time.sleep(0.05)  # allow native_run to record my_gen and wait on _gate
            pxr_review.shutdown()  # bumps _shutdown_gen while _gate is held
            pxr_review._gate.release()
            th_run.join(timeout=2.0)

        self.assertEqual(spawn_calls, [], "native_run respawned worker despite shutdown()")
        self.assertEqual(len(exc_box), 1)
        self.assertIsInstance(exc_box[0], RuntimeError)
        self.assertIn("shutdown", str(exc_box[0]).lower())


if __name__ == "__main__":
    unittest.main()

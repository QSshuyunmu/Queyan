"""Live JSON-RPC 2.0 stdio tests against queyan_mcp.py with synthetic temporary records."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
from _fixtures import REPO_ROOT, make_archived_record


class TestQueyanMCPStdio(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.records_dir = Path(cls._tmp.name) / "records"
        cls.records_dir.mkdir()

        # Populate one synthetic archived record + one study note/star entry
        cls.match_id = "a1b2c3d4e5f6"
        cls.rec = make_archived_record(record_id=cls.match_id, with_riichi_win=True, with_models=True)
        (cls.records_dir / f"{cls.match_id}.json").write_text(
            json.dumps(cls.rec, ensure_ascii=False), encoding="utf8"
        )
        study_dir = cls.records_dir / "study"
        study_dir.mkdir()
        (study_dir / ("a" * 32 + ".json")).write_text(
            json.dumps(
                {
                    "changes": {
                        f"star:{cls.match_id}-0": True,
                        f"notes:{cls.match_id}-0": "Check riichi timing",
                    },
                    "parents": {},
                    "clock": 1700000001000000000,
                },
                ensure_ascii=False,
            ),
            encoding="utf8",
        )

        env = os.environ.copy()
        env["OMP_NUM_THREADS"] = "1"
        cls.proc = subprocess.Popen(
            [sys.executable, "-B", str(REPO_ROOT / "queyan_mcp.py"), "--records", str(cls.records_dir)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf8",
            env=env,
            cwd=str(REPO_ROOT),
        )

    @classmethod
    def tearDownClass(cls):
        if cls.proc.poll() is None:
            try:
                cls.proc.stdin.close()
                cls.proc.wait(timeout=5)
            except Exception:
                cls.proc.kill()
                cls.proc.wait(timeout=3)
        for stream in (cls.proc.stdin, cls.proc.stdout, cls.proc.stderr):
            if stream and not stream.closed:
                stream.close()
        cls._tmp.cleanup()

    def _rpc(self, payload):
        line = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        resp_line = self.proc.stdout.readline()
        self.assertTrue(resp_line, f"MCP server closed stdout unexpectedly (rc={self.proc.poll()})")
        return json.loads(resp_line)

    def _call_tool(self, rid, name, arguments):
        resp = self._rpc(
            {
                "jsonrpc": "2.0",
                "id": rid,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        self.assertEqual(resp["id"], rid)
        self.assertIn("result", resp)
        res = resp["result"]
        text = res["content"][0]["text"]
        return res["isError"], text

    def test_01_initialize_ping_and_tools_list(self):
        init = self._rpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "clientInfo": {"name": "test"}},
            }
        )
        self.assertEqual(init["id"], 1)
        self.assertEqual(init["result"]["serverInfo"]["name"], "queyan-mcp")
        self.assertIn("tools", init["result"]["capabilities"])

        # notifications/initialized must produce no response; verify with follow-up ping
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        self.proc.stdin.flush()
        pong = self._rpc({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(pong, {"jsonrpc": "2.0", "id": 2, "result": {}})

        listed = self._rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        tool_names = [t["name"] for t in listed["result"]["tools"]]
        expected_core = {
            "list_records",
            "list_marked_decisions",
            "inspect_decision",
            "mutate_and_eval",
            "create_custom_position",
            "get_career_stats",
            "find_decisions",
            "batch_mutate_and_eval",
            "export_tenhou6",
        }
        self.assertTrue(expected_core.issubset(set(tool_names)), f"Missing tools: {expected_core - set(tool_names)}")

    def test_02_list_records_and_marked_decisions(self):
        is_err, text = self._call_tool(10, "list_records", {"limit": 10})
        self.assertFalse(is_err, text)
        data = json.loads(text)
        self.assertEqual(data["total"], 1)
        item = data["items"][0]
        self.assertEqual(item["id"], self.match_id)
        self.assertEqual(item["hands"], 1)
        self.assertEqual(item["marked"], 1)
        self.assertEqual(item["notes"], 1)

        is_err2, text2 = self._call_tool(11, "list_marked_decisions", {"match_id": self.match_id})
        self.assertFalse(is_err2, text2)
        mdata = json.loads(text2)
        self.assertEqual(mdata["count"], 1)
        m0 = mdata["items"][0]
        self.assertEqual(m0["match_id"], self.match_id)
        self.assertEqual(m0["frame_index"], 0)
        self.assertIn("star", m0["flags"])
        self.assertEqual(m0["note"], "Check riichi timing")

    def test_03_inspect_decision(self):
        is_err, text = self._call_tool(
            20,
            "inspect_decision",
            {"match_id": self.match_id, "frame_index": 0, "tracks": "A", "include_open_hands": True},
        )
        self.assertFalse(is_err, text)
        data = json.loads(text)
        self.assertEqual(data["match_id"], self.match_id)
        self.assertEqual(data["chosen"], self.rec["frames"][0]["chosen"])
        self.assertTrue(data["starred"])
        self.assertEqual(data["note"], "Check riichi timing")
        self.assertIn("Miai A", data["models"])
        self.assertEqual(len(data["open_hands"]), 4)

    def test_04_mutate_and_eval(self):
        is_err, text = self._call_tool(
            30,
            "mutate_and_eval",
            {
                "match_id": self.match_id,
                "frame_index": 0,
                "score_overrides": [18000, 32000, 25000, 25000],
                "replace_draw": "9s",
                "tracks": "A",
            },
        )
        self.assertFalse(is_err, text)
        data = json.loads(text)
        self.assertEqual(data["drawn"], "9s")
        self.assertIn("dahai:9s:1", data["options"])
        self.assertIn("Miai A", data["models"])
        self.assertIsInstance(data["models"]["Miai A"], list)
        self.assertGreater(len(data["models"]["Miai A"]), 0)

    def test_05_create_custom_position_discard_and_incoming(self):
        # 1) Discard decision with 0m (red 5m) and 1z (E) shorthand
        is_err, text = self._call_tool(
            40,
            "create_custom_position",
            {
                "hand": ["1m", "2m", "3m", "4m", "0m", "6m", "2p", "3p", "4p", "6s", "7s", "8s", "1z"],
                "drawn": "9p",
                "round_wind": "E",
                "kyoku": 1,
                "scores": [25000, 25000, 25000, 25000],
                "dora_markers": ["1m"],
                "tracks": "A",
            },
        )
        self.assertFalse(is_err, text)
        data = json.loads(text)
        self.assertEqual(data["drawn"], "9p")
        self.assertIn("5mr", data["hand"])
        self.assertIn("E", data["hand"])
        self.assertIn("9p", data["waits"])
        self.assertIn("Miai A", data["models"])
        self.assertGreater(len(data["models"]["Miai A"]), 0)

        # 2) Incoming call response decision (pon + chi options)
        is_err2, text2 = self._call_tool(
            41,
            "create_custom_position",
            {
                "hand": ["4m", "5m", "5mr", "6m", "2p", "3p", "4p", "7p", "8p", "9p", "2s", "3s", "E"],
                "incoming": {"from": 3, "pai": "5m"},
                "tracks": "A",
            },
        )
        self.assertFalse(is_err2, text2)
        data2 = json.loads(text2)
        self.assertIn("none", data2["options"])
        self.assertTrue(any(k.startswith("pon:") for k in data2["options"]))
        self.assertTrue(any(k.startswith("chi:") for k in data2["options"]))
        self.assertGreater(len(data2["models"]["Miai A"]), 0)

    def test_06_error_handling_and_security(self):
        # Invalid JSON -> -32700
        err_parse = self._rpc("{not valid json")
        self.assertEqual(err_parse["error"]["code"], -32700)

        # Unknown method -> -32601
        err_meth = self._rpc({"jsonrpc": "2.0", "id": 50, "method": "no/such/method"})
        self.assertEqual(err_meth["error"]["code"], -32601)

        # Unknown tool -> -32602 (MCP invalid params) or -32601
        err_tool = self._rpc(
            {"jsonrpc": "2.0", "id": 51, "method": "tools/call", "params": {"name": "drop_table", "arguments": {}}}
        )
        self.assertIn(err_tool["error"]["code"], (-32601, -32602))

        # Path traversal match_id -> tool error
        is_err, text = self._call_tool(52, "inspect_decision", {"match_id": "../secret", "frame_index": 0})
        self.assertTrue(is_err)
        self.assertTrue("Error:" in text or "error" in json.loads(text))

        # >4 copies of same tile -> tool error
        is_err2, text2 = self._call_tool(
            53,
            "create_custom_position",
            {
                "hand": ["1m", "1m", "1m", "1m", "1m", "2m", "3m", "4m", "5m", "6m", "7m", "8m", "9m", "E"],
                "tracks": "A",
            },
        )
        self.assertTrue(is_err2)
        self.assertIn("exceeds 4", text2)

    def test_07_career_find_batch_and_export_tools(self):
        # get_career_stats
        is_err, text = self._call_tool(60, "get_career_stats", {"model": "A"})
        self.assertFalse(is_err, text)
        stats = json.loads(text)
        self.assertEqual(stats["games_analyzed"], 1)
        self.assertIn("Miai A", stats["models"])
        self.assertGreater(stats["models"]["Miai A"]["decisions"], 0)

        # find_decisions
        is_err2, text2 = self._call_tool(61, "find_decisions", {"match_id": self.match_id, "limit": 10})
        self.assertFalse(is_err2, text2)
        found = json.loads(text2)
        self.assertIn("items", found)

        # batch_mutate_and_eval
        is_err3, text3 = self._call_tool(
            62,
            "batch_mutate_and_eval",
            {
                "match_id": self.match_id,
                "frame_index": 0,
                "scenarios": [
                    {"label": "even", "score_overrides": [25000, 25000, 25000, 25000]},
                    {"label": "behind", "score_overrides": [12000, 38000, 25000, 25000]},
                ],
                "tracks": "A",
                "include_baseline": False,
            },
        )
        self.assertFalse(is_err3, text3)
        batch = json.loads(text3)
        self.assertEqual(batch["scenario_count"], 2)
        self.assertEqual(len(batch["scenarios"]), 2)

        # export_tenhou6
        is_err4, text4 = self._call_tool(
            63, "export_tenhou6", {"match_id": self.match_id, "include_url": True}
        )
        self.assertFalse(is_err4, text4)
        exp = json.loads(text4)
        self.assertIn("tenhou6", exp)
        self.assertEqual(len(exp["tenhou6"]["log"]), 1)
        self.assertIn("tenhou.net/6/#json=", exp.get("tenhou_url", ""))

    def test_08_custom_position_ron_furiten_kakan_and_inspect_live_eval(self):
        # 1) Incoming Ron (tenpai with yakuhai P triplet, incoming 9s completes 7s-8s-9s)
        is_err, text = self._call_tool(
            70,
            "create_custom_position",
            {
                "hand": ["1m", "2m", "3m", "4p", "5p", "6p", "7s", "8s", "P", "P", "P", "E", "E"],
                "incoming": {"from": 2, "pai": "9s"},
                "tracks": "A",
            },
        )
        self.assertFalse(is_err, text)
        ron_data = json.loads(text)
        self.assertIn("hora", ron_data["options"])

        # 2) Own-river furiten suppresses Ron option when winning tile (9s) is in viewer's discards
        is_err_f, text_f = self._call_tool(
            71,
            "create_custom_position",
            {
                "hand": ["1m", "2m", "3m", "4p", "5p", "6p", "7s", "8s", "P", "P", "P", "E", "E"],
                "discards": [["9s"], ["1p"], ["1s"], ["2p"]],
                "incoming": {"from": 2, "pai": "9s"},
                "tracks": "A",
            },
        )
        self.assertFalse(is_err_f, text_f)
        furiten_data = json.loads(text_f)
        self.assertNotIn("hora", furiten_data["options"])

        # 3) 2-tile and 3-tile kakan meld formats in create_custom_position
        for cons in (["5p", "5p"], ["5p", "5p", "5pr"]):
            is_err_k, text_k = self._call_tool(
                72 if len(cons) == 2 else 73,
                "create_custom_position",
                {
                    "hand": ["1m", "2m", "3m", "4m", "5m", "6m", "7s", "8s", "9s", "E"],
                    "drawn": "S",
                    "melds": [[{"type": "kakan", "pai": "5p", "consumed": cons, "from": 3}], [], [], []],
                    "tracks": "A",
                },
            )
            self.assertFalse(is_err_k, text_k)
            kdata = json.loads(text_k)
            self.assertIn("Miai A", kdata["models"])

        # 4) inspect_decision with live_eval=True on a record missing precomputed models + missing track 'P'
        mid_nomodel = "c0ffee123456"
        rec_nm = make_archived_record(record_id=mid_nomodel, with_riichi_win=True, with_models=False)
        (self.records_dir / f"{mid_nomodel}.json").write_text(
            json.dumps(rec_nm, ensure_ascii=False), encoding="utf8"
        )
        is_err_le, text_le = self._call_tool(
            74,
            "inspect_decision",
            {"match_id": mid_nomodel, "frame_index": 0, "tracks": "AP", "live_eval": True},
        )
        self.assertFalse(is_err_le, text_le)
        le_data = json.loads(text_le)
        self.assertIn("Miai A", le_data["models"])
        self.assertIsInstance(le_data["models"]["Miai A"], list)
        self.assertGreater(len(le_data["models"]["Miai A"]), 0)
        self.assertIn("PxR", le_data["models"])


class TestMCPUnitHelpersAndFraming(unittest.TestCase):
    def test_read_study_malformed_json_array_resilience(self):
        import queyan_mcp

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            study = folder / "study"
            study.mkdir()
            (study / ("1" * 32 + ".json")).write_text("[1, 2, 3]", encoding="utf8")
            (study / ("2" * 32 + ".json")).write_text("{broken", encoding="utf8")
            (study / ("3" * 32 + ".json")).write_text(
                json.dumps({"changes": {"star:a1b2c3d4e5f6-0": True}, "parents": {}, "clock": 100}),
                encoding="utf8",
            )
            data = queyan_mcp._read_study(folder)
            self.assertTrue(data.get("star:a1b2c3d4e5f6-0"))

    def test_adjust_history_turn_seat_not_oya_strict_mod4_order(self):
        import queyan_mcp

        # seat=2, oya=0: after seat 0/1 discard and seat 2 draws (turn=1), advance to turn=3
        rec = make_archived_record(record_id="d00d12345678", seat=2, with_riichi_win=True)
        f = rec["frames"][0]
        v = f["view"]
        from handlab import sections

        h = sections(rec["events"])[v["handNo"]]
        history = [{"type": "start_game", "names": rec["events"][0]["names"]}] + json.loads(
            json.dumps(h[: f["at"] - 1])
        )
        new_hist, new_left = queyan_mcp._adjust_history_turn(history, 2, v, v["turn"] + 2)
        self.assertEqual(new_left, v["left"] - 8)
        # Verify strict mod-4 actor sequence across all consecutive tsumo->dahai pairs
        tsumos = [ev["actor"] for ev in new_hist if ev["type"] == "tsumo"]
        self.assertGreaterEqual(len(tsumos), 9)
        for prev_a, next_a in zip(tsumos, tsumos[1:]):
            self.assertEqual(next_a, (prev_a + 1) % 4, f"Broken mod-4 turn order in {tsumos}")

    def test_content_type_first_content_length_stdio_framing(self):
        """MCP stdio server accepts Content-Type before Content-Length and replies with Content-Length framing."""
        with tempfile.TemporaryDirectory() as tmp:
            records_dir = Path(tmp) / "records"
            records_dir.mkdir()
            env = os.environ.copy()
            env["OMP_NUM_THREADS"] = "1"
            proc = subprocess.Popen(
                [sys.executable, "-B", str(REPO_ROOT / "queyan_mcp.py"), "--records", str(records_dir)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                cwd=str(REPO_ROOT),
            )
            try:
                body = json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping"}).encode("utf-8")
                framed_req = (
                    b"Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n"
                    + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
                    + body
                )
                proc.stdin.write(framed_req)
                proc.stdin.flush()

                # Read response headers
                headers = {}
                while True:
                    hline = proc.stdout.readline()
                    self.assertTrue(hline, "MCP server closed stdout without framed reply")
                    if hline in (b"\r\n", b"\n"):
                        break
                    k, _, v = hline.decode("ascii").partition(":")
                    headers[k.strip().lower()] = v.strip()
                self.assertIn("content-length", headers)
                resp_body = proc.stdout.read(int(headers["content-length"]))
                resp = json.loads(resp_body.decode("utf-8"))
                self.assertEqual(resp, {"jsonrpc": "2.0", "id": 99, "result": {}})
                proc.stdin.close()
                proc.wait(timeout=5)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=3)
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream and not stream.closed:
                        stream.close()

    def test_inspect_decision_skip_and_readonly_no_sidecar(self):
        """inspect_decision(skip=True, live_eval=False) skips live eval; MCP RecordIndex(persist=False) writes 0 sidecars."""
        from unittest.mock import patch
        import queyan_mcp
        import vault

        with tempfile.TemporaryDirectory() as tmp:
            records_dir = Path(tmp) / "records"
            records_dir.mkdir()
            mid = "deadbeef1234"
            rec = make_archived_record(record_id=mid, with_riichi_win=True, with_models=False)
            rec["frames"][0]["skip"] = True
            rec["frames"][0]["models"] = {}
            (records_dir / f"{mid}.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf8")

            orig_dir = queyan_mcp._RECORDS_DIR
            queyan_mcp._RECORDS_DIR = records_dir
            try:
                # 1) skip=True + live_eval=False must NOT invoke _eval_tracks and reports model_sources='skipped'
                with patch.object(queyan_mcp, "_eval_tracks", side_effect=AssertionError("Should not run live eval")):
                    res = queyan_mcp.tool_inspect_decision(
                        {"match_id": mid, "frame_index": 0, "tracks": "ABC", "live_eval": False}
                    )
                self.assertTrue(res["skip"])
                for b in "ABC":
                    self.assertEqual(res["model_sources"][f"Miai {b}"], "skipped")

                # 2) list_records & get_career_stats must write ZERO sidecar files to records/
                listed = queyan_mcp.tool_list_records({"limit": 10})
                self.assertEqual(listed["total"], 1)
                queyan_mcp.tool_get_career_stats({"model": "A"})
                self.assertFalse((records_dir / vault.INDEX_SIDECAR_NAME).exists())
            finally:
                queyan_mcp._RECORDS_DIR = orig_dir


if __name__ == "__main__":
    unittest.main()

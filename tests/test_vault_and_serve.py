"""Vault integrity, atomic persistence, corrupted JSON resilience, path traversal & HTTP server tests."""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import HTTPServer
from pathlib import Path

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
from _fixtures import make_archived_record


class TestVault(unittest.TestCase):
    def test_atomic_write_replaces_cleanly_and_rejects_nan(self):
        import serve

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "record.json"
            serve.atomic(dest, {"ok": True, "n": 42})
            self.assertEqual(json.loads(dest.read_text("utf8")), {"ok": True, "n": 42})
            self.assertFalse(dest.with_suffix(".tmp").exists())

            serve.atomic(dest, {"ok": True, "n": 99})
            self.assertEqual(json.loads(dest.read_text("utf8"))["n"], 99)

            with self.assertRaises(ValueError):
                serve.atomic(dest, {"bad": float("nan")})

    def test_pack_unpack_checksum_and_sanitization(self):
        import vault

        rec = make_archived_record(record_id="a1b2c3d4e5f6", origin="mjsoul", rule="mjsoul", title="Test Match")
        rec["frames"][0]["peek"] = {"secret": True}
        rec["frames"][0]["line"] = "debug"

        packed = vault.pack(rec)
        unpacked = vault.unpack(packed)
        self.assertEqual(unpacked["id"], "a1b2c3d4e5f6")
        self.assertEqual(unpacked["origin"], "mjsoul")
        self.assertEqual(unpacked["rule"], "mjsoul")
        self.assertNotIn("peek", unpacked["frames"][0])
        self.assertNotIn("line", unpacked["frames"][0])

        # Tampered checksum rejected
        bad_pack = dict(packed, sha256="0" * 64)
        with self.assertRaisesRegex(ValueError, "牌谱校验失败"):
            vault.unpack(bad_pack)

        # Prototype pollution & HTML/XSS payloads rejected
        for bad_obj in (
            {"__proto__": {"polluted": True}},
            {"constructor": "evil"},
            {"title": "<script>alert(1)</script>"},
            {"title": "a\x00b"},
            {"num": float("inf")},
        ):
            with self.assertRaises(ValueError):
                vault.checked(bad_obj)

    def test_vault_restore_added_duplicate_conflict_and_live_guard(self):
        import serve
        import vault

        rec = make_archived_record(record_id="001122334455", origin="queyan")
        packed = vault.pack(rec)

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)

            def archived_fn(mid):
                p = folder / f"{mid}.json"
                if p.is_file():
                    return p
                raise ValueError("not found")

            # Live match guard rejects restore
            with self.assertRaisesRegex(ValueError, "仍在对局或分析中"):
                vault.restore(packed, folder, archived_fn, {"001122334455"}, serve.atomic)

            # Clean restore adds file
            res = vault.restore(packed, folder, archived_fn, set(), serve.atomic)
            self.assertEqual(res, {"id": "001122334455", "status": "added"})
            self.assertTrue((folder / "001122334455.json").is_file())

            # Identical restore is idempotent duplicate
            dup = vault.restore(packed, folder, archived_fn, set(), serve.atomic)
            self.assertEqual(dup, {"id": "001122334455", "status": "duplicate"})

            # Same ID with altered events is rejected and preserves original file
            tampered = json.loads(json.dumps(rec))
            tampered["events"][0]["names"] = ["Other", "X", "Y", "Z"]
            with self.assertRaisesRegex(ValueError, "同编号但内容不同"):
                vault.restore(vault.pack(tampered), folder, archived_fn, set(), serve.atomic)
            stored = json.loads((folder / "001122334455.json").read_text("utf8"))
            self.assertEqual(stored["events"][0]["names"], rec["events"][0]["names"])


class TestServeHTTPAndResilience(unittest.TestCase):
    def setUp(self):
        import pxr_review
        import serve
        from core import Match

        self.serve = serve
        self.pxr_review = pxr_review
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name) / "records"
        self.folder.mkdir()
        self._orig_pxr_config = pxr_review.CONFIG
        pxr_review.CONFIG = Path(self._tmp.name) / "no-pxr-config"

        # Save original module globals
        self._saved = {
            "folder": serve.folder,
            "savepath": serve.savepath,
            "pending_dir": serve.pending_dir,
            "pending": serve.pending,
            "catalog_cache": serve.catalog_cache,
            "sparring": serve.sparring,
            "continuations": serve.continuations,
            "coach_pxr_jobs": serve.coach_pxr_jobs,
            "m": getattr(serve, "m", None),
            "coach": serve.coach,
            "Match": getattr(serve, "Match", None),
            "port": serve.port,
            "addr": serve.addr,
            "url": serve.url,
        }

        serve.folder = self.folder
        serve.savepath = self.folder / "active.json"
        serve.pending_dir = self.folder / "pending"
        serve.pending = {}
        serve.catalog_cache = {}
        serve.sparring = {}
        serve.continuations = {}
        serve.coach_pxr_jobs = {}
        serve.m = None
        serve.coach = None
        serve.Match = Match

        self.server = HTTPServer(("127.0.0.1", 0), serve.Handler)
        self.port = self.server.server_address[1]
        serve.port = self.port
        serve.addr = f"127.0.0.1:{self.port}"
        serve.url = f"http://{serve.addr}"
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    def tearDown(self):
        serve = self.serve
        if serve.coach is not None:
            serve.coach.abandon()
            serve.coach = None
        if getattr(serve, "m", None) is not None:
            serve.m.abandon()
            serve.m = None
        for g in list(serve.sparring.values()):
            g.close()
        serve.sparring.clear()

        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=3)

        for k, v in self._saved.items():
            setattr(serve, k, v)
        self.pxr_review.CONFIG = self._orig_pxr_config
        self._tmp.cleanup()

    def _req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            hdrs = {}
            if headers is None:
                if method == "POST":
                    hdrs = {
                        "Host": self.serve.addr,
                        "Origin": self.serve.url,
                        "X-Dojo": "1",
                        "Content-Type": "application/json",
                    }
                else:
                    hdrs = {"Host": self.serve.addr}
            else:
                hdrs = headers
            payload = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode("utf8")
            conn.request(method, path, body=payload, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, dict(resp.getheaders()), raw
        finally:
            conn.close()

    def test_http_cache_control_and_security_headers(self):
        status, hdrs, raw = self._req("GET", "/ping")
        self.assertEqual(status, 200)
        self.assertIn("no-store", hdrs.get("Cache-Control", ""))
        self.assertEqual(hdrs.get("X-Frame-Options"), "DENY")
        self.assertEqual(json.loads(raw), {"app": "queyan-public-1"})

        status_root, hdrs_root, raw_root = self._req("GET", "/")
        self.assertEqual(status_root, 200)
        self.assertIn("no-store", hdrs_root.get("Cache-Control", ""))
        self.assertIn(b"<!doctype html>", raw_root[:64].lower())

        # 404 on unknown GET path
        status_404, _, _ = self._req("GET", "/no-such-page")
        self.assertEqual(status_404, 404)

        # Host / Origin / X-Dojo CSRF protection -> 403
        st_bad_host, _, _ = self._req("GET", "/ping", headers={"Host": "evil.example"})
        self.assertEqual(st_bad_host, 403)
        st_no_header, _, _ = self._req(
            "POST",
            "/state",
            body={},
            headers={"Host": self.serve.addr, "Origin": self.serve.url},
        )
        self.assertEqual(st_no_header, 403)
        st_bad_origin, _, _ = self._req(
            "POST",
            "/state",
            body={},
            headers={"Host": self.serve.addr, "Origin": "http://evil.example", "X-Dojo": "1"},
        )
        self.assertEqual(st_bad_origin, 403)

    def test_path_traversal_rejection_on_record_ids(self):
        # Put a real file outside records/ to ensure traversal cannot read it
        outside = self.folder.parent / "secret.json"
        outside.write_text('{"secret":1}', encoding="utf8")

        bad_ids = [
            "../secret",
            "..\\secret",
            "0123456789ab/../secret",
            "0123456789AB",  # uppercase rejected
            "short",
            "0123456789abcdef",  # too long
            "0123456789a!",
            "active",
        ]
        for bad in bad_ids:
            with self.assertRaises(ValueError):
                self.serve.archived(bad)
            status, _, raw = self._req("POST", "/report", body={"id": bad})
            self.assertIn(status, (400, 404, 409))
            self.assertIn("error", json.loads(raw))

    def test_corrupted_json_resilience_in_catalog_and_history(self):
        # Write 1 valid record, 1 corrupted 12-hex record, and 1 corrupted active.json
        good = make_archived_record(record_id="abcdef123456", origin="queyan")
        self.serve.atomic(self.folder / "abcdef123456.json", good)
        (self.folder / "deadbeef0000.json").write_text("{truncated json", encoding="utf8")
        (self.folder / "active.json").write_text("not-json-at-all", encoding="utf8")

        st_cat, _, raw_cat = self._req("POST", "/catalog", body={})
        self.assertEqual(st_cat, 200)
        cat = json.loads(raw_cat)
        self.assertIn("abcdef123456", cat["past"])
        self.assertIsNotNone(cat["details"]["abcdef123456"])
        # Corrupted record is either excluded cleanly or mapped to None
        self.assertIsNone(cat["details"].get("deadbeef0000"))

        st_hist, _, raw_hist = self._req("POST", "/history", body={})
        self.assertEqual(st_hist, 200)
        hist = json.loads(raw_hist)
        ids = [item["id"] for item in hist["items"]]
        self.assertIn("abcdef123456", ids)
        self.assertNotIn("deadbeef0000", ids)
        self.assertEqual(hist["unfinished"], [])

    def test_origin_preserved_and_error_codes(self):
        q_rec = make_archived_record(record_id="111122223333", origin="queyan")
        ext_rec = make_archived_record(record_id="444455556666", origin="tenhou", title="External Tenhou")
        self.serve.atomic(self.folder / "111122223333.json", q_rec)
        self.serve.atomic(self.folder / "444455556666.json", ext_rec)

        st1, _, raw1 = self._req("POST", "/report", body={"id": "111122223333"})
        st2, _, raw2 = self._req("POST", "/report", body={"id": "444455556666"})
        self.assertEqual(st1, 200)
        self.assertEqual(st2, 200)
        self.assertEqual(json.loads(raw1)["origin"], "queyan")
        self.assertEqual(json.loads(raw2)["origin"], "tenhou")

        # Origin filtering on /history (queyan vs external)
        st_hq, _, raw_hq = self._req("POST", "/history", body={"origin": "queyan"})
        st_he, _, raw_he = self._req("POST", "/history", body={"origin": "external"})
        self.assertEqual(st_hq, 200)
        self.assertEqual(st_he, 200)
        self.assertEqual([x["id"] for x in json.loads(raw_hq)["items"]], ["111122223333"])
        self.assertEqual([x["id"] for x in json.loads(raw_he)["items"]], ["444455556666"])

        # Missing valid-hex record returns 409/404 error JSON
        st_missing, _, raw_missing = self._req("POST", "/report", body={"id": "999999999999"})
        self.assertIn(st_missing, (404, 409))
        self.assertIn("error", json.loads(raw_missing))

        # Unsupported API route returns 409/404 error JSON
        st_unk, _, raw_unk = self._req("POST", "/not_an_endpoint", body={})
        self.assertIn(st_unk, (400, 404, 409))
        self.assertIn("error", json.loads(raw_unk))

        # Oversized body (> 4096 for normal route) returns error
        st_big, _, raw_big = self._req("POST", "/state", body={"pad": "x" * 5000})
        self.assertIn(st_big, (400, 409, 413))
        self.assertIn("error", json.loads(raw_big))

        # Malformed JSON body does not crash server and returns clean JSON error
        st_badjson, _, _ = self._req("POST", "/state", body=b"{bad")
        self.assertIn(st_badjson, (400, 409, 500))
        # Server still healthy immediately after
        st_ping, _, _ = self._req("GET", "/ping")
        self.assertEqual(st_ping, 200)

    def test_content_length_hardening_and_windows_413_clean_close(self):
        """5000-digit / non-ASCII Content-Length -> 413/400; repeated oversized POSTs close cleanly without WinError 10053."""
        import socket

        def _raw_post(cl_header, body=b""):
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
                req = (
                    f"POST /state HTTP/1.1\r\n"
                    f"Host: {self.serve.addr}\r\n"
                    f"Origin: {self.serve.url}\r\n"
                    f"X-Dojo: 1\r\n"
                    f"Content-Length: {cl_header}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("utf-8") + body
                sock.sendall(req)
                chunks = []
                while True:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    chunks.append(chunk)
                return b"".join(chunks).decode("utf-8", errors="replace")

        # 5000-digit Content-Length must NOT hang or raise ValueError(int max str digits) -> 413
        resp_huge = _raw_post("9" * 5000)
        self.assertTrue(
            resp_huge.startswith("HTTP/1.0 413") or resp_huge.startswith("HTTP/1.1 413"),
            f"Expected 413 for 5000-digit Content-Length, got: {resp_huge[:120]}",
        )

        # Non-ASCII digits (e.g. fullwidth '１０') or alpha -> 400
        for bad_cl in ("\uff11\uff10", "abc", "-5"):
            resp_bad = _raw_post(bad_cl)
            self.assertTrue(
                resp_bad.startswith("HTTP/1.0 400") or resp_bad.startswith("HTTP/1.1 400"),
                f"Expected 400 for Content-Length={bad_cl!r}, got: {resp_bad[:120]}",
            )

        # Repeated oversized POSTs over loopback must return clean 413 JSON without ConnectionAbortedError
        for _ in range(3):
            st_big, _, raw_big = self._req("POST", "/state", body={"pad": "x" * 5000})
            self.assertEqual(st_big, 413)
            self.assertIn("error", json.loads(raw_big))

    def test_ext_import_cancel_and_export_tenhou6_url_cap(self):
        """POST /ext_import_cancel handles missing/valid jobs; /export_tenhou6 emits url <= 64 KiB only."""
        from unittest.mock import patch

        # Missing or empty job -> 400
        st_empty, _, raw_empty = self._req("POST", "/ext_import_cancel", body={})
        self.assertEqual(st_empty, 400)
        self.assertIn("error", json.loads(raw_empty))

        # Valid job ID -> 200 cancelled
        st_ok, _, raw_ok = self._req("POST", "/ext_import_cancel", body={"job": "nonexistentjob123"})
        self.assertEqual(st_ok, 200)
        self.assertEqual(json.loads(raw_ok)["state"], "cancelled")

        # export_tenhou6 normal match includes url <= 65536
        rec = make_archived_record(record_id="777788889999", origin="queyan")
        self.serve.atomic(self.folder / "777788889999.json", rec)
        st_exp, _, raw_exp = self._req("POST", "/export_tenhou6", body={"id": "777788889999"})
        self.assertEqual(st_exp, 200)
        exp_data = json.loads(raw_exp)
        self.assertIn("url", exp_data)
        self.assertTrue(exp_data["url"].startswith("https://tenhou.net/6/#json="))
        self.assertLessEqual(len(exp_data["url"]), 65536)

        # When viewer URL exceeds 64 KiB cap, url field is omitted cleanly
        huge_url = "https://tenhou.net/6/#json=" + ("a" * 70000)
        with patch("tenhou6.export_tenhou6_url", return_value=huge_url):
            st_cap, _, raw_cap = self._req("POST", "/export_tenhou6", body={"id": "777788889999"})
            self.assertEqual(st_cap, 200)
            cap_data = json.loads(raw_cap)
            self.assertIn("data", cap_data)
            self.assertNotIn("url", cap_data)

    def test_record_index_sidecar_persistence_invalidation_and_invisibility(self):
        """RecordIndex writes .record_index.json, hits cache across fresh instances, invalidates on edit, and stays invisible."""
        import time
        import vault

        rec = make_archived_record(record_id="555566667777", origin="queyan")
        rec_path = self.folder / "555566667777.json"
        self.serve.atomic(rec_path, rec)

        idx1 = vault.RecordIndex(persist=True)
        items1, bad1 = idx1.scan([("Queyan", self.folder)])
        self.assertEqual([x["id"] for x in items1], ["555566667777"])
        self.assertEqual(bad1, [])
        sidecar = self.folder / vault.INDEX_SIDECAR_NAME
        self.assertTrue(sidecar.is_file())

        # Second fresh RecordIndex loads cold from sidecar with cache hit
        idx2 = vault.RecordIndex(persist=True)
        items2, _ = idx2.scan([("Queyan", self.folder)])
        self.assertEqual(len(items2), 1)
        self.assertGreaterEqual(idx2.hits, 1)
        self.assertEqual(idx2.misses, 0)

        # Modify record (change origin & size/mtime) -> invalidates sidecar entry
        rec2 = json.loads(json.dumps(rec))
        rec2["origin"] = "tenhou"
        rec2["title"] = "Updated Title For Invalidation"
        time.sleep(0.02)
        self.serve.atomic(rec_path, rec2)
        items3, _ = idx2.scan([("Queyan", self.folder)])
        self.assertEqual(items3[0]["origin"], "tenhou")
        self.assertGreaterEqual(idx2.misses, 1)

        # Sidecar is completely invisible to /history and /catalog
        st_h, _, raw_h = self._req("POST", "/history", body={})
        st_c, _, raw_c = self._req("POST", "/catalog", body={})
        self.assertEqual(st_h, 200)
        self.assertEqual(st_c, 200)
        self.assertEqual([x["id"] for x in json.loads(raw_h)["items"]], ["555566667777"])
        self.assertEqual(json.loads(raw_c)["past"], ["555566667777"])

    def test_static_asset_gzip_etag_304_and_no_store(self):
        """Static GET / serves gzip + ETag + Cache-Control: no-store and returns 304 on matching If-None-Match."""
        import gzip

        st, hdrs, raw = self._req(
            "GET",
            "/",
            headers={"Host": self.serve.addr, "Accept-Encoding": "gzip"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("Content-Encoding"), "gzip")
        self.assertIn("no-store", hdrs.get("Cache-Control", ""))
        etag = hdrs.get("ETag")
        self.assertTrue(etag, "Expected ETag header on static asset")
        body = gzip.decompress(raw)
        self.assertIn(b"<!doctype html>", body[:64].lower())

        st304, hdrs304, raw304 = self._req(
            "GET",
            "/",
            headers={"Host": self.serve.addr, "Accept-Encoding": "gzip", "If-None-Match": etag},
        )
        self.assertEqual(st304, 304)
        self.assertEqual(raw304, b"")
        self.assertIn("no-store", hdrs304.get("Cache-Control", ""))


class TestMobileHelpers(unittest.TestCase):
    def test_is_virtual_adapter(self):
        import mobile

        for virt in ("VMnet8", "vboxnet0", "DockerNAT", "docker0", "vEthernet (WSL)"):
            self.assertTrue(
                mobile.is_virtual_adapter(virt),
                f"Expected virtual adapter True for {virt!r}",
            )
        for phys in ("WLAN", "Ethernet"):
            self.assertFalse(
                mobile.is_virtual_adapter(phys),
                f"Expected virtual adapter False for {phys!r}",
            )


if __name__ == "__main__":
    unittest.main()

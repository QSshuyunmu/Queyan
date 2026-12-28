"""Desktop worker IPC status propagation, RotatingLogWriter, and build_desktop preflight tests."""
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
from _fixtures import REPO_ROOT


class TestDesktopWorkerAndBuild(unittest.TestCase):
    def test_rotating_log_writer_enforces_size_and_backup_cap(self):
        import desktop_worker

        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "desktop.log"
            writer = desktop_worker.RotatingLogWriter(log_path, max_bytes=200, backups=2)
            try:
                for i in range(40):
                    writer.write(f"line-{i:03d}-" + ("x" * 30) + "\n")
                writer.flush()
            finally:
                writer.close()

            self.assertTrue(log_path.is_file())
            self.assertLessEqual(log_path.stat().st_size, 250)
            self.assertTrue(log_path.with_name("desktop.log.1").is_file())
            self.assertTrue(log_path.with_name("desktop.log.2").is_file())
            self.assertFalse(log_path.with_name("desktop.log.3").exists())

    def test_desktop_worker_ipc_status_codes_and_clean_exit(self):
        """Live desktop_worker.py IPC propagates 200/400/404/409 and exits rc=0 on stdin EOF."""
        with tempfile.TemporaryDirectory() as tmp:
            records_dir = Path(tmp) / "records"
            records_dir.mkdir()
            env = os.environ.copy()
            env["DOJO_SAVE"] = str(records_dir)
            env["OMP_NUM_THREADS"] = "1"
            env["LOCALAPPDATA"] = str(Path(tmp) / "localapp")

            proc = subprocess.Popen(
                [sys.executable, "-B", "-u", str(REPO_ROOT / "desktop_worker.py")],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(REPO_ROOT),
                env=env,
            )
            try:
                requests = [
                    ["t1", "state", {}],
                    ["t2", "report", {"id": "../evil"}],
                    ["t3", "report", {"id": "0123456789ab"}],
                    ["t4", "step", {"id": "0123456789ab", "seq": 999, "key": None}],
                ]
                statuses = {}
                for req in requests:
                    proc.stdin.write((json.dumps(req) + "\n").encode("utf-8"))
                    proc.stdin.flush()
                    line = proc.stdout.readline()
                    self.assertTrue(line, f"Worker closed stdout early on {req[0]}")
                    ticket, status, body = json.loads(line.decode("utf-8"))
                    self.assertEqual(ticket, req[0])
                    self.assertIsInstance(body, dict)
                    statuses[ticket] = status

                self.assertEqual(statuses, {"t1": 200, "t2": 400, "t3": 404, "t4": 409})
                proc.stdin.close()
                rc = proc.wait(timeout=10)
                self.assertEqual(rc, 0, f"desktop_worker exited with {rc}")
                self.assertEqual(proc.stderr.read(), b"")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=3)
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream and not stream.closed:
                        stream.close()

    def test_build_desktop_preflight_only_passes(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(REPO_ROOT / "build_desktop.py"), "--preflight-only"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"build_desktop.py --preflight-only failed:\nstdout={proc.stdout}\nstderr={proc.stderr}",
        )


if __name__ == "__main__":
    unittest.main()

"""Repository hygiene, privacy, JS syntax, QL i18n, and API route parity tests."""
import json
import re
import subprocess
import tempfile
import unittest
import sys
from html.parser import HTMLParser
from pathlib import Path

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
from _fixtures import REPO_ROOT, find_node

# Encoded forbidden tokens so this test file itself never contains literal private strings.
FORBIDDEN_TOKENS = [
    bytes.fromhex("3233363130").decode("ascii"),
    bytes.fromhex("4d696169446f6a6f").decode("ascii"),
    bytes.fromhex("52687974686d").decode("ascii"),
    bytes.fromhex("61746f7a756b65").decode("ascii"),
]

TEXT_SUFFIXES = {
    ".py",
    ".js",
    ".html",
    ".md",
    ".cmd",
    ".cs",
    ".txt",
    ".json",
    ".svg",
    ".yml",
    ".yaml",
}


class _InlineScriptExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self._in_inline = False
        self._buf = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "script":
            attr_map = dict(attrs)
            if "src" not in attr_map:
                self._in_inline = True
                self._buf = []

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self._in_inline:
            self.scripts.append("".join(self._buf))
            self._in_inline = False
            self._buf = []

    def handle_data(self, data):
        if self._in_inline:
            self._buf.append(data)


class TestPrivacyAndRepo(unittest.TestCase):
    def test_no_personal_strings_in_repo(self):
        """Public repo must contain zero personal paths or private workspace identifiers."""
        hits = []
        for path in sorted(REPO_ROOT.rglob("*")):
            if not path.is_file():
                continue
            rel_parts = path.relative_to(REPO_ROOT).parts
            if any(p in (".git", "__pycache__", ".pytest_cache") for p in rel_parts):
                continue
            if path.name == "three.min.js" or path.suffix.lower() not in TEXT_SUFFIXES:
                continue
            text = path.read_text("utf8", errors="ignore")
            lower = text.lower()
            rel_str = path.relative_to(REPO_ROOT).as_posix()
            for token in FORBIDDEN_TOKENS:
                if token.lower() in lower:
                    lines = [
                        i
                        for i, line in enumerate(text.splitlines(), 1)
                        if token.lower() in line.lower()
                    ]
                    hits.append(f"{rel_str} contains forbidden token {token!r} at lines {lines[:5]}")
            if re.search(r"[A-Za-z]:\\Users\\[^\\]+\\", text):
                lines = [
                    i
                    for i, line in enumerate(text.splitlines(), 1)
                    if re.search(r"[A-Za-z]:\\Users\\[^\\]+\\", line)
                ]
                hits.append(f"{rel_str} contains hardcoded Windows user path at lines {lines[:5]}")

        self.assertEqual(
            hits,
            [],
            "Privacy / personal-path leaks detected:\n  " + "\n  ".join(hits),
        )

    def test_no_private_record_files_in_repo(self):
        """No user records, checkpoints, temp files, or runtime logs should live in the repo."""
        stray = []
        for path in sorted(REPO_ROOT.rglob("*")):
            rel_parts = path.relative_to(REPO_ROOT).parts
            if any(p in (".git", "__pycache__", ".pytest_cache") for p in rel_parts):
                continue
            if path.is_dir() and path.name in ("records", "study", "pending", "wallbank"):
                stray.append(f"directory {path.relative_to(REPO_ROOT).as_posix()}")
            if path.is_file():
                if path.name in ("active.json", ".queyan.lock", "runtime.log", "desktop.log"):
                    stray.append(path.relative_to(REPO_ROOT).as_posix())
                if path.suffix == ".tmp":
                    stray.append(path.relative_to(REPO_ROOT).as_posix())
                if path.suffix == ".json" and re.fullmatch(r"[0-9a-f]{12}", path.stem):
                    stray.append(path.relative_to(REPO_ROOT).as_posix())
        self.assertEqual(stray, [], f"Private or stray runtime files found: {stray}")

    def test_live_html_inline_js_syntax(self):
        """Every inline <script> block in live.html must pass `node --check`."""
        node = find_node()
        if not node:
            self.skipTest("node executable not found on PATH or NODE_EXE")
        html = (REPO_ROOT / "live.html").read_text("utf8")
        parser = _InlineScriptExtractor()
        parser.feed(html)
        self.assertGreaterEqual(len(parser.scripts), 2, "Expected inline scripts in live.html")

        with tempfile.TemporaryDirectory() as tmp:
            for idx, script_src in enumerate(parser.scripts):
                js_file = Path(tmp) / f"live_script_{idx}.js"
                js_file.write_text(script_src, encoding="utf8")
                proc = subprocess.run(
                    [node, "--check", str(js_file)],
                    capture_output=True,
                    text=True,
                    encoding="utf8",
                    timeout=20,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"live.html inline script #{idx} failed node --check:\n{proc.stderr}",
                )

    def test_desktop_js_syntax(self):
        """desktop.js must pass `node --check`."""
        node = find_node()
        if not node:
            self.skipTest("node executable not found on PATH or NODE_EXE")
        desktop_js = REPO_ROOT / "desktop.js"
        self.assertTrue(desktop_js.is_file())
        proc = subprocess.run(
            [node, "--check", str(desktop_js)],
            capture_output=True,
            text=True,
            encoding="utf8",
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"desktop.js syntax error:\n{proc.stderr}")

    def test_ql_i18n_dictionary_integrity(self):
        """QL dictionary in live.html must be syntactically valid, duplicate-free, and complete."""
        node = find_node()
        if not node:
            self.skipTest("node executable not found on PATH or NODE_EXE")
        html = (REPO_ROOT / "live.html").read_text("utf8")
        parser = _InlineScriptExtractor()
        parser.feed(html)
        ql_script = next((s for s in parser.scripts if "const QL=" in s), None)
        self.assertIsNotNone(ql_script, "Could not locate QL script block in live.html")

        # Check for duplicate keys in `const terms={ ... }`
        m = re.search(r"const\s+terms\s*=\s*\{(.*?)\n\s*\}", ql_script, re.DOTALL)
        self.assertIsNotNone(m, "Could not locate `const terms={...}` inside QL")
        key_matches = re.findall(r'^\s*"((?:[^"\\]|\\.)*)"\s*:', m.group(1), re.MULTILINE)
        self.assertGreater(len(key_matches), 50, "QL terms dictionary unexpectedly small")
        seen = set()
        dups = []
        for k in key_matches:
            if k in seen:
                dups.append(k)
            seen.add(k)
        self.assertEqual(dups, [], f"Duplicate keys in QL terms: {dups[:10]}")

        # Evaluate QL in Node with minimal DOM stubs and verify every entry is [non-empty en, non-empty ja].
        harness = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
const store = { 'queyan.language': 'en' };
global.localStorage = { getItem: k => store[k] ?? null, setItem: (k,v) => { store[k] = String(v); } };
global.navigator = { language: 'en-US' };
global.document = {
  documentElement: { lang: 'zh-CN', nodeType: 1, matches: () => false, getAttribute: () => null, childNodes: [] },
  addEventListener: () => {}
};
global.window = { addEventListener: () => {}, dispatchEvent: () => {} };
global.MutationObserver = class { observe() {} disconnect() {} };
global.Event = class { constructor(t) { this.type = t; } };
const termsMatch = src.match(/const\s+terms\s*=\s*(\{[\s\S]*?\n\s*\})/);
if (!termsMatch) throw new Error('terms object not found');
const terms = eval('(' + termsMatch[1] + ')');
const badEntries = [];
for (const [k, v] of Object.entries(terms)) {
  if (!Array.isArray(v) || v.length !== 2 || typeof v[0] !== 'string' || typeof v[1] !== 'string' || !v[0].trim() || !v[1].trim()) {
    badEntries.push([k, v]);
  }
}
const qlEn = eval('(function(){\n' + src + '\nreturn QL;})()');
store['queyan.language'] = 'ja';
const qlJa = eval('(function(){\n' + src + '\nreturn QL;})()');
console.log(JSON.stringify({
  count: Object.keys(terms).length,
  badEntries,
  enSample: qlEn.text('雀研'),
  jaSample: qlJa.text('复盘'),
  enLang: qlEn.lang,
  jaLang: qlJa.lang
}));
"""
        with tempfile.TemporaryDirectory() as tmp:
            ql_file = Path(tmp) / "ql.js"
            runner_file = Path(tmp) / "run_ql.js"
            ql_file.write_text(ql_script, encoding="utf8")
            runner_file.write_text(harness, encoding="utf8")
            proc = subprocess.run(
                [node, str(runner_file), str(ql_file)],
                capture_output=True,
                text=True,
                encoding="utf8",
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, f"QL evaluation failed:\n{proc.stderr}")
            info = json.loads(proc.stdout)
            self.assertEqual(info["badEntries"], [], f"Malformed QL entries: {info['badEntries'][:5]}")
            self.assertEqual(info["enLang"], "en")
            self.assertEqual(info["jaLang"], "ja")
            self.assertEqual(info["enSample"], "Queyan")
            self.assertNotEqual(info["jaSample"], "复盘")

    def test_api_route_parity_between_live_html_and_serve_py(self):
        """Every API endpoint called by live.html must exist in serve.py."""
        html = (REPO_ROOT / "live.html").read_text("utf8")
        srv = (REPO_ROOT / "serve.py").read_text("utf8")

        # Static api('route', ...) calls
        frontend_routes = set(re.findall(r"""\bapi\(\s*['"]([a-zA-Z0-9_]+)['"]""", html))
        # Ternary api(cond?'route1':'route2', ...) calls
        for a, b in re.findall(
            r"""\bapi\(\s*[^,()]*\?\s*['"]([a-zA-Z0-9_]+)['"]\s*:\s*['"]([a-zA-Z0-9_]+)['"]""",
            html,
        ):
            frontend_routes.update((a, b))
        # stepApi dynamic dispatch: const stepApi=spar?'trainstep':coachMode?'coach_step':'step'
        m_step = re.search(r"const\s+stepApi\s*=([^\n;]+)", html)
        if m_step:
            frontend_routes.update(re.findall(r"""['"]([a-zA-Z0-9_]+)['"]""", m_step.group(1)))
        # Direct POST fetch('/route', ...) calls (excluding static GET assets)
        for route in re.findall(r"""\bfetch\(\s*['"](/[a-zA-Z0-9_]+)['"]""", html):
            frontend_routes.add(route.lstrip("/"))

        # Extract api() routes implemented in serve.py
        backend_routes = set(re.findall(r"""path\s*==\s*['"]([a-zA-Z0-9_]+)['"]""", srv))
        for grp in re.findall(r"""path\s+in\s+\(([^)]+)\)""", srv):
            backend_routes.update(re.findall(r"""['"]([a-zA-Z0-9_]+)['"]""", grp))

        self.assertGreater(len(frontend_routes), 15)
        self.assertGreater(len(backend_routes), 15)

        missing_in_backend = sorted(frontend_routes - backend_routes)
        self.assertEqual(
            missing_in_backend,
            [],
            f"live.html calls API routes not handled in serve.py: {missing_in_backend}",
        )
        # Explicitly verify v0.4.0 /ext_import_cancel route parity
        self.assertIn("ext_import_cancel", frontend_routes)
        self.assertIn("ext_import_cancel", backend_routes)

    def test_live_html_version_and_no_raw_player_html_interpolation(self):
        """APP_VERSION must be valid semver and player[]/seatText()/chair() must not be interpolated raw into HTML."""
        html = (REPO_ROOT / "live.html").read_text("utf8")
        m_ver = re.search(r"""\bAPP_VERSION\s*=\s*['"](v\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)['"]""", html)
        self.assertIsNotNone(m_ver, "APP_VERSION semver constant missing or invalid in live.html")

        # Raw template interpolations ${player[...]}, ${seatText(...)}, ${chair(...)}
        raw_hits = []
        for lineno, line in enumerate(html.splitlines(), 1):
            for pat in (
                r"\$\{\s*player\[",
                r"\$\{\s*seatText\(",
                r"\$\{\s*chair\(",
            ):
                if re.search(pat, line):
                    raw_hits.append(f"L{lineno}: {line.strip()[:100]}")
            # Also catch string-concatenated HTML markup using unescaped player[]/seatText()/chair()
            if ("<" in line or "innerHTML" in line or "dialog(" in line) and re.search(
                r"\+\s*(?:player\[|seatText\(|chair\()", line
            ):
                raw_hits.append(f"L{lineno}: {line.strip()[:100]}")
        self.assertEqual(raw_hits, [], "Unescaped player/seat HTML interpolations found:\n  " + "\n  ".join(raw_hits))


if __name__ == "__main__":
    unittest.main()

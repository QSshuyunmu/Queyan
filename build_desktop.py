"""Build Queyan portable desktop app on Windows x64 (Python 3.11). Run setup.cmd once first."""
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

SRC = Path(__file__).resolve().parent

WEBVIEW2_URL = 'https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.2903.40/microsoft.web.webview2.1.0.2903.40.nupkg'
WEBVIEW2_SHA = 'ef128016dd1e51c59178c827ed5b8aa3322c57afa8675d930f8109505542ad74'
PYTHON_EMBED_URL = 'https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip'
PYTHON_EMBED_SHA = '009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b'

APP_FILES = (
    'core.py',
    'serve.py',
    'review_edits.py',
    'vault.py',
    'handlab.py',
    'tenhou6.py',
    'desktop_worker.py',
    'pxr_review.py',
    'pxr_worker.py',
    'setup_pxr.py',
    'queyan_mcp.py',
    'MCP.md',
    'pxr-win311.zip',
    'PXR.md',
    'jade.ico',
    'LICENSE',
    'CREDITS.txt',
    'smoke.py',
    'DESKTOP.md',
)

UI_SOURCE_FILES = ('live.html', 'three.min.js', 'desktop.js', 'Queyan.cs')

RUNTIME_FILES = (
    'bin/LICENSE',
    'bin/libmikiri_c.dll',
    'bin/mikiri.json',
    'code/mikiri_runtime.py',
    'weights/riichi-4p-2612.safetensors',
    'weights/MODEL-LICENSE.txt',
)

TEXT_SUFFIXES = {'.py', '.cs', '.js', '.html', '.md', '.txt', '.cmd'}

FORBIDDEN_DEST_NAMES = {
    '.env',
    'active.json',
    '.queyan.lock',
    'desktop.log',
    'runtime.log',
    'records',
    'wallbank',
    'study',
    'qa',
    'test.js',
    'test.log',
}

PRIVACY_PATTERNS = (
    (
        'hardcoded user home path',
        re.compile(
            r'(?i)(?:[A-Za-z]:(?:\\\\|\\)Users(?:\\\\|\\)(?!<|your|user\b)[^\\\s"\'`<>]+'
            r'|/Users/(?!<|your|user\b)[^/\s"\'`<>]+'
            r'|/home/(?!<|your|user\b)[^/\s"\'`<>]+)'
        ),
    ),
    (
        'hardcoded local Windows path',
        re.compile(
            r'(?i)(?<![A-Za-z0-9_])[A-Za-z]:(?:\\\\|\\)'
            r'(?!Windows(?:\\\\|\\)|Program Files(?:\\\\|\\)|path(?:\\\\|\\)to(?:\\\\|\\))'
            r'[^\\\s"\'`<>]{1,64}(?:\\\\|\\)[^\\\s"\'`<>]+'
        ),
    ),
    (
        'embedded private key or access token',
        re.compile(
            r'(?:-----BEGIN [A-Z ]*PRIVATE KEY-----|'
            r'\bghp_[A-Za-z0-9]{36}\b|'
            r'\bgithub_pat_[A-Za-z0-9_]{20,}\b|'
            r'\bsk-[A-Za-z0-9]{20,}\b)'
        ),
    ),
)


def _find_csc() -> Path:
    windir = Path(os.environ.get('WINDIR', r'C:\Windows'))
    return windir / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'


def _scan_text_privacy(path: Path) -> list[str]:
    issues = []
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return issues
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except OSError as exc:
        return [f'{path.name}: failed to read ({exc})']
    for label, pattern in PRIVACY_PATTERNS:
        for match in pattern.finditer(text):
            line_no = text.count('\n', 0, match.start()) + 1
            snippet = match.group(0)
            if len(snippet) > 80:
                snippet = snippet[:77] + '...'
            issues.append(f'{path.name}:{line_no}: {label} ({snippet})')
            if len(issues) >= 10:
                return issues
    return issues


def preflight_source(src: Path) -> None:
    """Verify core files exist, Python modules compile, HTML hooks exist, and no private data leaks."""
    errors = []

    required = list(APP_FILES) + list(UI_SOURCE_FILES)
    for name in required:
        file_path = src / name
        if not file_path.is_file():
            errors.append(f'Missing required file: {name}')
        elif file_path.stat().st_size == 0:
            errors.append(f'Empty required file: {name}')

    for forbidden in ('.env', 'active.json', '.queyan.lock', 'records', 'wallbank', 'study'):
        if (src / forbidden).exists():
            errors.append(f'Private data present in source tree (remove before packaging): {forbidden}')

    for name in required:
        file_path = src / name
        if not file_path.is_file():
            continue
        if file_path.suffix == '.py':
            try:
                compile(file_path.read_text(encoding='utf-8'), str(file_path), 'exec')
            except SyntaxError as exc:
                errors.append(f'Python syntax error in {name}:{exc.lineno}: {exc.msg}')
        errors.extend(_scan_text_privacy(file_path))

    live_path = src / 'live.html'
    if live_path.is_file():
        html = live_path.read_text(encoding='utf-8')
        fetch_count = html.count('await fetch(')
        if fetch_count < 2:
            errors.append(f'live.html expected at least 2 "await fetch(" calls, found {fetch_count}')
        if '<head>' not in html:
            errors.append('live.html is missing <head> tag for desktop.js injection')

    if errors:
        joined = '\n  - '.join(errors)
        raise SystemExit(f'Pre-flight check FAILED:\n  - {joined}')
    print('Pre-flight source check passed.', flush=True)


def preflight_deps(deps: Path) -> list[Path]:
    """Verify .venv site-packages, .runtime binaries/weights, and csc.exe are ready."""
    errors = []
    site = deps / '.venv' / 'Lib' / 'site-packages'
    package_dirs = []
    for base in ('numpy', 'numpy.libs', 'riichienv'):
        p = site / base
        if not p.is_dir():
            errors.append(f'Missing venv package directory: {p} (run setup.cmd first)')
        else:
            package_dirs.append(p)
    for dist_prefix in ('numpy-*.dist-info', 'riichienv-*.dist-info'):
        matches = sorted(p for p in site.glob(dist_prefix) if p.is_dir()) if site.is_dir() else []
        if not matches:
            errors.append(f'Missing package metadata {dist_prefix} under {site}')
        else:
            package_dirs.append(matches[-1])

    for rel in RUNTIME_FILES:
        p = deps / '.runtime' / rel
        if not p.is_file() or p.stat().st_size == 0:
            errors.append(f'Missing runtime file: {p} (run setup.cmd / install_runtime.py first)')

    csc = _find_csc()
    if not csc.is_file():
        errors.append(f'.NET Framework x64 C# compiler not found: {csc}')

    if errors:
        joined = '\n  - '.join(errors)
        raise SystemExit(f'Build dependencies check FAILED:\n  - {joined}')
    return package_dirs


def verify_output(dest: Path, is_test: bool) -> None:
    """Audit assembled output directory to ensure clean, complete, private-free packaging."""
    errors = []
    if not (dest / 'Queyan.exe').is_file() or (dest / 'Queyan.exe').stat().st_size == 0:
        errors.append('Compiled Queyan.exe is missing or empty')
    if not (dest / 'ui' / 'live.html').is_file():
        errors.append('Bundled ui/live.html is missing')
    if not is_test:
        for child in dest.iterdir():
            name = child.name.lower()
            if name in FORBIDDEN_DEST_NAMES or name.endswith('.log') or name.startswith('.env'):
                errors.append(f'Forbidden file or folder found in release output: {child.name}')
    if errors:
        joined = '\n  - '.join(errors)
        raise SystemExit(f'Post-build verification FAILED:\n  - {joined}')


def download_package(cache: Path, filename: str, url: str, sha256_hex: str) -> zipfile.ZipFile:
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / filename
    if not target.exists():
        print(f'Downloading {filename}...', flush=True)
        req = urllib.request.Request(url, headers={'User-Agent': 'Queyan-Build/1.0'})
        with urllib.request.urlopen(req, timeout=90) as resp:
            content = resp.read()
        if hashlib.sha256(content).hexdigest() != sha256_hex:
            raise ValueError(f'Checksum mismatch for downloaded {filename}')
        target.write_bytes(content)
    if hashlib.sha256(target.read_bytes()).hexdigest() != sha256_hex:
        raise ValueError(f'Checksum mismatch for cached {target}')
    return zipfile.ZipFile(target)


def main() -> None:
    ap = argparse.ArgumentParser(description='Build portable Queyan desktop bundle for Windows x64.')
    ap.add_argument('--cache', type=Path, default=SRC / 'build')
    ap.add_argument('--deps', type=Path, default=SRC)
    ap.add_argument('--test', action='store_true', help='Build QA test variant (defines TEST).')
    ap.add_argument('--preflight-only', action='store_true', help='Run source privacy and integrity checks only.')
    args = ap.parse_args()

    preflight_source(SRC)
    if args.preflight_only:
        return

    if sys.platform != 'win32' or sys.maxsize < 2**32:
        raise SystemExit('Desktop packaging requires 64-bit Windows Python 3.11.')

    package_dirs = preflight_deps(args.deps.resolve())
    cache = args.cache.resolve()
    dest = cache / ('trial' if args.test else 'app')
    dest.mkdir(exist_ok=True, parents=True)

    with download_package(cache, 'sdk.zip', WEBVIEW2_URL, WEBVIEW2_SHA) as z:
        for name in (
            'build/native/x64/WebView2Loader.dll',
            'lib/net462/Microsoft.Web.WebView2.Core.dll',
            'lib/net462/Microsoft.Web.WebView2.WinForms.dll',
            'LICENSE.txt',
        ):
            out_name = 'WebView2-LICENSE.txt' if name == 'LICENSE.txt' else Path(name).name
            (dest / out_name).write_bytes(z.read(name))

    py = dest / 'python'
    with download_package(cache, 'py.zip', PYTHON_EMBED_URL, PYTHON_EMBED_SHA) as z:
        z.extractall(py)
    (py / 'python311._pth').write_text('python311.zip\n.\n..\n', encoding='ascii')

    for pkg_dir in package_dirs:
        shutil.copytree(
            pkg_dir,
            py / pkg_dir.name,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns('__pycache__', 'tests', '*.pyi'),
        )

    for rel in RUNTIME_FILES:
        target = dest / '.runtime' / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(args.deps / '.runtime' / rel, target)

    for name in APP_FILES:
        shutil.copy2(SRC / name, dest / name)

    ui = dest / 'ui'
    ui.mkdir(exist_ok=True)
    shutil.copy2(SRC / 'jade.ico', ui / 'favicon.ico')
    shutil.copy2(SRC / 'three.min.js', ui / 'three.min.js')

    html = (SRC / 'live.html').read_text(encoding='utf-8')
    fetch_count = html.count('await fetch(')
    if fetch_count < 2:
        raise SystemExit(f'Expected at least 2 await fetch( calls in live.html, found {fetch_count}')
    desktop_js = (SRC / 'desktop.js').read_text(encoding='utf-8')
    html = html.replace('await fetch(', 'await window.queRequest(').replace(
        '<head>', '<head><script>' + desktop_js + '</script>', 1
    )
    (ui / 'live.html').write_text(html, encoding='utf-8')

    csc = _find_csc()
    cmd = [
        str(csc),
        '/nologo',
        '/target:winexe',
        '/platform:x64',
        '/optimize+',
        '/codepage:65001',
        '/win32icon:jade.ico',
        '/out:Queyan.exe',
        '/r:Microsoft.Web.WebView2.Core.dll',
        '/r:Microsoft.Web.WebView2.WinForms.dll',
    ]
    if args.test:
        cmd.append('/define:TEST')
    cmd.append(str(SRC / 'Queyan.cs'))

    print('Compiling Queyan.exe...', flush=True)
    result = subprocess.run(cmd, cwd=dest, capture_output=True, text=True)
    if result.returncode != 0:
        details = (result.stdout + '\n' + result.stderr).strip()
        raise SystemExit(f'Queyan.cs compilation failed:\n{details}')

    verify_output(dest, args.test)

    print('Running smoke test...', flush=True)
    subprocess.run([str(py / 'python.exe'), '-B', 'smoke.py'], cwd=dest, check=True)
    print(f'Build complete: {dest}', flush=True)


if __name__ == '__main__':
    main()

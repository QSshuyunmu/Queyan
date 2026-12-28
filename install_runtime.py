"""Install the pinned upstream Mikiri runtime locally. Do not commit the runtime directory."""
import argparse
import hashlib
import io
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent / '.runtime'
URL = 'https://github.com/nanomena/mikiri/releases/download/v2612/'
BINDING = 'https://raw.githubusercontent.com/nanomena/mikiri/05481ce19ef2c0ad3bc366204fa2584005a33796/bindings/python/mikiri/runtime.py'

ZIP_SHA = '07421c270583463349ce7e20b0ec4358b713fd714bf07536cb8a0a32977876fa'
BINDING_SHA = 'dee27a1eadedda967d0d2c8c085b30cdd274e48dd37e21fa7494edcb8d62923c'
LICENSE_SHA = 'b11e4bdff0567412fb02aa0825bf3b4ffed9e3bde3f2703544c394a20b8e2f3b'
WEIGHT_SHA = '00c647edef44bccef45b5df36ee5f2181fc6070bd26253968461dcb3892bae04'
BIN_FILES = ('LICENSE', 'libmikiri_c.dll', 'mikiri.json')

MAX_DOWNLOAD_BYTES = 128 * 1024 * 1024
CHUNK_SIZE = 256 * 1024
MAX_RETRIES = 3


def _configure_stdio():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            try:
                stream.reconfigure(encoding='utf-8', errors='replace')
            except Exception:
                pass


def _file_matches_sha(path: Path, expected_sha: str) -> bool:
    if not path.is_file():
        return False
    h = hashlib.sha256()
    try:
        with path.open('rb') as fp:
            while True:
                chunk = fp.read(CHUNK_SIZE)
                if not chunk:
                    break
                h.update(chunk)
    except OSError:
        return False
    return h.hexdigest() == expected_sha


def download(url: str, expected_sha: str) -> bytes:
    name = url.rsplit('/', 1)[-1]
    last_err = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            prefix = f'[{attempt}/{MAX_RETRIES}] ' if attempt > 1 else ''
            print(f'{prefix}Downloading {name}...', flush=True)
            req = urllib.request.Request(url, headers={'User-Agent': 'Queyan-Installer/1.0'})
            with urllib.request.urlopen(req, timeout=90) as resp:
                buf = bytearray()
                while True:
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > MAX_DOWNLOAD_BYTES:
                        raise ValueError(f'File exceeds safety limit ({MAX_DOWNLOAD_BYTES} bytes): {name}')
            data = bytes(buf)
            actual = hashlib.sha256(data).hexdigest()
            if actual != expected_sha:
                raise ValueError(f'Checksum mismatch for {name}: expected {expected_sha[:12]}..., got {actual[:12]}...')
            return data
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last_err = exc
            if attempt < MAX_RETRIES:
                wait_s = attempt * 2
                print(f'Download failed ({exc}); retrying in {wait_s}s...', flush=True)
                time.sleep(wait_s)
    raise SystemExit(
        f'下载失败 / Download failed: {name}\n'
        f'原因 / Cause: {last_err}\n'
        '请检查网络连接或代理设置后重试 setup.cmd。\n'
        'Check your network/proxy connection and re-run setup.cmd.'
    )


def put(rel_path: str, data: bytes) -> None:
    dest = ROOT / rel_path
    dest.parent.mkdir(exist_ok=True, parents=True)
    if dest.exists():
        try:
            if dest.read_bytes() == data:
                return
        except OSError:
            pass
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as fp:
            tmp_name = fp.name
            fp.write(data)
        os.replace(tmp_name, dest)
        tmp_name = None
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def main() -> None:
    _configure_stdio()
    parser = argparse.ArgumentParser(description='Install pinned Mikiri v2612 runtime locally.')
    parser.add_argument('--force', action='store_true', help='Re-download and overwrite existing runtime files.')
    args = parser.parse_args()

    if sys.platform != 'win32' or sys.maxsize < 2**32:
        raise SystemExit('仅支持 Windows 64 位系统。/ This package supports Windows x64 only.')

    zip_stamp = ROOT / 'bin' / '.mikiri-zip.sha256'
    bin_ready = (
        not args.force
        and zip_stamp.is_file()
        and zip_stamp.read_text(encoding='ascii', errors='ignore').strip() == ZIP_SHA
        and all((ROOT / 'bin' / k).is_file() and (ROOT / 'bin' / k).stat().st_size > 0 for k in BIN_FILES)
    )
    if bin_ready:
        print('Mikiri binaries already verified.', flush=True)
    else:
        raw_zip = download(URL + 'Mikiri-2612-win-x64.zip', ZIP_SHA)
        with zipfile.ZipFile(io.BytesIO(raw_zip)) as pkg:
            for k in BIN_FILES:
                put('bin/' + k, pkg.read('Mikiri-2612-win-x64/' + k))
        put('bin/.mikiri-zip.sha256', (ZIP_SHA + '\n').encode('ascii'))

    files = (
        ('code/mikiri_runtime.py', BINDING, BINDING_SHA),
        ('weights/MODEL-LICENSE.txt', URL + 'MODEL-LICENSE.txt', LICENSE_SHA),
        ('weights/riichi-4p-2612.safetensors', URL + 'riichi-4p-2612.safetensors', WEIGHT_SHA),
    )
    for rel_path, url, sha in files:
        dest = ROOT / rel_path
        if not args.force and _file_matches_sha(dest, sha):
            print(f'{dest.name} already verified.', flush=True)
            continue
        put(rel_path, download(url, sha))

    print('Mikiri v2612 installed. / Mikiri v2612 已安装就绪。', flush=True)


if __name__ == '__main__':
    main()

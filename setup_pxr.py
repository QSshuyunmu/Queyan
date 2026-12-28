"""Install Queyan's inference-only PxR adapter without touching the game environment."""
import argparse, hashlib, os, shutil, stat, subprocess, sys, tempfile, time, urllib.error, urllib.request, zipfile
from pathlib import Path
from pxr_review import APP, CONFIG, NATIVE, PYTHON, native_run, shutdown

BUNDLE_SHA = '082ccb81e7892f96220752a2e13700439000a039d02c83f547fe9dd290d560dd'
MODEL_SHA = '4a1245db306cc0b650e9608cbb4c304ef03dde72ecaa6dfb708b65a0fb747924'
MODEL = 'pxr_7M_v1.2.pt'
URL = 'https://github.com/ShintaroMinami/pxr-mahjong/releases/download/models/' + MODEL
_MAX_MODEL_BYTES = 30_000_000


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _download_model(weight):
    last_err = None
    for attempt in (1, 2):
        tmp_path = None
        try:
            print(f'Downloading PxR 7M v1.2 by Shintaro Minami (CC BY-NC 4.0) [attempt {attempt}/2]', flush=True)
            req = urllib.request.Request(URL, headers={'User-Agent': 'Queyan-PxR-Setup/1.0'})
            with urllib.request.urlopen(req, timeout=150) as response:
                h = hashlib.sha256()
                total = 0
                with tempfile.NamedTemporaryFile(dir=NATIVE, prefix='.pxr-dl-', suffix='.tmp', delete=False) as f:
                    tmp_path = Path(f.name)
                    while True:
                        chunk = response.read(1 << 18)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > _MAX_MODEL_BYTES:
                            raise ValueError('Downloaded weight exceeds maximum expected size')
                        h.update(chunk)
                        f.write(chunk)
                    f.flush()
                    os.fsync(f.fileno())
            if h.hexdigest() != MODEL_SHA:
                raise ValueError('Weight checksum failed')
            os.replace(tmp_path, weight)
            tmp_path = None
            return
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last_err = exc
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            if attempt == 1:
                time.sleep(2.0)
    raise RuntimeError(f'Failed to download PxR model weights: {last_err}') from last_err


def validate_zip(bundle):
    """Validate archive integrity and reject path traversal, absolute paths, or symlinks."""
    with zipfile.ZipFile(bundle, 'r') as z:
        bad = z.testzip()
        if bad is not None:
            raise ValueError(f'Corrupted entry in PxR bundle: {bad}')
        infos = z.infolist()
        if not infos:
            raise ValueError('PxR bundle is empty')
        for info in infos:
            name = info.filename
            if not name or '\x00' in name:
                raise ValueError(f'Invalid archive member name: {name!r}')
            norm = name.replace('\\', '/')
            if norm.startswith('/') or (len(norm) >= 2 and norm[1] == ':'):
                raise ValueError(f'Absolute path in PxR bundle: {name}')
            parts = [p for p in norm.split('/') if p]
            if any(p == '..' for p in parts):
                raise ValueError(f'Path traversal in PxR bundle: {name}')
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise ValueError(f'Symlink entry disallowed in PxR bundle: {name}')


def extract_bundle(bundle, dest):
    """Validate and atomically install zip top-level entries into site-packages."""
    validate_zip(bundle)
    dest = Path(dest).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix='.pxr-stage-', dir=dest.parent))
    backups = []
    installed = []
    try:
        with zipfile.ZipFile(bundle, 'r') as z:
            for info in z.infolist():
                target = (stage / info.filename).resolve()
                if not (target == stage or stage in target.parents):
                    raise ValueError(f'Unsafe archive member target: {info.filename}')
            z.extractall(stage)

        entries = list(stage.iterdir())
        if not entries:
            raise ValueError('PxR bundle extracted no files')

        for src in entries:
            dst = dest / src.name
            if dst.exists():
                bak = dest / f'.{src.name}.bak-{os.getpid()}'
                if bak.exists():
                    shutil.rmtree(bak) if bak.is_dir() else bak.unlink()
                os.replace(dst, bak)
                backups.append((dst, bak))
            os.replace(src, dst)
            installed.append(dst)

        for _, bak in backups:
            try:
                shutil.rmtree(bak) if bak.is_dir() else bak.unlink()
            except OSError:
                pass
    except BaseException:
        for dst in installed:
            try:
                if dst.exists():
                    shutil.rmtree(dst) if dst.is_dir() else dst.unlink()
            except OSError:
                pass
        for dst, bak in reversed(backups):
            try:
                if bak.exists() and not dst.exists():
                    os.replace(bak, dst)
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _write_config(value):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG.with_suffix('.tmp')
    try:
        with open(tmp, 'w', encoding='utf8') as fh:
            fh.write(value)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, CONFIG)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def install():
    if sys.platform != 'win32' or sys.version_info[:2] != (3, 11) or sys.maxsize < 2**32:
        raise SystemExit('Use 64-bit Windows Python 3.11')
    bundle = APP / 'pxr-win311.zip'
    if not bundle.is_file():
        raise FileNotFoundError(f'Missing PxR bundle: {bundle}')
    if sha(bundle) != BUNDLE_SHA:
        raise ValueError('PxR runtime checksum failed')
    NATIVE.mkdir(exist_ok=True, parents=True)
    weight = NATIVE / MODEL
    if not weight.exists() or sha(weight) != MODEL_SHA:
        _download_model(weight)
    env_dir = NATIVE / 'env'
    if not PYTHON.exists():
        try:
            import venv
        except ImportError as exc:
            raise SystemExit('Full 64-bit Windows Python 3.11 (with venv) is required. Run: py -3.11 setup_pxr.py --accept-cc-by-nc') from exc
        venv.create(env_dir, with_pip=True)
    pip = [str(PYTHON), '-I', '-m', 'pip', 'install', '--disable-pip-version-check', '--only-binary=:all:', '--timeout', '150']
    try:
        subprocess.run(pip + ['riichienv==0.4.8', 'numpy==2.4.6'], check=True)
        subprocess.run(pip + ['torch==2.15.0+cpu', '--index-url', 'https://download.pytorch.org/whl/cpu'], check=True)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            f'pip install failed (exit {exc.returncode}). Check network/proxy and retry setup_pxr.py.'
        ) from exc
    extract_bundle(bundle, env_dir / 'Lib' / 'site-packages')
    try:
        if native_run(b'[]\n') != []:
            raise RuntimeError('PxR smoke test failed')
    finally:
        shutdown()
    _write_config('native')
    print('PxR 7M v1.2 ready. Restart Queyan to use four reviewers.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='PxR weights by Shintaro Minami. Non-commercial use only. See PXR.md.')
    flags = parser.add_mutually_exclusive_group(required=True)
    flags.add_argument('--accept-cc-by-nc', action='store_true')
    flags.add_argument('--disable', action='store_true')
    args = parser.parse_args()
    if args.disable:
        CONFIG.unlink(missing_ok=True)
        shutdown()
        print('Future PxR jobs disabled. Existing results retained.')
    else:
        install()

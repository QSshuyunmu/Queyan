from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import atexit
import gzip
import hashlib
import json
import os
import signal
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser

import vault

APP = Path(__file__).resolve().parent
os.chdir(APP)
sys.dont_write_bytecode = True
os.environ['OMP_NUM_THREADS'] = '1'
port = int(os.environ.get('DOJO_PORT', '18687'))
addr = '127.0.0.1:' + str(port)
url = 'http://' + addr
folder = Path(os.environ.get('DOJO_SAVE', str(Path(os.getenv('LOCALAPPDATA', APP)) / 'Queyan' / 'records')))
folder.mkdir(parents=True, exist_ok=True)
savepath = folder / 'active.json'
pending_dir = folder / 'pending'

MAX_BODY_DEFAULT = 4096
MAX_BODY_LARGE = 16 * 1024 * 1024
LARGE_BODY_PATHS = frozenset(('/restore', '/study', '/ext_preview'))
_ASSET_CACHE_LOCK = threading.Lock()
_ASSET_CACHE = {}  # path_str -> (mtime_ns, size, raw_bytes, gz_bytes, etag)


def _load_static_asset(asset_path):
    """Return cached (raw_bytes, gz_bytes, etag) for a static file, keyed by (mtime_ns, size)."""
    path = Path(asset_path)
    st = path.stat()
    sig = (st.st_mtime_ns, st.st_size)
    key = str(path.resolve())
    with _ASSET_CACHE_LOCK:
        cached = _ASSET_CACHE.get(key)
        if cached is not None and cached[0] == sig[0] and cached[1] == sig[1]:
            return cached[2], cached[3], cached[4]
    raw = path.read_bytes()
    gz = gzip.compress(raw, compresslevel=6)
    etag = '"' + hashlib.sha256(raw).hexdigest()[:16] + '"'
    with _ASSET_CACHE_LOCK:
        _ASSET_CACHE[key] = (sig[0], sig[1], raw, gz, etag)
    return raw, gz, etag


def _accepts_gzip(header_val):
    if not header_val:
        return False
    for part in header_val.split(','):
        segs = [s.strip().lower() for s in part.split(';') if s.strip()]
        if not segs or segs[0] != 'gzip':
            continue
        q = 1.0
        for param in segs[1:]:
            if param.startswith('q='):
                try:
                    q = float(param[2:])
                except ValueError:
                    q = 0.0
        if q > 0.0:
            return True
    return False


def _etag_matches(if_none_match, etag):
    if not if_none_match or not etag:
        return False
    for raw_tag in if_none_match.split(','):
        tag = raw_tag.strip()
        if tag == '*' or tag == etag or (tag.startswith('W/') and tag[2:].strip() == etag):
            return True
    return False


class ApiError(ValueError):
    """Domain/validation error carrying an HTTP status code while remaining a ValueError."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def atomic(dest, obj, sync=True):
    result = vault.atomic_write_json(dest, obj, sync=sync)
    dest_path = Path(dest)
    if dest_path.suffix == '.json' and vault.is_valid_record_id(dest_path.stem):
        record_index.invalidate(dest_path.parent, dest_path.stem)
        catalog_cache.pop(dest_path.stem, None)
    return result


_state_lock = threading.RLock()
_stop_event = threading.Event()
_shutdown_done = False
_lock_handle = None

m = None
coach = None
pending = {}
sparring = {}
continuations = {}
coach_pxr_jobs = {}
catalog_cache = {}
record_index = vault.RecordIndex()

analysis_lane = ThreadPoolExecutor(max_workers=1)
coach_pxr_lane = ThreadPoolExecutor(max_workers=1)


def _savepath():
    # Respect tests that monkeypatch either serve.savepath or serve.folder.
    return savepath if savepath.parent == folder or savepath.name != 'active.json' else folder / 'active.json'


def _pending_dir():
    return pending_dir if pending_dir.parent == folder or pending_dir.name != 'pending' else folder / 'pending'


def snapshot(g):
    return dict(
        id=g.id,
        seed=g.seed,
        seat=g.seat,
        bots=g.bots,
        sources={f['seq']: f['inputSource'] for f in g.frames if 'inputSource' in f},
        actions=g.choices,
        hold=g.hold,
        seq=g.seq,
        done=g.e.done(),
        errors=g.botErrors,
    )


def save(sync=True):
    with _state_lock:
        if m is not None:
            atomic(_savepath(), snapshot(m), sync=sync)


def rebuild(a):
    g = Match(a['seed'], seat=a.get('seat', 0), bots=a.get('bots', 'ABC'))
    g.id = vault.validate_record_id(a['id'])
    g.enabled = False
    for x in a['actions']:
        if g.hold:
            g.step()
        g.step(replay={int(i): k for i, k in x.items()})
    if not a['hold'] and g.hold:
        g.step()
    assert g.seq == a['seq'] and g.e.done() == a['done']
    for f in g.frames:
        source = a.get('sources', {}).get(str(f['seq']))
        if source in ('manual', 'auto'):
            f['inputSource'] = source
    g.botErrors = a['errors']
    g.enabled = True
    if a['actions']:
        g.queue()
    return g


def restore():
    global m
    with _state_lock:
        sp = _savepath()
        if sp.exists():
            try:
                a = json.loads(sp.read_text(encoding='utf-8'))
                rid = vault.validate_record_id(a.get('id'))
                if not a['done'] or not (folder / (rid + '.json')).exists():
                    m = rebuild(a)
            except Exception:
                traceback.print_exc()
        pdir = _pending_dir()
        if pdir.is_dir():
            for path in pdir.glob('*.json'):
                if not vault.is_valid_record_id(path.stem):
                    continue
                if (folder / path.name).exists() or (m and path.stem == m.id):
                    continue
                try:
                    a = json.loads(path.read_text(encoding='utf-8'))
                    if a.get('done') and a.get('id') == path.stem:
                        pending[a['id']] = rebuild(a)
                except Exception:
                    traceback.print_exc()


def donefile(g):
    return vault.safe_record_path(folder, g.id)


def store():
    with _state_lock:
        pdir = _pending_dir()
        for g in [*pending.values(), m]:
            if not g or not g.e.done() or g.collect():
                continue
            target = donefile(g)
            if not target.exists():
                events = [dict(g.log[0], names=g.names)] + g.log[1:]
                record = dict(
                    id=g.id,
                    seat=g.seat,
                    bots=g.bots,
                    origin='queyan',
                    rule='tenhou',
                    decks=g.decks,
                    frames=g.frames,
                    results=g.results,
                    events=events,
                    errors=g.botErrors,
                    at=int(time.time()),
                )
                atomic(target, record)
                try:
                    from pxr_review import CONFIG, review
                    if CONFIG.is_file():
                        review(folder, record)
                except Exception:
                    traceback.print_exc()
            if pending.pop(g.id, None):
                (pdir / (g.id + '.json')).unlink(missing_ok=True)


def archive_paths():
    yield 'Queyan', folder


def past(origin=None):
    items, _ = record_index.scan(archive_paths(), origin=origin)
    items.sort(key=lambda r: (r['mtime_ns'], r['id']), reverse=True)
    return [r['id'] for r in items]


def detail(i):
    info = record_index.detail(folder, i)
    if info is None:
        catalog_cache.pop(i, None)
        return None
    catalog_cache[i] = info
    return info


def archive_index(origin=None):
    items, corrupted = record_index.scan(archive_paths(), origin=origin)
    seen = {r['id'] for r in items} | {r['id'] for r in corrupted}
    unfinished = []
    for source, directory in archive_paths():
        if not directory.is_dir():
            continue
        checkpoint = directory / 'active.json'
        if checkpoint.exists():
            try:
                snap = json.loads(checkpoint.read_text(encoding='utf-8'))
                snap_id = snap.get('id')
                if isinstance(snap, dict) and vault.is_valid_record_id(snap_id) and snap_id not in seen:
                    unfinished.append(dict(source=source, done=bool(snap['done']), seq=int(snap['seq'])))
            except (OSError, ValueError, KeyError, TypeError):
                pass
    from pxr_review import CONFIG, VERSION
    public_items = [
        {k: r[k] for k in ('id', 'source', 'version', 'at', 'origin', 'rule', 'rank', 'points', 'seat', 'hands')}
        for r in sorted(items, key=lambda r: (r['at'], r['id']))
    ]
    return dict(
        pxr=CONFIG.is_file() or (folder / VERSION).is_dir(),
        items=public_items,
        unfinished=unfinished,
        pending=len(pending),
        sample=(APP / 'sample.json').exists(),
        corrupted=corrupted,
    )


def archived(i):
    if not vault.is_valid_record_id(i):
        raise ApiError('无效的牌谱编号', 400)
    for _, directory in archive_paths():
        try:
            file = vault.safe_record_path(directory, i)
        except ValueError:
            continue
        if file.is_file() and not file.is_symlink():
            return file
    raise ApiError('该牌谱尚未开放复盘', 404)


def coach_pxr_result(cid, seq):
    from pxr_review import CONFIG, run_batch
    if not CONFIG.is_file():
        return dict(state='off')
    with _state_lock:
        if not coach or coach.id != cid or coach.seq != seq:
            return dict(state='stale')
        token = (cid, seq)
        job = coach_pxr_jobs.get(token)
        if job is None:
            for old, task in list(coach_pxr_jobs.items()):
                if old != token:
                    task.cancel()
                    coach_pxr_jobs.pop(old, None)
            raw = coach.coach_pxr_raw()
            if not raw:
                return dict(state='stale')
            job = coach_pxr_lane.submit(lambda r=raw: run_batch([r])[0][0])
            coach_pxr_jobs[token] = job
    if not job.done():
        return dict(state='pending')
    try:
        return dict(state='ready', row=job.result())
    except Exception:
        with _state_lock:
            coach_pxr_jobs.pop(token, None)
        traceback.print_exc()
        return dict(state='error')


def call_result(i, idx, tracks='ABC'):
    from handlab import follow_calls
    if not isinstance(idx, int) or isinstance(idx, bool):
        raise ApiError('无效的决策索引', 400)
    if not isinstance(tracks, str) or not tracks or len(tracks) > 4 or any(x not in 'ABCP' for x in tracks):
        raise ApiError('Invalid reviewers', 400)
    tracks = ''.join(b for b in 'ABCP' if b in tracks)
    token = (i, idx, tracks)
    with _state_lock:
        if token not in continuations:
            for old, task in list(continuations.items()):
                if task.cancel() or (task.done() and len(continuations) > 256):
                    continuations.pop(old, None)
            continuations[token] = analysis_lane.submit(follow_calls, read_archive(i), idx, tracks, folder)
        job = continuations[token]
    if not job.done():
        return {'working': True}
    try:
        return job.result()
    except Exception:
        with _state_lock:
            continuations.pop(token, None)
        raise


def read_archive(i):
    from handlab import recover
    if i == 'sample':
        f = APP / 'sample.json'
        if not f.is_file():
            raise ApiError('示例牌谱不存在', 404)
    else:
        f = archived(i)
    try:
        data = vault.load_record_json(f)
    except ValueError as exc:
        raise ApiError(str(exc), 409) from exc
    if i != 'sample' and not data.get('decks'):
        wallpath = folder / 'wallbank' / (i + '.json')
        if wallpath.exists():
            try:
                data['decks'] = json.loads(wallpath.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                walls = recover(f, data)
                if walls:
                    wallpath.parent.mkdir(parents=True, exist_ok=True)
                    atomic(wallpath, walls)
                    data['decks'] = walls
        else:
            walls = recover(f, data)
            if walls:
                wallpath.parent.mkdir(parents=True, exist_ok=True)
                atomic(wallpath, walls)
                data['decks'] = walls
    return data


def _require_record_id(q, allow_sample=False):
    rid = q.get('id')
    if allow_sample and rid == 'sample':
        return rid
    if not vault.is_valid_record_id(rid):
        raise ApiError('无效的牌谱编号', 400)
    return rid


def _require_int(q, field, message):
    val = q.get(field)
    if type(val) is not int:
        raise ApiError(message, 400)
    return val


def api(path, q):
    global m, coach
    if not isinstance(q, dict):
        raise ApiError('请求参数格式错误', 400)
    if path == 'coach_eval':
        target_id = q.get('id')
        target_seq = q.get('seq')
        with _state_lock:
            g = coach
            if not g or g.id != target_id or g.seq != target_seq or not g.actionable or g.hold or g.e.done():
                return dict(state='stale')
            cached = g.coach_eval_cached()
            if cached is not None:
                return dict(state='ready', coach=cached)
            g.coach_eval_start()
        return dict(state='pending')
    with _state_lock:
        store()
        if path == 'coach_state':
            from pxr_review import CONFIG
            return dict(game=coach.status() if coach else None, pxr=CONFIG.is_file())
        if path == 'coach_new':
            old = coach
            fresh = Match(review=False, bots=q.get('bots', 'ABC'), coach=True)
            coach = fresh
            for task in coach_pxr_jobs.values():
                task.cancel()
            coach_pxr_jobs.clear()
            if old:
                old.abandon()
            from pxr_review import CONFIG
            return dict(game=coach.status(), pxr=CONFIG.is_file())
        if path == 'coach_step':
            if not coach or coach.id != q.get('id') or coach.seq != q.get('seq'):
                raise ApiError('学习局进度已变化，请重开或刷新', 409)
            coach.step(q.get('key'))
            return coach.status(sync_coach=False)
        if path == 'coach_pxr':
            return coach_pxr_result(q.get('id'), q.get('seq'))
        if path == 'coach_drop':
            if coach:
                coach.abandon()
                coach = None
            for task in coach_pxr_jobs.values():
                task.cancel()
            coach_pxr_jobs.clear()
            return {}
        if path == 'study':
            from review_edits import commit
            return commit(folder, q)
        if path == 'portable':
            rid = _require_record_id(q, allow_sample=True)
            data = read_archive(rid)
            return vault.pack(data)
        if path == 'export_tenhou6':
            from tenhou6 import export_tenhou6, export_tenhou6_url
            rid = _require_record_id(q, allow_sample=True)
            data = read_archive(rid)
            obj = export_tenhou6(data)
            out = dict(data=obj, filename=f'queyan-{rid}-tenhou6.json')
            try:
                viewer_url = export_tenhou6_url(data)
                if isinstance(viewer_url, str) and len(viewer_url) <= 65536:
                    out['url'] = viewer_url
            except Exception:
                pass
            return out
        if path == 'ext_preview':
            from tenhou6 import preview_external
            return preview_external(text=q.get('text'), url=q.get('url'))
        if path == 'ext_import':
            from tenhou6 import start_import_external
            return start_import_external(q.get('token'), q.get('seat', 0), folder, atomic)
        if path == 'ext_import_status':
            from tenhou6 import poll_import_external
            return poll_import_external(q.get('job'))
        if path == 'ext_import_cancel':
            from tenhou6 import cancel_import_external
            job = q.get('job')
            if not isinstance(job, str) or not job.strip():
                raise ApiError('无效的导入任务编号', 400)
            return cancel_import_external(job.strip())
        if path == 'restore':
            live_ids = set(pending) | ({m.id} if m and not m.e.done() else set())
            return vault.restore(q, folder, archived, live_ids, atomic)
        if path in ('history', 'records'):
            try:
                return archive_index(origin=q.get('origin'))
            except ValueError as exc:
                raise ApiError(str(exc), 400) from exc
        if path == 'catalog':
            try:
                items, corrupted = record_index.scan(archive_paths(), origin=q.get('origin'))
            except ValueError as exc:
                raise ApiError(str(exc), 400) from exc
            items.sort(key=lambda r: (r['mtime_ns'], r['id']), reverse=True)
            ids = [r['id'] for r in items]
            details = {}
            for r in items:
                info = {k: r[k] for k in ('at', 'rank', 'points', 'seat', 'hands', 'origin', 'rule', 'title', 'bots', 'frames', 'errors')}
                catalog_cache[r['id']] = info
                details[r['id']] = info
            for c in corrupted:
                catalog_cache.pop(c['id'], None)
                details[c['id']] = None
            return dict(
                past=ids,
                details=details,
                pending=list(pending),
                sample=(APP / 'sample.json').exists(),
                corrupted=corrupted,
            )
        if path == 'state':
            return dict(
                game=m.status() if m else None,
                past=past(),
                pending=list(pending),
                sample=(APP / 'sample.json').exists(),
            )
        if path == 'timeline':
            from handlab import timeline
            rid = _require_record_id(q, allow_sample=True)
            hand = _require_int(q, 'hand', '无效的局号')
            raw = read_archive(rid)
            try:
                return timeline(raw, hand)
            except IndexError as exc:
                raise ApiError('无此局号', 404) from exc
        if path in ('inspect', 'continuation', 'train'):
            from handlab import enrich, practice
            rid = _require_record_id(q, allow_sample=True)
            if path == 'continuation':
                idx = _require_int(q, 'index', '无效的决策索引')
                return call_result(rid, idx, q.get('tracks', 'ABC'))
            if path == 'inspect' and (rid in pending or (m and m.id == rid and m.e.done() and not donefile(m).exists())):
                g = pending.get(rid, m)
                return dict(pending=len(g.jobs), total=len(g.results) * 3)
            raw = read_archive(rid)
            if path == 'inspect':
                from pxr_review import review
                try:
                    status = review(folder, raw) if rid != 'sample' else dict(state='off')
                except Exception:
                    traceback.print_exc()
                    status = dict(state='error')
                if q.get('pxrOnly'):
                    return status
                raw['pxr'] = status
                return enrich(raw)
            idx = _require_int(q, 'index', '无效的决策索引')
            g = practice(raw, idx)
            g.undoStack = []
            g.branchLog = []
            if len(sparring) >= 3:
                sparring.pop(next(iter(sparring))).close()
            sparring[g.id] = g
            return dict(g.status(), original=g.isOriginal, branchLog=[])
        if path in ('trainstep', 'drop', 'undo'):
            from handlab import training_state, undo_training, advance_training
            gid = q.get('id')
            if not isinstance(gid, str) or not gid:
                raise ApiError('无效的重打编号', 400)
            g = sparring.get(gid)
            if path == 'drop':
                if g:
                    sparring.pop(g.id).close()
                return {}
            if path == 'undo' and g and q.get('seq') == g.seq:
                u = undo_training(g)
                del sparring[g.id]
                sparring[u.id] = u
                return training_state(u)
            if not g or q.get('seq') != g.seq or g.hold:
                raise ApiError('重打已结束或进度已变化', 409)
            return advance_training(g, q.get('key'))
        if path == 'restart':
            if not m or m.id != q.get('id') or m.seq != q.get('seq') or m.e.done():
                raise ApiError('牌局已变化或半庄已结束，请刷新后再试。', 409)
            old = m
            fresh = Match(bots=q.get('bots', old.bots))
            try:
                status = fresh.status()
                atomic(_savepath(), snapshot(fresh))
            except Exception:
                fresh.abandon()
                raise
            m = fresh
            old.abandon()
            return status
        if path == 'new':
            sp = _savepath()
            if not m and sp.is_file():
                try:
                    prior = json.loads(sp.read_text(encoding='utf-8'))
                    pid = prior.get('id')
                    if prior.get('done') and vault.is_valid_record_id(pid) and (folder / (pid + '.json')).is_file():
                        read_archive(pid)
                except Exception:
                    traceback.print_exc()
            if m and not m.e.done():
                raise ApiError('先完成当前半庄', 409)
            if m and not donefile(m).exists():
                pdir = _pending_dir()
                pdir.mkdir(parents=True, exist_ok=True)
                atomic(pdir / (m.id + '.json'), snapshot(m))
                pending[m.id] = m
            m = Match(bots=q.get('bots', 'ABC'))
            save()
            return m.status()
        if path == 'step':
            if not m or m.id != q.get('id') or m.seq != q.get('seq'):
                raise ApiError('进度已变化，请刷新页面', 409)
            count = len(m.frames)
            key = q.get('key')
            m.step(key)
            if len(m.frames) > count and q.get('inputSource') in ('auto', 'manual'):
                m.frames[-1]['inputSource'] = q['inputSource']
            save(sync=(key is not None or m.hold or m.e.done()))
            if pending or m.e.done():
                store()
            return m.status()
        if path == 'report':
            rid = _require_record_id(q, allow_sample=True)
            if rid == 'sample':
                f = APP / 'sample.json'
                if not f.is_file():
                    raise ApiError('示例牌谱不存在', 404)
            elif rid in pending or (m and m.id == rid and m.e.done() and not donefile(m).exists()):
                g = pending.get(rid, m)
                return dict(pending=len(g.jobs), total=len(g.results) * 3)
            else:
                f = archived(rid)
            try:
                raw = vault.load_record_json(f)
            except ValueError as exc:
                raise ApiError(str(exc), 409) from exc
            from pxr_review import review
            if rid != 'sample':
                try:
                    raw['pxr'] = review(folder, raw)
                except Exception:
                    traceback.print_exc()
                    raw['pxr'] = dict(state='error')
            return raw
        raise ApiError('unsupported', 404)


class Handler(BaseHTTPRequestHandler):
    timeout = 1.5

    def log_message(self, *a):
        pass

    def _expected_host(self):
        srv = getattr(self, 'server', None)
        if srv is not None and hasattr(srv, 'server_address'):
            host, bound_port = srv.server_address[:2]
            return f'{host}:{bound_port}'
        return addr

    def sendb(self, data, typ='application/json', status=200, close=False):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False, allow_nan=False).encode('utf-8')
        if close:
            self.close_connection = True
        self.send_response(status)
        self.send_header('Content-Type', typ + ';charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Pragma', 'no-cache')
        self.send_header('Expires', '0')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        if close:
            self.send_header('Connection', 'close')
        self.end_headers()
        try:
            self.wfile.write(data)
            self.wfile.flush()
        except OSError:
            pass

    def _reject_post(self, message, status):
        """Send an early POST error and half-close/drain cleanly to avoid Windows TCP RST (WinError 10053)."""
        self.sendb({'error': message}, status=status, close=True)
        try:
            self.connection.shutdown(1)  # socket.SHUT_WR: deliver response + FIN before draining
            self.connection.settimeout(0.05)
            drained = 0
            while drained < 262144:
                chunk = self.connection.recv(16384)
                if not chunk:
                    break
                drained += len(chunk)
        except OSError:
            pass

    def send_asset(self, asset_path, typ, compressible=True):
        try:
            raw, gz, etag = _load_static_asset(asset_path)
        except OSError:
            return self.sendb({'error': 'not found'}, status=404)
        if _etag_matches(self.headers.get('If-None-Match'), etag):
            self.send_response(304)
            self.send_header('ETag', etag)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Pragma', 'no-cache')
            self.send_header('Expires', '0')
            self.send_header('Vary', 'Accept-Encoding')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.end_headers()
            return
        use_gz = compressible and _accepts_gzip(self.headers.get('Accept-Encoding')) and len(gz) < len(raw)
        body = gz if use_gz else raw
        self.send_response(200)
        self.send_header('Content-Type', typ + ';charset=utf-8' if typ.startswith(('text/', 'application/')) else typ)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('ETag', etag)
        self.send_header('Vary', 'Accept-Encoding')
        if use_gz:
            self.send_header('Content-Encoding', 'gzip')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Pragma', 'no-cache')
        self.send_header('Expires', '0')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.end_headers()
        try:
            self.wfile.write(body)
            self.wfile.flush()
        except OSError:
            pass

    def do_GET(self):
        Handler.last = time.monotonic()
        expected = self._expected_host()
        if self.headers.get('Host') != expected:
            return self.sendb({'error': 'forbidden'}, status=403)
        parsed = urllib.parse.urlsplit(self.path)
        route = parsed.path
        if route == '/three.min.js':
            return self.send_asset(APP / 'three.min.js', 'application/javascript', compressible=True)
        if route == '/desktop.js':
            return self.send_asset(APP / 'desktop.js', 'application/javascript', compressible=True)
        if route == '/ping':
            return self.sendb({'app': 'queyan-public-1'})
        if route == '/favicon.ico':
            return self.send_asset(APP / 'jade.ico', 'image/x-icon', compressible=True)
        if route in ('/', '/live.html'):
            return self.send_asset(APP / 'live.html', 'text/html', compressible=True)
        if route == '/api/records':
            qs = urllib.parse.parse_qs(parsed.query)
            origin = (qs.get('origin') or [None])[0]
            try:
                return self.sendb(archive_index(origin=origin))
            except ValueError as ex:
                return self.sendb({'error': str(ex)}, status=400)
            except Exception:
                traceback.print_exc()
                return self.sendb({'error': '读取牌谱索引失败'}, status=500)
        return self.sendb({'error': 'not found'}, status=404)

    def do_POST(self):
        Handler.last = time.monotonic()
        expected = self._expected_host()
        if (
            self.headers.get('Host') != expected
            or self.headers.get('Origin') != 'http://' + expected
            or self.headers.get('X-Dojo') != '1'
        ):
            return self._reject_post('forbidden', 403)
        parsed = urllib.parse.urlsplit(self.path)
        route = parsed.path
        if route == '/api/records':
            op = 'records'
        elif route.startswith('/') and '/' not in route[1:] and route != '/':
            op = route[1:]
        else:
            return self._reject_post('not found', 404)
        raw_len = self.headers.get('Content-Length')
        if raw_len is None:
            return self._reject_post('无效的请求长度', 400)
        raw_len = raw_len.strip()
        if not raw_len or not raw_len.isascii() or not raw_len.isdigit():
            return self._reject_post('无效的请求长度', 400)
        if len(raw_len) > 9:
            return self._reject_post('请求内容过大', 413)
        n = int(raw_len)
        limit = MAX_BODY_LARGE if route in LARGE_BODY_PATHS else MAX_BODY_DEFAULT
        if n > limit:
            return self._reject_post('请求内容过大', 413)
        if n < 2:
            return self._reject_post('无效的请求长度', 400)
        try:
            body_bytes = self.rfile.read(n)
            if len(body_bytes) != n:
                return self.sendb({'error': '请求体不完整'}, status=400)
            payload = json.loads(body_bytes.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return self.sendb({'error': '无效的 JSON 请求体'}, status=400)
        except OSError:
            return
        if not isinstance(payload, dict):
            return self.sendb({'error': '请求体必须为 JSON 对象'}, status=400)
        try:
            self.sendb(api(op, payload))
        except ApiError as ex:
            self.sendb({'error': str(ex)}, status=ex.status)
        except ValueError as ex:
            self.sendb({'error': str(ex)}, status=409)
        except Exception:
            traceback.print_exc()
            self.sendb({'error': '牌局未能推进，刷新可重新读取已保存进度。'}, status=500)


def own_records():
    global _lock_handle
    folder.mkdir(parents=True, exist_ok=True)
    lock = open(folder / '.queyan.lock', 'a+b')
    try:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise RuntimeError('Close the other Queyan window before using this folder.')
    _lock_handle = lock
    return lock


def shutdown():
    """Idempotent cleanup of active games, checkpoints, executors, and helper processes."""
    global _shutdown_done, _lock_handle, m, coach
    with _state_lock:
        if _shutdown_done:
            return
        _shutdown_done = True
        try:
            store()
        except Exception:
            traceback.print_exc()
        if m is not None:
            try:
                if not m.e.done():
                    atomic(_savepath(), snapshot(m))
            except Exception:
                traceback.print_exc()
        for task in list(continuations.values()) + list(coach_pxr_jobs.values()):
            try:
                task.cancel()
            except Exception:
                pass
        continuations.clear()
        coach_pxr_jobs.clear()
        games = [m, coach, *pending.values(), *sparring.values()]
        for g in games:
            if g is None:
                continue
            try:
                if hasattr(g, 'review_stop'):
                    g.review_stop.set()
                if hasattr(g, 'abandon'):
                    g.abandon()
                elif hasattr(g, 'close'):
                    g.close()
            except Exception:
                traceback.print_exc()
        m = None
        coach = None
        pending.clear()
        sparring.clear()

    for lane in (analysis_lane, coach_pxr_lane):
        try:
            lane.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            try:
                lane.shutdown(wait=False)
            except Exception:
                pass
        except Exception:
            pass

    t6_mod = sys.modules.get('tenhou6')
    if t6_mod is not None and hasattr(t6_mod, 'cancel_all_imports'):
        try:
            t6_mod.cancel_all_imports()
        except Exception:
            traceback.print_exc()

    pxr_mod = sys.modules.get('pxr_review')
    if pxr_mod is not None:
        proc = getattr(pxr_mod, '_child', None)
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    if _lock_handle is not None:
        try:
            _lock_handle.close()
        except OSError:
            pass
        _lock_handle = None


atexit.register(shutdown)


def _install_signal_handlers():
    if threading.current_thread() is not threading.main_thread():
        return

    def _on_signal(signum, frame):
        _stop_event.set()

    for sig_name in ('SIGINT', 'SIGTERM'):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except (OSError, ValueError):
                pass


def main():
    global m, Match
    m = None
    _stop_event.clear()
    try:
        ping = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url + '/ping', timeout=3)
        if json.load(ping).get('app') == 'queyan-public-1':
            if '--quiet' not in sys.argv:
                webbrowser.open(url)
            return
    except Exception:
        pass
    guard = own_records()
    from core import Match
    restore()
    _install_signal_handlers()
    try:
        with HTTPServer(('127.0.0.1', port), Handler) as server:
            if '--quiet' not in sys.argv:
                webbrowser.open(url)
            print('ready', url, flush=True)
            server.timeout = 0.8
            until = time.monotonic() + 10800
            while not _stop_event.is_set():
                server.handle_request()
                store()
                if time.monotonic() > until and time.monotonic() - getattr(Handler, 'last', 0) > 7200:
                    break
    finally:
        shutdown()
        try:
            guard.close()
        except OSError:
            pass


if __name__ == '__main__':
    if '--quiet' not in sys.argv:
        sys.stdout = sys.stderr = open(folder.parent / 'runtime.log', 'a', encoding='utf-8', buffering=1)
    try:
        main()
    except Exception:
        traceback.print_exc()
        if '--quiet' not in sys.argv:
            import ctypes
            language = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 1023
            msg = {
                4: '启动失败，请检查 runtime.log 中的运行环境说明。',
                17: '起動に失敗しました。runtime.log を確認してください。',
            }.get(language, 'Startup failed. Check runtime.log for details.')
            ctypes.windll.user32.MessageBoxW(None, msg, '雀研' if language in (4, 17) else 'Queyan', 16)
        else:
            raise

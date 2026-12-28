"""Local PxR review cache and optional offline backfill."""
import atexit, ctypes, hashlib, json, math, os, subprocess, sys, threading, time, uuid
from pathlib import Path


def prepare(raw):
    seat = raw.get('seat', 0)
    lines = [json.dumps({'type': 'start_game', 'id': seat})]
    hands = []
    for event in raw['events']:
        e = event.copy()
        t = e['type']
        if t == 'start_game':
            continue
        if t == 'start_kyoku':
            hands.append(len(lines))
            e['tehais'] = [h if i == seat else ['?'] * 13 for i, h in enumerate(e['tehais'])]
        if t == 'tsumo' and e['actor'] != seat:
            e['pai'] = '?'
        e.pop('ura_markers', None)
        lines.append(json.dumps(e, separators=(',', ':')))
    last = 0
    rows = []
    for f in raw['frames']:
        v = f['view']
        hand_no = v['handNo']
        if not 0 <= hand_no < len(hands):
            raise ValueError('invalid hand index')
        end = hands[hand_no] + f['at'] - 1
        if not last < end <= len(lines):
            raise ValueError('invalid event index')
        drawn = v['cards'][-1] if v.get('drawn') and v.get('cards') else None
        rows.append((seat, lines[last:end], v['options'], drawn))
        last = end
    return rows


APP = Path(__file__).resolve().parent
VERSION = "pxr-7m-v1.2-api1.0.1-r1"
CONFIG = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'Queyan' / 'pxr-enabled'
NATIVE = CONFIG.parent / 'pxr-win-101'
PYTHON = NATIVE / 'env' / 'Scripts' / 'python.exe'
_LOG_MAX_BYTES = 2 * 1024 * 1024


def location(folder, raw):
    relevant = (
        raw.get('seat', 0),
        raw['events'],
        [(f['at'], f['view']['handNo'], f['view']['options']) for f in raw['frames']],
    )
    digest = hashlib.sha256(json.dumps(relevant, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return Path(folder) / VERSION / (digest + '.json')


def check(raw, scores):
    if not isinstance(scores, list) or len(scores) != len(raw['frames']):
        raise ValueError('wrong frame count')
    for f, d in zip(raw['frames'], scores):
        if (
            not isinstance(d, dict)
            or not d
            or not d.keys() <= f['view']['options'].keys()
            or any(not isinstance(p, (int, float)) or not math.isfinite(p) or not 0 <= p <= 1 for p in d.values())
            or abs(sum(d.values()) - 1) > 1e-5
        ):
            raise ValueError('invalid PxR result')
    return scores


class _WorkerGate:
    """Fair priority gate so interactive requests preempt background review/backfill."""

    def __init__(self):
        self._cond = threading.Condition()
        self._busy = False
        self._high_waiters = 0

    def acquire(self, priority='high'):
        with self._cond:
            if priority == 'high':
                self._high_waiters += 1
                try:
                    while self._busy:
                        self._cond.wait()
                    self._busy = True
                finally:
                    self._high_waiters -= 1
            else:
                while self._busy or self._high_waiters > 0:
                    self._cond.wait()
                self._busy = True

    def release(self):
        with self._cond:
            self._busy = False
            self._cond.notify_all()

    def is_busy(self):
        with self._cond:
            return self._busy


_gate = _WorkerGate()
_child_lock = threading.Lock()
_child = None
_shutdown_gen = 0
_fail_count = 0
_next_retry_at = 0.0
_last_error = ''
_job_handle = None


def _attach_job_object(proc):
    """Attach child process to a Windows Job Object with KILL_ON_JOB_CLOSE to prevent orphans."""
    global _job_handle
    if sys.platform != 'win32':
        return
    try:
        kernel32 = ctypes.windll.kernel32
        if _job_handle is None:
            class _BASIC_LIMIT(ctypes.Structure):
                _fields_ = [
                    ('PerProcessUserTimeLimit', ctypes.c_int64),
                    ('PerJobUserTimeLimit', ctypes.c_int64),
                    ('LimitFlags', ctypes.c_uint32),
                    ('MinimumWorkingSetSize', ctypes.c_size_t),
                    ('MaximumWorkingSetSize', ctypes.c_size_t),
                    ('ActiveProcessLimit', ctypes.c_uint32),
                    ('Affinity', ctypes.c_size_t),
                    ('PriorityClass', ctypes.c_uint32),
                    ('SchedulingClass', ctypes.c_uint32),
                ]

            class _IO_COUNTERS(ctypes.Structure):
                _fields_ = [(f'f{i}', ctypes.c_uint64) for i in range(6)]

            class _EXTENDED_LIMIT(ctypes.Structure):
                _fields_ = [
                    ('BasicLimitInformation', _BASIC_LIMIT),
                    ('IoInfo', _IO_COUNTERS),
                    ('ProcessMemoryLimit', ctypes.c_size_t),
                    ('JobMemoryLimit', ctypes.c_size_t),
                    ('PeakProcessMemoryUsed', ctypes.c_size_t),
                    ('PeakJobMemoryUsed', ctypes.c_size_t),
                ]

            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            kernel32.CreateJobObjectW.restype = ctypes.c_void_p
            kernel32.SetInformationJobObject.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32
            ]
            kernel32.SetInformationJobObject.restype = ctypes.c_int
            kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            kernel32.AssignProcessToJobObject.restype = ctypes.c_int

            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                return
            info = _EXTENDED_LIMIT()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                kernel32.CloseHandle(job)
                return
            _job_handle = job

        handle = getattr(proc, '_handle', None)
        if handle is not None:
            kernel32.AssignProcessToJobObject(_job_handle, ctypes.c_void_p(int(handle)))
    except Exception:
        pass


def _terminate_child(proc, graceful=False):
    if proc is None:
        return
    try:
        if proc.stdin and not proc.stdin.closed:
            try:
                proc.stdin.close()
            except OSError:
                pass
        if graceful and proc.poll() is None:
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except (OSError, subprocess.TimeoutExpired):
                    pass
    finally:
        for stream in (proc.stdin, proc.stdout):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


def shutdown():
    """Stop the persistent native PxR worker immediately without blocking on busy requests."""
    global _child, _shutdown_gen
    with _lock:
        _queue.clear()
    with _child_lock:
        _shutdown_gen += 1
        proc = _child
        _child = None
    _terminate_child(proc, graceful=not _gate.is_busy())


atexit.register(shutdown)


def _rotate_log(log_path):
    try:
        if log_path.is_file() and log_path.stat().st_size > _LOG_MAX_BYTES:
            old = log_path.with_suffix('.log.old')
            os.replace(log_path, old)
    except OSError:
        pass


def _read_log_tail(log_path, offset, limit=900):
    try:
        if not log_path.is_file():
            return ''
        with open(log_path, 'rb') as fh:
            size = fh.seek(0, os.SEEK_END)
            start = max(offset, size - limit) if offset <= size else max(0, size - limit)
            fh.seek(start)
            text = fh.read(limit).decode('utf8', 'replace').strip()
            return text
    except OSError:
        return ''


def _worker_env():
    env = os.environ.copy()
    threads = env.get('PXR_THREADS') or env.get('OMP_NUM_THREADS') or '2'
    try:
        t = str(max(1, min(4, int(threads))))
    except ValueError:
        t = '2'
    env['OMP_NUM_THREADS'] = t
    env['MKL_NUM_THREADS'] = t
    env['OPENBLAS_NUM_THREADS'] = '1'
    env['PYTHONUTF8'] = '1'
    return env


def _spawn_native():
    NATIVE.mkdir(parents=True, exist_ok=True)
    log_path = NATIVE / 'inference.log'
    _rotate_log(log_path)
    with open(log_path, 'ab') as log:
        proc = subprocess.Popen(
            [str(PYTHON), '-I', '-B', str(APP / 'pxr_worker.py'), str(NATIVE / 'pxr_7M_v1.2.pt')],
            cwd=APP,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            env=_worker_env(),
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    _attach_job_object(proc)
    return proc


def _kill_on_timeout(proc, flag):
    flag[0] = True
    try:
        proc.kill()
    except OSError:
        pass


def _host_shutting_down():
    serve_mod = sys.modules.get('serve')
    return bool(serve_mod is not None and getattr(serve_mod, '_shutdown_done', False))


def native_run(data, timeout=None, priority='high'):
    global _child, _fail_count, _next_retry_at, _last_error
    if timeout is None:
        timeout = 120 if priority == 'high' else 900
    log_path = NATIVE / 'inference.log'

    with _child_lock:
        my_gen = _shutdown_gen

    _gate.acquire(priority)
    try:
        with _child_lock:
            if my_gen != _shutdown_gen:
                raise RuntimeError('PxR stopped by shutdown')
            cur = _child
        now = time.monotonic()
        if (cur is None or cur.poll() is not None) and now < _next_retry_at:
            wait_s = max(0.1, _next_retry_at - now)
            detail = f': {_last_error}' if _last_error else ''
            raise RuntimeError(f'PxR worker cooling down ({wait_s:.1f}s){detail}')

        reused = cur is not None and cur.poll() is None
        for attempt in (0, 1):
            with _child_lock:
                if my_gen != _shutdown_gen:
                    raise RuntimeError('PxR stopped by shutdown')
                proc = _child
                need_spawn = proc is None or proc.poll() is not None
                if need_spawn:
                    _child = None
            if need_spawn:
                _terminate_child(proc, graceful=False)
                new_proc = _spawn_native()
                with _child_lock:
                    if my_gen != _shutdown_gen:
                        _terminate_child(new_proc, graceful=False)
                        raise RuntimeError('PxR stopped by shutdown')
                    _child = new_proc
                    proc = new_proc
                reused = False

            try:
                log_offset = log_path.stat().st_size if log_path.is_file() else 0
            except OSError:
                log_offset = 0

            timed_out = [False]
            deadline = threading.Timer(timeout, _kill_on_timeout, args=(proc, timed_out))
            deadline.daemon = True
            deadline.start()
            wrote = False
            try:
                proc.stdin.write(data)
                proc.stdin.flush()
                wrote = True
                reply = proc.stdout.readline()
            except OSError as exc:
                deadline.cancel()
                with _child_lock:
                    if _child is proc:
                        _child = None
                    cancelled = my_gen != _shutdown_gen
                _terminate_child(proc, graceful=False)
                if cancelled:
                    raise RuntimeError('PxR stopped by shutdown') from exc
                tail = _read_log_tail(log_path, log_offset)
                if reused and attempt == 0 and not wrote and not _host_shutting_down():
                    reused = False
                    continue
                _fail_count += 1
                _next_retry_at = time.monotonic() + min(60.0, 2.0 ** min(_fail_count, 6))
                _last_error = tail[-300:] if tail else str(exc)
                msg = f'PxR worker pipe error ({exc})'
                if tail:
                    msg += ': ' + tail[-600:]
                raise RuntimeError(msg) from exc
            finally:
                deadline.cancel()

            if not reply:
                with _child_lock:
                    if _child is proc:
                        _child = None
                    cancelled = my_gen != _shutdown_gen
                _terminate_child(proc, graceful=False)
                if cancelled:
                    raise RuntimeError('PxR stopped by shutdown')
                tail = _read_log_tail(log_path, log_offset)
                _fail_count += 1
                _next_retry_at = time.monotonic() + min(60.0, 2.0 ** min(_fail_count, 6))
                reason = f'PxR timed out after {timeout}s' if timed_out[0] else 'PxR stopped'
                _last_error = tail[-300:] if tail else reason
                msg = f'{reason}. See {log_path}'
                if tail:
                    msg += ' | ' + tail[-600:]
                raise RuntimeError(msg)

            try:
                parsed = json.loads(reply)
            except ValueError as exc:
                with _child_lock:
                    if _child is proc:
                        _child = None
                _terminate_child(proc, graceful=False)
                _fail_count += 1
                _next_retry_at = time.monotonic() + min(60.0, 2.0 ** min(_fail_count, 6))
                _last_error = 'malformed worker JSON'
                raise RuntimeError('PxR returned malformed JSON') from exc

            _fail_count = 0
            _next_retry_at = 0.0
            _last_error = ''
            if isinstance(parsed, dict) and 'error' in parsed:
                raise RuntimeError('PxR: ' + str(parsed['error']))
            return parsed
    finally:
        _gate.release()


def _is_native():
    try:
        return CONFIG.is_file() and CONFIG.read_text('utf8').strip() == 'native'
    except OSError:
        return False


def run_batch(games, priority='high', timeout=None):
    threads = _worker_env()['OMP_NUM_THREADS']
    cmd = [
        'wsl.exe', '--exec', 'bash', '-c',
        f'export OMP_NUM_THREADS={threads} OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS={threads}; '
        'D="$HOME/.local/share/queyan-pxr"; exec "$D/env/bin/python" -B pxr_worker.py "$D/pxr_7M_v1.2.pt"',
    ]
    data = json.dumps([prepare(g) for g in games], separators=(',', ':')).encode() + b'\n'
    if _is_native():
        result = native_run(data, timeout=timeout, priority=priority)
    else:
        _gate.acquire(priority)
        try:
            result = wsl_run(cmd, data, timeout=timeout or 900)
        finally:
            _gate.release()
    if len(result) != len(games):
        raise ValueError('wrong match count')
    return [check(g, d) for g, d in zip(games, result)]


def wsl_run(cmd, data, timeout=900):
    p = subprocess.run(
        cmd,
        cwd=APP,
        input=data,
        capture_output=True,
        timeout=timeout,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    if p.returncode:
        raise RuntimeError(p.stderr.decode('utf8', 'replace')[-1100:])
    parsed = json.loads(p.stdout)
    if isinstance(parsed, dict) and 'error' in parsed:
        raise RuntimeError('PxR: ' + str(parsed['error']))
    return parsed


def write(path, scores):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.' + uuid.uuid4().hex + '.tmp')
    payload = json.dumps(scores, allow_nan=False, separators=(',', ':'))
    try:
        with open(tmp, 'w', encoding='utf8') as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _split_hands(raw):
    """Split a match into independent per-hand mini-matches (bit-identical in PxR)."""
    events = raw['events']
    hands = []
    start = None
    for idx, ev in enumerate(events):
        t = ev.get('type')
        if t == 'start_kyoku':
            start = idx
        elif t == 'end_kyoku' and start is not None:
            hands.append(events[start:idx + 1])
            start = None
    if not hands:
        return None
    by_hand = {}
    for fi, f in enumerate(raw['frames']):
        hno = f['view']['handNo']
        if not 0 <= hno < len(hands):
            return None
        by_hand.setdefault(hno, []).append((fi, f))
    head = events[0] if events and events[0].get('type') == 'start_game' else {'type': 'start_game'}
    chunks = []
    for hno in sorted(by_hand):
        pairs = by_hand[hno]
        mini_frames = [dict(f, view=dict(f['view'], handNo=0)) for _, f in pairs]
        mini = dict(seat=raw.get('seat', 0), events=[head] + hands[hno], frames=mini_frames)
        chunks.append(([fi for fi, _ in pairs], mini))
    return chunks


class _ShutdownCancelled(Exception):
    pass


def _run_background_match(raw, gen):
    """Evaluate a full match at low priority; chunk hand-by-hand on native worker for responsiveness."""
    if not raw['frames']:
        return []
    if _is_native():
        chunks = _split_hands(raw)
        if chunks is not None and len(chunks) > 1:
            combined = [None] * len(raw['frames'])
            for indices, mini in chunks:
                with _child_lock:
                    if gen != _shutdown_gen or _host_shutting_down():
                        raise _ShutdownCancelled()
                part = run_batch([mini], priority='low', timeout=180)[0]
                for fi, row in zip(indices, part):
                    combined[fi] = row
            return check(raw, combined)
    with _child_lock:
        if gen != _shutdown_gen or _host_shutting_down():
            raise _ShutdownCancelled()
    return run_batch([raw], priority='low')[0]


def backfill(folder, dirs):
    jobs = {}
    for directory in dirs:
        for p in Path(directory).glob('????????????.json'):
            if not all(c in '0123456789abcdef' for c in p.stem) or p.is_symlink():
                continue
            try:
                g = json.loads(p.read_text('utf8'))
            except (OSError, ValueError) as exc:
                print('skip corrupt', p.name, exc, flush=True)
                continue
            if not g.get('results') or not g.get('events') or g['events'][-1].get('type') != 'end_game':
                continue
            path = location(folder, g)
            if path.exists():
                try:
                    check(g, json.loads(path.read_text('utf8')))
                    continue
                except (ValueError, TypeError, AttributeError, OSError):
                    pass
            jobs[path] = g
    print('pending', len(jobs), 'frames', sum(len(g['frames']) for g in jobs.values()), flush=True)

    def process(batch):
        try:
            scores = run_batch([g for _, g in batch], priority='low')
        except Exception as e:
            print('error', len(batch), str(e)[-650:], flush=True)
            if len(batch) == 1:
                raise
            m = len(batch) // 2
            process(batch[:m])
            process(batch[m:])
            return
        for (path, _), d in zip(batch, scores):
            write(path, d)
        print('saved', len(batch), sum(map(len, scores)), flush=True)

    items = list(jobs.items())
    for i in range(0, len(items), 32):
        process(items[i:i + 32])


# Optional review only. One background worker at a time, never starve interactive queries.
_lock = threading.Lock()
_queue = {}
# {path: (fail_count, retry_after_monotonic, last_error)}
_errors = {}
_MAX_BG_RETRIES = 3


def _work():
    while True:
        with _child_lock:
            gen = _shutdown_gen
        with _lock:
            if not _queue:
                return
            path = next(iter(_queue))
            raw = _queue[path]
        try:
            write(path, _run_background_match(raw, gen))
            with _lock:
                _errors.pop(path, None)
        except _ShutdownCancelled:
            return
        except Exception as exc:
            with _child_lock:
                if gen != _shutdown_gen or _host_shutting_down():
                    return
            err_text = str(exc)[-500:]
            with _lock:
                prev_n = _errors.get(path, (0, 0.0, ''))[0] + 1
                cooldown = float('inf') if prev_n >= _MAX_BG_RETRIES else 30.0 * (4 ** (prev_n - 1))
                _errors[path] = (prev_n, time.monotonic() + cooldown, err_text)
            print('PxR:', err_text, file=sys.stderr, flush=True)
        finally:
            with _lock:
                _queue.pop(path, None)
                if not _queue:
                    return


def cached_review(folder, raw):
    """Read already-cached PxR result from disk without enqueueing a background job."""
    path = location(folder, raw)
    if path.exists():
        try:
            return dict(state='ready', rows=check(raw, json.loads(path.read_text('utf8'))))
        except (ValueError, TypeError, AttributeError, OSError):
            pass
    return dict(state='off' if not CONFIG.is_file() else 'missing')


def review(folder, raw):
    path = location(folder, raw)
    if path.exists():
        try:
            return dict(state='ready', rows=check(raw, json.loads(path.read_text('utf8'))))
        except (ValueError, TypeError, AttributeError, OSError):
            pass
    if not CONFIG.is_file():
        return dict(state='off')
    now = time.monotonic()
    with _lock:
        err_info = _errors.get(path)
        if err_info is not None:
            fails, retry_at, _ = err_info
            if fails >= _MAX_BG_RETRIES or now < retry_at:
                return dict(state='error')
            # Cooldown expired: allow a fresh retry
            _errors.pop(path, None)
        if path not in _queue:
            start = not _queue
            _queue[path] = raw
            if start:
                threading.Thread(target=_work, daemon=True).start()
    return dict(state='pending')


if __name__ == '__main__':
    home = Path(os.environ.get('DOJO_SAVE', Path(os.environ['LOCALAPPDATA']) / 'Queyan' / 'records'))
    paths = list(map(Path, sys.argv[1:])) or [home]
    if not paths[0].is_dir():
        raise SystemExit('No records directory')
    try:
        backfill(paths[0], paths)
    finally:
        shutdown()

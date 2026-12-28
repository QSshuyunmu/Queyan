"""Single-owner game loop for the desktop application. Stdout is reserved for replies."""
import json
import os
import queue
import sys
import threading
import time
import traceback
from pathlib import Path

LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUPS = 2


class RotatingLogWriter:
    """Thread-safe UTF-8 log writer with size-capped file rotation."""

    encoding = 'utf-8'

    def __init__(self, path: Path, max_bytes: int = LOG_MAX_BYTES, backups: int = LOG_BACKUPS):
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.backups = backups
        self._lock = threading.Lock()
        self._fp = None
        self._size = 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._open_locked()

    def _rotate_locked(self):
        if self._fp is not None:
            try:
                self._fp.flush()
                self._fp.close()
            except OSError:
                pass
            self._fp = None
        for idx in range(self.backups, 0, -1):
            src = self.path if idx == 1 else self.path.with_name(f'{self.path.name}.{idx - 1}')
            dst = self.path.with_name(f'{self.path.name}.{idx}')
            if src.exists():
                try:
                    os.replace(src, dst)
                except OSError:
                    pass

    def _open_locked(self):
        try:
            if self.path.exists() and self.path.stat().st_size >= self.max_bytes:
                self._rotate_locked()
        except OSError:
            pass
        self._fp = open(self.path, 'a', encoding='utf-8', errors='replace', buffering=1)
        try:
            self._size = self.path.stat().st_size
        except OSError:
            self._size = 0

    def write(self, data):
        if not data:
            return 0
        text = data if isinstance(data, str) else str(data)
        encoded_len = len(text.encode('utf-8', errors='replace'))
        with self._lock:
            if self._fp is None:
                self._open_locked()
            if self._size > 0 and self._size + encoded_len >= self.max_bytes:
                self._rotate_locked()
                self._open_locked()
            try:
                self._fp.write(text)
                if '\n' in text:
                    self._fp.flush()
                self._size += encoded_len
            except OSError:
                pass
        return len(text)

    def flush(self):
        with self._lock:
            if self._fp is not None:
                try:
                    self._fp.flush()
                except OSError:
                    pass

    def isatty(self):
        return False

    def close(self):
        with self._lock:
            if self._fp is not None:
                try:
                    self._fp.flush()
                    self._fp.close()
                except OSError:
                    pass
                self._fp = None


def _default_log_path() -> Path:
    app_dir = Path(__file__).resolve().parent
    save_dir = Path(os.environ.get('DOJO_SAVE', str(Path(os.getenv('LOCALAPPDATA', str(app_dir))) / 'Queyan' / 'records')))
    return save_dir.parent / 'desktop.log'


def _stamp() -> str:
    return time.strftime('%Y-%m-%d %H:%M:%S')


def _shutdown_resources(serve, guard):
    shutdown_fn = getattr(serve, 'shutdown', None)
    if callable(shutdown_fn):
        try:
            shutdown_fn()
        except Exception:
            traceback.print_exc()
    else:
        try:
            serve.store()
        except Exception:
            traceback.print_exc()

        games = []
        if getattr(serve, 'm', None) is not None:
            games.append(serve.m)
        if getattr(serve, 'coach', None) is not None:
            games.append(serve.coach)
        games.extend(list(getattr(serve, 'pending', {}).values()))
        games.extend(list(getattr(serve, 'sparring', {}).values()))

        for g in games:
            if g is None:
                continue
            try:
                if hasattr(g, 'review_stop'):
                    g.review_stop.set()
                if getattr(g, 'coach', False) and hasattr(g, 'abandon'):
                    g.abandon()
                elif hasattr(g, 'abandon'):
                    g.abandon()
                elif hasattr(g, 'close'):
                    g.close()
            except Exception:
                traceback.print_exc()

        for lane_name in ('analysis_lane', 'coach_pxr_lane'):
            lane = getattr(serve, lane_name, None)
            if lane is not None:
                try:
                    lane.shutdown(wait=False, cancel_futures=True)
                except TypeError:
                    try:
                        lane.shutdown(wait=False)
                    except Exception:
                        pass
                except Exception:
                    pass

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

    if guard is not None:
        try:
            guard.close()
        except OSError:
            pass


def main():
    app_dir = str(Path(__file__).resolve().parent)
    if not sys.path or sys.path[0] != app_dir:
        sys.path.insert(0, app_dir)
    replies = sys.stdout.buffer
    orig_stderr = sys.stderr
    log = RotatingLogWriter(_default_log_path())
    sys.stdout = sys.stderr = log
    print(f'[{_stamp()}] Queyan desktop worker starting (pid={os.getpid()})', flush=True)

    serve = None
    guard = None
    try:
        import serve as _serve
        serve = _serve
        if (serve.folder.parent / 'desktop.log').resolve() != log.path.resolve():
            old_log = log
            log = RotatingLogWriter(serve.folder.parent / 'desktop.log')
            sys.stdout = sys.stderr = log
            old_log.close()

        guard = serve.own_records()
        from core import Match
        serve.Match = Match
        serve.m = None
        serve.restore()

        incoming = queue.Queue()

        def receive():
            try:
                for line in sys.stdin.buffer:
                    incoming.put(line)
            except OSError:
                pass
            finally:
                incoming.put(None)

        threading.Thread(target=receive, daemon=True).start()

        while True:
            try:
                line = incoming.get(timeout=0.8)
            except queue.Empty:
                try:
                    if serve.pending or (serve.m and serve.m.e.done() and not serve.donefile(serve.m).exists()):
                        serve.store()
                except Exception:
                    traceback.print_exc()
                continue
            if line is None:
                break
            try:
                msg = json.loads(line)
                if not isinstance(msg, list) or len(msg) != 3:
                    print(f'[{_stamp()}] Ignoring malformed IPC message', flush=True)
                    continue
                ticket, path, args = msg
                if not isinstance(path, str) or not isinstance(args, dict):
                    answer = [ticket, 400, {'error': '无效的请求参数'}]
                else:
                    try:
                        data = serve.api(path, args)
                        answer = [ticket, 200, data]
                    except ValueError as ex:
                        answer = [ticket, int(getattr(ex, 'status', 409)), {'error': str(ex)}]
                    except Exception:
                        traceback.print_exc()
                        answer = [ticket, 500, {'error': '牌局未能推进，刷新可重新读取已保存进度。'}]
            except Exception:
                traceback.print_exc()
                continue

            payload = json.dumps(answer, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8') + b'\n'
            try:
                replies.write(payload)
                replies.flush()
            except (BrokenPipeError, OSError):
                break
    except Exception as ex:
        traceback.print_exc()
        try:
            orig_stderr.write(f'{type(ex).__name__}: {ex}\n')
            orig_stderr.flush()
        except Exception:
            pass
        raise
    finally:
        if serve is not None:
            _shutdown_resources(serve, guard)
        print(f'[{_stamp()}] Queyan desktop worker stopped', flush=True)
        log.close()


if __name__ == '__main__':
    try:
        main()
    except BrokenPipeError:
        os._exit(0)
    except Exception:
        sys.exit(1)

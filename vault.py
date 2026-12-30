"""One complete, local Queyan hanchan per entry.

Provides crash-safe atomic JSON persistence, strict record ID validation,
resilient mtime/size-cached record indexing, and portable backup pack/unpack/restore.
No uploaded paths, executable payloads, or archive extraction.
"""
from pathlib import Path
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time

RECORD_ID_RE = re.compile(r'\A[0-9a-f]{12}\Z')
VALID_ORIGIN_FILTERS = frozenset(('all', 'queyan', 'external', 'tenhou', 'mjsoul', 'mjai'))
INDEX_SIDECAR_NAME = '.record_index.json'
INDEX_SIDECAR_SCHEMA = 1
_VALID_ENTRY_KEYS = frozenset((
    'ok', 'id', 'at', 'rank', 'points', 'seat', 'hands',
    'origin', 'rule', 'title', 'bots', 'frames', 'errors',
    'version', 'mtime_ns', 'size',
))
_CORRUPT_ENTRY_KEYS = frozenset(('ok', 'id', 'error', 'version', 'at', 'mtime_ns', 'size'))


def require(ok, reason='牌谱格式不符'):
    if not ok:
        raise ValueError(reason)


def is_valid_record_id(record_id):
    """Return True iff record_id is strictly a 12-char lowercase hex identifier."""
    return isinstance(record_id, str) and RECORD_ID_RE.fullmatch(record_id) is not None


def validate_record_id(record_id):
    """Validate record_id against path traversal and format rules."""
    if not is_valid_record_id(record_id):
        raise ValueError('无效的牌谱编号')
    return record_id


def safe_record_path(folder, record_id):
    """Return the validated `<folder>/<record_id>.json` Path, rejecting traversal or symlinks."""
    rid = validate_record_id(record_id)
    base = Path(folder).resolve()
    candidate = base / f'{rid}.json'
    if candidate.is_symlink():
        raise ValueError('无效的牌谱编号')
    try:
        resolved = candidate.resolve(strict=False)
    except OSError as exc:
        raise ValueError('无效的牌谱编号') from exc
    if resolved.parent != base or resolved.name != f'{rid}.json':
        raise ValueError('无效的牌谱编号')
    return candidate


def atomic_write_bytes(dest, data, sync=True):
    """Crash-safe atomic write: temp file in same directory -> flush (+ optional fsync) -> os.replace."""
    target = Path(dest)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='wb',
            dir=target.parent,
            prefix=f'.{target.name}.',
            suffix='.tmp',
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(data)
            handle.flush()
            if sync:
                os.fsync(handle.fileno())
        last_err = None
        for attempt in range(5):
            try:
                os.replace(tmp_path, target)
                tmp_path = None
                return target
            except PermissionError as exc:
                # Transient Windows file-handle contention (indexer/AV/reader)
                last_err = exc
                time.sleep(0.015 * (attempt + 1))
        raise last_err
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def atomic_write_json(dest, obj, sync=True):
    """Serialize JSON in memory first, then write atomically with optional fsync + os.replace."""
    payload = json.dumps(
        obj,
        ensure_ascii=False,
        separators=(',', ':'),
        allow_nan=False,
    ).encode('utf-8')
    return atomic_write_bytes(dest, payload, sync=sync)


def load_record_json(path):
    """Read a record JSON file safely, raising ValueError on corruption or non-object payloads."""
    try:
        raw = Path(path).read_text(encoding='utf-8')
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError('牌谱文件已损坏，无法读取') from exc
    if not isinstance(data, dict):
        raise ValueError('牌谱文件已损坏，无法读取')
    return data


def normalize_origin_filter(origin):
    """Normalize optional origin filter ('all' / None / 'queyan' / 'external' / exact origin)."""
    if origin is None or origin == '' or origin == 'all':
        return None
    if not isinstance(origin, str):
        raise ValueError('无效的来源筛选')
    cleaned = origin.strip().lower()
    if cleaned == 'all' or not cleaned:
        return None
    if cleaned not in VALID_ORIGIN_FILTERS:
        raise ValueError('无效的来源筛选')
    return cleaned


def matches_origin(entry_origin, origin_filter):
    """Check whether a record's origin matches a normalized origin filter."""
    if not origin_filter:
        return True
    actual = entry_origin or 'queyan'
    if origin_filter == 'queyan':
        return actual == 'queyan'
    if origin_filter == 'external':
        return actual != 'queyan'
    return actual == origin_filter


def _summarize_record_file(path, record_id, st):
    """Parse one record file into a lightweight cached metadata entry or corrupt marker."""
    version = f'{st.st_mtime_ns}-{st.st_size}'
    fallback_at = int(st.st_mtime)
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError('顶层结构不是 JSON 对象')
        if 'id' in data and data['id'] != record_id:
            raise ValueError('牌谱编号与文件名不一致')
        results = data.get('results')
        if not isinstance(results, list) or not results:
            raise ValueError('缺少局结算数据')
        end = results[-1]
        if not isinstance(end, dict):
            raise ValueError('终局结算格式错误')
        ranks = end.get('ranks')
        scores = end.get('scores')
        if not isinstance(ranks, list) or not ranks or not isinstance(scores, list) or not scores:
            raise ValueError('终局顺位或点数缺失')
        frames = data.get('frames', [])
        if not isinstance(frames, list):
            raise ValueError('决策帧格式错误')
        raw_at = data.get('at')
        at = raw_at if type(raw_at) is int else fallback_at
        raw_seat = data.get('seat', 0)
        seat = raw_seat if type(raw_seat) is int and raw_seat in range(4) else 0
        raw_origin = data.get('origin')
        origin = raw_origin if isinstance(raw_origin, str) and raw_origin else 'queyan'
        raw_rule = data.get('rule')
        rule = raw_rule if isinstance(raw_rule, str) and raw_rule else 'tenhou'
        raw_title = data.get('title')
        title = raw_title if isinstance(raw_title, str) else ''
        raw_bots = data.get('bots')
        bots = raw_bots if isinstance(raw_bots, str) else ''
        errors = data.get('errors')
        error_count = len(errors) if isinstance(errors, list) else 0
        return {
            'ok': True,
            'id': record_id,
            'at': at,
            'rank': ranks[0],
            'points': scores[0],
            'seat': seat,
            'hands': len(results),
            'origin': origin,
            'rule': rule,
            'title': title,
            'bots': bots,
            'frames': len(frames),
            'errors': error_count,
            'version': version,
            'mtime_ns': st.st_mtime_ns,
            'size': st.st_size,
        }
    except (OSError, UnicodeDecodeError, ValueError, KeyError, IndexError, TypeError) as exc:
        return {
            'ok': False,
            'id': record_id,
            'error': str(exc)[:160] or type(exc).__name__,
            'version': version,
            'at': fallback_at,
            'mtime_ns': st.st_mtime_ns,
            'size': st.st_size,
        }


class RecordIndex:
    """Thread-safe mtime/size-validated metadata cache for archived match JSON files.

    Persists cached per-record summaries in a hidden atomic sidecar (`.record_index.json`)
    inside each scanned records directory so cold startups skip re-parsing unchanged files,
    and isolates corrupted/truncated records instead of crashing listing or startup.
    """

    def __init__(self, persist=True):
        self._lock = threading.RLock()
        self._cache = {}  # (dir_key, record_id) -> (mtime_ns, size, entry_dict)
        self._loaded_dirs = set()  # dir_key values whose sidecar was already attempted
        self._persist = bool(persist)
        self.hits = 0
        self.misses = 0

    def _sidecar_path(self, dir_path):
        return Path(dir_path) / INDEX_SIDECAR_NAME

    @staticmethod
    def _is_valid_cached_entry(rid, entry):
        if not isinstance(entry, dict) or entry.get('id') != rid:
            return False
        ok = entry.get('ok')
        if ok is True:
            return _VALID_ENTRY_KEYS.issubset(entry.keys())
        if ok is False:
            return _CORRUPT_ENTRY_KEYS.issubset(entry.keys())
        return False

    def _ensure_sidecar_loaded(self, dir_path, dir_key):
        """Load persisted sidecar once per directory on cold start; ignore corruption silently."""
        if not self._persist:
            return False
        with self._lock:
            if dir_key in self._loaded_dirs:
                return False
            self._loaded_dirs.add(dir_key)
        sidecar = self._sidecar_path(dir_path)
        if not sidecar.is_file() or sidecar.is_symlink():
            return True  # needs initial write if records exist
        try:
            raw = json.loads(sidecar.read_text(encoding='utf-8'))
            if not isinstance(raw, dict) or raw.get('schema') != INDEX_SIDECAR_SCHEMA:
                return True
            entries = raw.get('entries')
            if not isinstance(entries, dict):
                return True
            loaded = {}
            for rid, packed in entries.items():
                if not is_valid_record_id(rid):
                    continue
                if not isinstance(packed, list) or len(packed) != 3:
                    continue
                mtime_ns, size, entry = packed
                if type(mtime_ns) is not int or type(size) is not int:
                    continue
                if not self._is_valid_cached_entry(rid, entry):
                    continue
                loaded[(dir_key, rid)] = (mtime_ns, size, entry)
            if loaded:
                with self._lock:
                    for k, v in loaded.items():
                        self._cache.setdefault(k, v)
            return False
        except (OSError, UnicodeDecodeError, ValueError, TypeError):
            return True

    def _save_sidecar(self, dir_path, dir_key):
        """Atomically persist cached entries for one directory; silently ignore unwritable dirs."""
        if not self._persist:
            return
        with self._lock:
            entries = {
                rid: [mtime_ns, size, entry]
                for (dk, rid), (mtime_ns, size, entry) in self._cache.items()
                if dk == dir_key
            }
        payload = {'schema': INDEX_SIDECAR_SCHEMA, 'entries': entries}
        try:
            atomic_write_json(self._sidecar_path(dir_path), payload)
        except OSError:
            pass

    def _entry_for(self, dir_key, record_id, path, st):
        sig = (st.st_mtime_ns, st.st_size)
        cache_key = (dir_key, record_id)
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached is not None and cached[0] == sig[0] and cached[1] == sig[1]:
                self.hits += 1
                return cached[2], False
        entry = _summarize_record_file(path, record_id, st)
        with self._lock:
            self.misses += 1
            self._cache[cache_key] = (sig[0], sig[1], entry)
        return entry, True

    def scan(self, paths, origin=None):
        """Scan (source, directory) pairs and return (valid_items, corrupted_items)."""
        origin_filter = normalize_origin_filter(origin)
        seen = set()
        items = []
        corrupted = []
        present_by_dir = {}
        dir_paths = {}
        dirty_dirs = set()

        for source, directory in paths:
            dir_path = Path(directory)
            if not dir_path.is_dir():
                continue
            dir_key = str(dir_path.resolve())
            dir_paths[dir_key] = dir_path
            needs_write = self._ensure_sidecar_loaded(dir_path, dir_key)
            present = present_by_dir.setdefault(dir_key, set())
            try:
                with os.scandir(dir_path) as it:
                    entries = list(it)
            except OSError:
                continue
            for de in entries:
                name = de.name
                if not name.endswith('.json') or len(name) != 17:
                    continue
                rid = name[:-5]
                if not is_valid_record_id(rid):
                    continue
                try:
                    if de.is_symlink() or not de.is_file(follow_symlinks=False):
                        continue
                    st = de.stat(follow_symlinks=False)
                except OSError:
                    continue
                present.add(rid)
                if rid in seen:
                    continue
                seen.add(rid)
                rec, missed = self._entry_for(dir_key, rid, Path(de.path), st)
                if missed:
                    dirty_dirs.add(dir_key)
                if rec['ok']:
                    if matches_origin(rec['origin'], origin_filter):
                        items.append({
                            'id': rec['id'],
                            'source': source,
                            'version': rec['version'],
                            'at': rec['at'],
                            'origin': rec['origin'],
                            'rule': rec['rule'],
                            'rank': rec['rank'],
                            'points': rec['points'],
                            'seat': rec['seat'],
                            'hands': rec['hands'],
                            'title': rec['title'],
                            'bots': rec['bots'],
                            'frames': rec['frames'],
                            'errors': rec['errors'],
                            'mtime_ns': rec['mtime_ns'],
                        })
                else:
                    corrupted.append({
                        'id': rec['id'],
                        'source': source,
                        'error': rec['error'],
                        'version': rec['version'],
                        'at': rec['at'],
                    })
            if needs_write and present:
                dirty_dirs.add(dir_key)

        if present_by_dir:
            with self._lock:
                stale = [
                    k for k in self._cache
                    if k[0] in present_by_dir and k[1] not in present_by_dir[k[0]]
                ]
                for k in stale:
                    self._cache.pop(k, None)
                    dirty_dirs.add(k[0])

        for dir_key in dirty_dirs:
            self._save_sidecar(dir_paths[dir_key], dir_key)

        return items, corrupted

    def detail(self, folder, record_id):
        """Return cached detail dict for a single record, or None if missing/invalid/corrupted."""
        try:
            path = safe_record_path(folder, record_id)
            st = path.stat()
            if not path.is_file() or path.is_symlink():
                return None
        except (ValueError, OSError):
            return None
        dir_path = Path(folder)
        dir_key = str(dir_path.resolve())
        self._ensure_sidecar_loaded(dir_path, dir_key)
        rec, _ = self._entry_for(dir_key, record_id, path, st)
        if not rec['ok']:
            return None
        return {
            'at': rec['at'],
            'rank': rec['rank'],
            'points': rec['points'],
            'seat': rec['seat'],
            'hands': rec['hands'],
            'origin': rec['origin'],
            'rule': rec['rule'],
            'title': rec['title'],
            'bots': rec['bots'],
            'frames': rec['frames'],
            'errors': rec['errors'],
        }

    def invalidate(self, folder=None, record_id=None):
        """Drop cached entries globally, for one folder, or for one record."""
        with self._lock:
            if folder is None and record_id is None:
                self._cache.clear()
                self._loaded_dirs.clear()
                return
            dir_key = str(Path(folder).resolve()) if folder is not None else None
            if record_id is None and dir_key is not None:
                self._loaded_dirs.discard(dir_key)
            stale = [
                k for k in self._cache
                if (dir_key is None or k[0] == dir_key)
                and (record_id is None or k[1] == record_id)
            ]
            for k in stale:
                self._cache.pop(k, None)


def checked(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            require(k not in ('__proto__', 'prototype', 'constructor'))
            checked(k)
            checked(v)
    elif isinstance(obj, list):
        for a in obj:
            checked(a)
    elif isinstance(obj, str):
        require(len(obj) < 1500 and not any(c in obj for c in '<>"&\x00'))
    elif isinstance(obj, (float, int)):
        require(math.isfinite(obj) and abs(obj) < 10**13)
    else:
        require(obj is None)


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':'))


def pack(data):
    text = canonical(data)
    return dict(payload=text, sha256=hashlib.sha256(text.encode()).hexdigest())


def unpack(q):
    require(isinstance(q, dict))
    if 'payload' in q:
        text = q['payload']
        require(
            isinstance(text, str) and hashlib.sha256(text.encode()).hexdigest() == q.get('sha256'),
            '牌谱校验失败',
        )
        d = json.loads(text)
    else:
        require('game' in q)
        d = q['game']
    require(isinstance(d, dict))
    r = {
        k: d[k]
        for k in ('id', 'seat', 'decks', 'events', 'results', 'frames', 'errors', 'at', 'origin', 'rule', 'title', 'bots')
        if k in d
    }
    require(isinstance(r.get('frames'), list))
    for f in r['frames']:
        require(isinstance(f, dict))
        for field in ('line', 'peek'):
            f.pop(field, None)
    checked(r)
    require(is_valid_record_id(r.get('id')))
    require(type(r.get('at', 0)) is int)
    for key, bound in [('events', 50000), ('frames', 5000), ('results', 160)]:
        require(isinstance(r.get(key), list) and 0 < len(r[key]) <= bound)
    require(type(r.get('seat', 0)) is int and r.get('seat', 0) in range(4))
    require(r.get('rule', 'tenhou') in ('tenhou', 'mjsoul'))
    return r


def validate(r):
    from handlab import sections, build_wall, replay, fmtRound, tile
    ev = r['events']
    hands = sections(ev)
    seat = r.get('seat', 0)
    require(
        ev[0]['type'] == 'start_game'
        and ev[-1]['type'] == 'end_game'
        and len(hands) == len(r['results'])
        and sum(map(len, hands)) == len(ev) - 2,
        '牌谱缺少局或终局事件',
    )
    tiles = {tile(i) for i in range(136)}

    def rot(x):
        return x[seat:] + x[:seat]

    for j, h in enumerate(hands):
        a = h[0]
        res = r['results'][j]
        require(a['oya'] in range(4) and a['bakaze'] in 'ESWN' and a['kyoku'] in range(1, 5))
        require(all(type(a[k]) is int and 0 <= a[k] < 200 for k in ('honba', 'kyotaku')))
        require(len(a['tehais']) == 4 and all(len(xs) == 13 and set(xs) <= tiles for xs in a['tehais']))
        require(len(a['scores']) == 4 and all(type(x) is int and abs(x) <= 1000000 for x in a['scores']))
        require(res['round'] == fmtRound(a) and res['before'] == rot(a['scores']) and sorted(res['ranks']) == [1, 2, 3, 4])
        require(len(h) < 500 and h[-2]['type'] in ('hora', 'ryukyoku'))
        for x in h:
            for k in ('actor', 'target'):
                if k in x:
                    require(x[k] in range(4))
        d, _ = build_wall(h, r.get('decks', {}).get(str(j)))
        require(all(type(x) is int for x in d))
        e, _ = replay(h, d, rule=r.get('rule', 'tenhou'))
        terms = [x for x in h if x['type'] in ('hora', 'ryukyoku')]
        require(len(terms) == len(res['events']) and e.done())
        for i, x in enumerate(terms):
            require(rot(x['deltas']) == res['events'][i]['deltas'])
        require(len(res['scores']) == 4 and all(type(x) is int for x in res['scores']))
        if j + 1 < len(hands):
            require(res['scores'] == rot(hands[j + 1][0]['scores']), '局间分数不连续')
    for f in r['frames']:
        v = f['view']
        j = v['handNo']
        require(0 <= j < len(hands) and 2 <= f['at'] <= len(hands[j]) and f['chosen'] in v['options'])
        require(len(v['cards']) <= 14 and set(v['cards']) <= tiles)
        for k in ('scores', 'sizes', 'rivers', 'melds', 'reach'):
            require(len(v[k]) == 4)
        for key in v['options']:
            require(re.fullmatch('[a-zA-Z0-9_,:]+', key))
    return r


def restore(q, folder, archived, live, atomic=None):
    writer = atomic or atomic_write_json
    try:
        r = unpack(q)
        i = validate_record_id(r['id'])
        require(i not in live, '仍在对局或分析中')
        try:
            f = archived(i)
        except ValueError:
            f = None
        healed = False
        if f is not None:
            try:
                old = load_record_json(f)
            except ValueError:
                old = None
                healed = True
            if old is not None:
                require(
                    old.get('events') == r['events'] and old.get('seat', 0) == r.get('seat', 0),
                    '同编号但内容不同，已保留本地记录',
                )
                return dict(id=i, status='duplicate')
        validate(r)
        dest = safe_record_path(folder, i)
        if not healed:
            require(not dest.exists())
        writer(dest, r)
        return dict(id=i, status='added')
    except Exception as exc:
        if type(exc) is ValueError and str(exc) in [
            '牌谱校验失败',
            '同编号但内容不同，已保留本地记录',
            '局间分数不连续',
            '仍在对局或分析中',
        ]:
            raise
        raise ValueError('内容不完整或与雀研格式不兼容，未替换记录') from exc

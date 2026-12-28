"""Local immutable review edits. Store concurrent versions of a note, never silently discard them."""
import json, os, re, threading, time, uuid
from pathlib import Path

ID = re.compile(r'[0-9a-f]{12}-[0-9]{1,6}')
_TOKEN_RE = re.compile(r'[0-9a-f]{32}')
_LOCK = threading.Lock()
_CACHE_MAX_FOLDERS = 16
# {str(study_dir): {filename: (mtime_ns, size, packet)}}
_PACKET_CACHE = {}


def valid(ch):
    if not isinstance(ch, dict):
        return False
    for k, v in ch.items():
        if not isinstance(k, str):
            return False
        kind, sep, rest = k.partition(':')
        if sep != ':' or kind not in ('star', 'todo', 'notes', 'mark') or not ID.fullmatch(rest):
            return False
        if kind == 'notes':
            if not isinstance(v, str) or len(v) > 160000:
                return False
        elif type(v) is not bool:
            return False
    return True


def _load_entries(study_dir):
    cache_key = str(study_dir.resolve())
    cached = _PACKET_CACHE.get(cache_key)
    if cached is None:
        if len(_PACKET_CACHE) >= _CACHE_MAX_FOLDERS:
            _PACKET_CACHE.pop(next(iter(_PACKET_CACHE)))
        cached = {}
        _PACKET_CACHE[cache_key] = cached

    live_names = set()
    entries = {}
    for f in study_dir.glob('*.json'):
        if f.is_symlink():
            continue
        name = f.name
        live_names.add(name)
        try:
            st = f.stat()
        except OSError:
            continue
        sig = (st.st_mtime_ns, st.st_size)
        prev = cached.get(name)
        if prev is not None and prev[0] == sig[0] and prev[1] == sig[1]:
            packet = prev[2]
        else:
            try:
                packet = json.loads(f.read_text('utf8'))
                if not isinstance(packet, dict):
                    continue
                changes = packet.get('changes')
                parents = packet.get('parents')
                clock = packet.get('clock')
                if not valid(changes) or not isinstance(parents, dict) or type(clock) is not int:
                    continue
            except (OSError, ValueError, TypeError):
                continue
            cached[name] = (sig[0], sig[1], packet)

        stem = f.stem
        clock = packet['clock']
        parents = packet['parents']
        for k, v in packet['changes'].items():
            raw_ps = parents.get(k, [])
            ps = [p for p in raw_ps if isinstance(p, str)] if isinstance(raw_ps, list) else []
            entries.setdefault(k, []).append((clock, stem, v, ps))

    # Evict removed files from cache
    for stale in list(cached):
        if stale not in live_names:
            cached.pop(stale, None)
    return entries


def _materialize(entries):
    data = {}
    versions = {}
    for k, values in entries.items():
        dead = {p for _, _, _, ps in values for p in ps}
        tips = sorted(a for a in values if a[1] not in dead)
        if not tips:
            continue
        versions[k] = [a[1] for a in tips]
        if k.startswith('notes:'):
            data[k] = '\n\n—— 另一端的笔记 ——\n\n'.join(dict.fromkeys(a[2] for a in tips if a[2]))
        else:
            data[k] = tips[-1][2]
    return data, versions


def _atomic_write_json(target, payload):
    tmp = target.parent / f'.{target.stem}.{uuid.uuid4().hex[:8]}.tmp'
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    try:
        with open(tmp, 'w', encoding='utf8') as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def commit(folder, q):
    if not isinstance(q, dict):
        raise ValueError('标记格式错误')
    changes = q.get('changes', {})
    if changes is None:
        changes = {}
    if not valid(changes):
        raise ValueError('标记格式错误')
    token = q.get('token', '')
    if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        raise ValueError('无效标识')
    base = q.get('base')
    if base is None:
        base = {}
    if not isinstance(base, dict):
        raise ValueError('版本格式错误')

    study_dir = Path(folder) / 'study'
    study_dir.mkdir(parents=True, exist_ok=True)

    with _LOCK:
        entries = _load_entries(study_dir)
        data, versions = _materialize(entries)
        changed = {}
        for k, v in changes.items():
            default = '' if k.startswith('notes:') else False
            prior = base.get(k, [])
            if not isinstance(prior, list) or not all(isinstance(p, str) for p in prior):
                raise ValueError('版本格式错误')
            resolving = len(versions.get(k, [])) > 1 and set(versions.get(k, [])).issubset(set(prior))
            if data.get(k, default) != v or resolving:
                changed[k] = v

        target = study_dir / (token + '.json')
        if changed and not target.exists():
            parents = {}
            for k in changed:
                prior = base.get(k, [])
                if not isinstance(prior, list) or not all(isinstance(p, str) for p in prior):
                    raise ValueError('版本格式错误')
                live_tips = set(versions.get(k, []))
                parents[k] = [p for p in prior if p in live_tips]
            packet = dict(changes=changed, parents=parents, clock=time.time_ns())
            _atomic_write_json(target, packet)
            # Re-read via cache (only parses the newly added file) and return merged state.
            entries = _load_entries(study_dir)
            data, versions = _materialize(entries)
        return dict(data=data, versions=versions)

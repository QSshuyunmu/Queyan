"""One-hand playback and forks. Only archived hands and public end-of-hand details leave this module."""
import copy, hashlib, json, random, threading
from collections import Counter, OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from riichienv import HandEvaluator, Meld, MeldType
from core import ActionType, GameRule, GameType, Match, Reader, RiichiEnv, fmtRound, key, legal, tableNames, tile, visible


class _LRUCache:
    """Thread-safe bounded LRU cache."""

    def __init__(self, maxsize=256):
        self.maxsize = maxsize
        self._lock = threading.Lock()
        self._data = OrderedDict()

    def get(self, k):
        with self._lock:
            val = self._data.get(k)
            if val is not None:
                self._data.move_to_end(k)
            return val

    def set(self, k, val):
        with self._lock:
            self._data[k] = val
            self._data.move_to_end(k)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def clear(self):
        with self._lock:
            self._data.clear()

    def __len__(self):
        with self._lock:
            return len(self._data)


_ENRICH_CACHE = _LRUCache(256)
_TIMELINE_CACHE = _LRUCache(64)
_CALL_CACHE = _LRUCache(256)
_CALL_CACHE_LOCK = threading.Lock()
_call_pool = ThreadPoolExecutor(max_workers=3)

_TILE_RANK = {tile(j): j for j in reversed(range(136))}
_VALID_TILES = frozenset(_TILE_RANK)
_TILE34 = {}
for _idx in range(136):
    _TILE34[tile(_idx)] = _idx // 4
_TERMINAL_HONOR_34 = (0, 8, 9, 17, 18, 26, 27, 28, 29, 30, 31, 32, 33)


def clear_caches():
    """Clear bounded HandLab LRU caches (for tests or memory reclamation)."""
    _ENRICH_CACHE.clear()
    _TIMELINE_CACHE.clear()
    with _CALL_CACHE_LOCK:
        _CALL_CACHE.clear()


def _fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _norm_rule(rule):
    if rule is None:
        return 'tenhou'
    if not isinstance(rule, str):
        raise ValueError('无效的规则名称')
    r = rule.strip().lower()
    if r in ('mjsoul', 'majsoul'):
        return 'mjsoul'
    if r in ('tenhou', ''):
        return 'tenhou'
    raise ValueError(f'不支持的规则: {rule}')


def base(x):
    return x.rstrip('r')


def sections(events):
    out = []
    start = None
    for k, a in enumerate(events):
        t = a.get('type') if isinstance(a, dict) else None
        if t == 'start_kyoku':
            start = k
        elif t == 'end_kyoku' and start is not None:
            out.append(events[start:k + 1])
            start = None
    return out


def pop_order(hands, oya):
    if len(hands) != 4 or any(len(h) != 13 for h in hands):
        raise ValueError('起手牌数非法')
    return [v for a, b in [(0, 4), (4, 8), (8, 12), (12, 13)] for i in range(4) for v in hands[(oya + i) % 4][a:b]]


def masked_wall(events):
    if not events or events[0].get('type') != 'start_kyoku':
        raise ValueError('缺少开局事件')
    h = events[0]
    w = pop_order(h['tehais'], h['oya']) + [None] * 84
    w[131] = h['dora_marker']
    live = 52
    rin = 135
    marker = 129
    replacement = False
    for a in events:
        t = a['type']
        if t in ('ankan', 'daiminkan', 'kakan'):
            replacement = True
        if t == 'tsumo':
            if replacement:
                if rin < 132:
                    raise ValueError('岭上摸牌越界')
                w[rin] = a['pai']
                rin -= 1
                replacement = False
            else:
                if live >= 122:
                    raise ValueError('摸牌超出活牌山长度')
                w[live] = a['pai']
                live += 1
        if t == 'dora':
            if marker < 123:
                raise ValueError('杠宝牌数量越界')
            w[marker] = a['dora_marker']
            marker -= 2
        if t == 'hora':
            for j, k in enumerate(a.get('ura_markers', [])[:5]):
                w[130 - j * 2] = k
    return w


def build_wall(events, complete=None):
    known = masked_wall(events)
    if complete is not None:
        if len(complete) != 136 or sorted(complete) != list(range(136)) or any(k and k != tile(complete[j]) for j, k in enumerate(known)):
            raise ValueError('完整牌山与记录不一致')
        return complete, [tile(i) for i in complete]
    pool = defaultdict(list)
    for i in range(136):
        pool[tile(i)].append(i)
    deck = []
    for k in known:
        if k:
            if not pool[k]:
                raise ValueError(f'牌山中牌数非法: {k}')
            deck.append(pool[k].pop())
        else:
            deck.append(None)
    spare = [i for rest in pool.values() for i in rest]
    random.Random(json.dumps(known)).shuffle(spare)
    return [spare.pop() if i is None else i for i in deck], known


def single(h, deck, rule='tenhou'):
    r = GameRule.default_mjsoul() if _norm_rule(rule) == 'mjsoul' else GameRule.default_tenhou()
    e = RiichiEnv(game_mode=GameType.YON_IKKYOKU, rule=r, seed=1)
    e.reset(
        oya=h['oya'],
        wall=deck,
        round_wind='ESWN'.index(h['bakaze']),
        scores=h['scores'],
        honba=h['honba'],
        kyotaku=h['kyotaku'],
    )
    return e


def _next_action_event(events, start):
    for idx in range(start, len(events)):
        ev = events[idx]
        if ev['type'] not in ('dora', 'reach_accepted'):
            return idx, ev
    return -1, None


def act(e, events, n):
    seek_idx, seek = _next_action_event(events, n - 1)
    if seek is None:
        raise ValueError('缺少后续事件')
    winners = []
    if seek['type'] == 'hora':
        for v in events[seek_idx:]:
            if v['type'] == 'end_kyoku':
                break
            if v['type'] == 'hora':
                winners.append(v['actor'])
    chosen = {}
    batch = {}
    later = {}
    for i in e.active_players:
        opts = legal(e, i)
        if i in winners or (seek.get('reason') in ('sanchaho', 'three_rons') and 'hora' in opts):
            k = 'hora'
        elif seek['type'] == 'reach' and i == seek.get('actor'):
            if seek_idx + 1 >= len(events) or events[seek_idx + 1].get('type') != 'dahai':
                raise ValueError('立直后缺少宣言切牌')
            k = key(dict(events[seek_idx + 1], type='reach_dahai'))
            if k not in opts:
                alt = k[:-1] + ('0' if k.endswith('1') else '1')
                if alt in opts:
                    k = alt
        elif seek['type'] == 'ryukyoku' and seek.get('reason') in ('kyuushu', 'kyushu_kyuhai') and seek.get('actor', i) == i and 'ryukyoku' in opts:
            k = 'ryukyoku'
        elif seek.get('actor') == i and seek['type'] not in ('tsumo', 'hora'):
            k = key(seek)
            if k not in opts and seek['type'] in ('dahai', 'reach_dahai'):
                alt = k[:-1] + ('0' if k.endswith('1') else '1')
                if alt in opts:
                    k = alt
        elif 'none' in opts:
            k = 'none'
        elif len(opts) == 1:
            k = next(iter(opts))
        else:
            raise ValueError('无匹配动作 ' + str((i, n, seek, list(opts))))
        chosen[i] = k
        if k not in opts:
            raise ValueError('非法回放 ' + str((n, k, list(opts))))
        steps = opts[k][1]
        batch[i] = steps[0]
        if len(steps) == 2:
            later[i] = steps[1]
    return [batch, later] if later else [batch]


def replay(events, deck, at=None, audit=None, rule='tenhou'):
    e = single(events[0], deck, rule=rule)
    acts = []
    n = len(e.mjai_log)
    while not e.done() and (at is None or n < at):
        if audit:
            audit(e, n)
        for batch in act(e, events, n):
            e.step(batch)
            acts.append(batch)
        after = len(e.mjai_log)
        if after <= n:
            raise ValueError('回放未能推进')
        n = after
    if at is not None and n != at:
        raise ValueError('决策帧不匹配')
    seen = e.mjai_log[1:at]
    for idx, (a, b) in enumerate(zip(seen, events)):
        if a['type'] == 'end_kyoku':
            break
        if a['type'] in ('hora', 'ryukyoku') and at is None:
            break
        if a != b:
            if a['type'] == b['type'] == 'start_kyoku' and [sorted(x) for x in a['tehais']] == [sorted(x) for x in b['tehais']] and all(a.get(k) == v for k, v in b.items() if k != 'tehais'):
                continue
            raise ValueError('回放前缀不符 ' + str((idx, a, b))[:250])
    return e, acts


def waits(e):
    return [[tile(k * 4 + 1) for k in HandEvaluator(e.hands[i], e.melds[i]).get_waits()] if len(e.hands[i]) % 3 == 1 else [] for i in range(4)]


def public_end(s, hist, seat, e=None):
    h = hist[1]
    rel = lambda i: (i - seat) % 4
    to_abs = lambda i: (i + seat) % 4
    marked = [rel(a['actor']) for a in hist if a['type'] == 'reach_accepted']
    dora = [h['dora_marker']] + [a['dora_marker'] for a in hist if a['type'] == 'dora']
    s.update(dealer=rel(h['oya']), startSticks=h['kyotaku'], deposits=marked, dora=dora)
    _, melds, _ = visible(hist)
    cards = [list(hh) for hh in h['tehais']]
    last = None
    for a in hist[2:]:
        t = a['type']
        i = a.get('actor')
        if t == 'tsumo':
            cards[i].append(a['pai'])
            last = a['pai']
        if t == 'dahai':
            cards[i].remove(a['pai'])
            last = a['pai']
        if t in ('chi', 'pon', 'ankan', 'daiminkan'):
            for v in a['consumed']:
                cards[i].remove(v)
            last = a.get('pai') or (a['consumed'][0] if a.get('consumed') else last)
        if t == 'kakan':
            cards[i].remove(a['pai'])
            last = a['pai']

    def exposed(i, ts=False):
        hand = cards[i].copy()
        if ts and last in hand:
            hand.remove(last)
        return dict(hand=sorted(hand, key=_TILE_RANK.get), melds=[dict(m, actor=rel(i), target=rel(m.get('target', i))) for m in melds[i]])

    for v in s['events']:
        if v['type'] == 'hora':
            i = to_abs(v['actor'])
            ts = v['actor'] == v['target']
            v.update(exposed(i, ts), pai=last)
            if e is not None and i in e.win_results:
                w = e.win_results[i]
                v.update(han=w.han, fu=w.fu, yaku=[k.name for k in w.yaku_list()], yakuman=w.yakuman, pao=rel(w.pao_payer) if w.pao_payer is not None else None)
            if v['actor'] not in marked:
                v['ura_markers'] = []
        elif v.get('reason') == 'nagashimangan':
            called = {a.get('target') for a in hist if a['type'] in ('chi', 'pon', 'daiminkan')}
            v['winners'] = []
            for k in range(4):
                drops = [x['pai'] for x in hist if x['type'] == 'dahai' and x['actor'] == k]
                if drops and k not in called and all(len(x) == 1 or x[0] in '19' for x in drops):
                    v['winners'].append(rel(k))
        elif v.get('reason') == 'exhaustive_draw' and e is not None:
            rows = waits(e)
            v['ready'] = [dict(actor=rel(i), waits=row, **exposed(i)) for i, row in enumerate(rows) if row]
    return s


def frameinfo(events, frames, known, seat):
    h = events[0]
    hands = [a.copy() for a in h['tehais']]
    pos = 1
    normal = 0
    rin = 0
    replacement = False
    for f in frames:
        target_pos = f['at'] - 1
        if target_pos < pos or target_pos > len(events):
            raise ValueError('决策帧索引越界')
        while pos < target_pos:
            a = events[pos]
            i = a.get('actor')
            t = a['type']
            if t == 'tsumo':
                hands[i].append(a['pai'])
                if replacement:
                    rin += 1
                    replacement = False
                else:
                    normal += 1
            if t in ('dahai', 'kakan'):
                hands[i].remove(a['pai'])
            if t in ('chi', 'pon', 'daiminkan', 'ankan'):
                for v in a['consumed']:
                    hands[i].remove(v)
            if t in ('ankan', 'daiminkan', 'kakan'):
                replacement = True
            pos += 1
        rotated = [sorted(hands[(j + seat) % 4], key=_TILE_RANK.get) for j in range(4)]
        if list(map(len, rotated)) != f['view']['sizes'] or sorted(rotated[0]) != sorted(f['view']['cards']):
            raise ValueError('手牌状态与牌谱帧不匹配')
        if f['view']['left'] != 70 - normal - rin:
            raise ValueError('剩余牌数与牌谱帧不匹配')
        f['peek'] = dict(hands=rotated, draw=normal, rin=rin)


def enrich(raw):
    seat = raw.get('seat', 0)
    rule = _norm_rule(raw.get('rule', 'tenhou'))
    raw['mountains'] = []
    decks = raw.get('decks') or {}
    for j, h in enumerate(sections(raw['events'])):
        try:
            hand_frames = [f for f in raw['frames'] if f['view']['handNo'] == j]
            result = raw['results'][j]
            need_end = 'deposits' not in result or any(
                (v['type'] == 'hora' and 'pao' not in v) or (v.get('reason') == 'nagashimangan' and 'winners' not in v)
                for v in result['events']
            )
            cache_key = _fingerprint((
                h, seat, rule, decks.get(str(j)),
                [(f['at'], f.get('chosen'), f.get('skip'), list(f['view']['options'])) for f in hand_frames],
                result if need_end else None,
            ))
            cached = _ENRICH_CACHE.get(cache_key)
            if cached is not None:
                raw['mountains'].append(list(cached['known']))
                for f, snap in zip(hand_frames, cached['frames']):
                    f['peek'] = copy.deepcopy(snap['peek'])
                    if 'blocked' in snap:
                        f['blocked'] = copy.deepcopy(snap['blocked'])
                    if 'waitInfo' in snap:
                        f['waitInfo'] = copy.deepcopy(snap['waitInfo'])
                if need_end and cached['end'] is not None:
                    result.clear()
                    result.update(copy.deepcopy(cached['end']))
                continue

            deck, known = build_wall(h, decks.get(str(j)))
            raw['mountains'].append(known)
            frameinfo(h, hand_frames, known, seat)
            for f in hand_frames:
                if f.get('skip'):
                    f['blocked'] = blocked(h[f['at'] - 1:], seat, f['chosen'])
            rows = {f['at']: f for f in hand_frames}
            audit = WaitAudit(h, seat, rows)
            e, _ = replay(h, deck, audit=audit, rule=rule)
            end_snap = None
            if need_end:
                public_end(result, [{'type': 'start_game'}] + h, seat, e)
                end_snap = copy.deepcopy(result)

            frame_snaps = []
            for f in hand_frames:
                item = {'peek': copy.deepcopy(f['peek'])}
                if 'blocked' in f:
                    item['blocked'] = copy.deepcopy(f['blocked'])
                if 'waitInfo' in f:
                    item['waitInfo'] = copy.deepcopy(f['waitInfo'])
                frame_snaps.append(item)
            _ENRICH_CACHE.set(cache_key, dict(known=list(known), frames=frame_snaps, end=end_snap))
        except Exception as exc:
            if len(raw['mountains']) == j:
                raw['mountains'].append([])
            print('replay detail', raw.get('id'), j, repr(exc), flush=True)
    return raw


def position(raw, idx):
    if isinstance(idx, bool) or not isinstance(idx, int) or not 0 <= idx < len(raw['frames']):
        raise ValueError('无此决策')
    frame = raw['frames'][idx]
    v = frame['view']
    j = v['handNo']
    hands = sections(raw['events'])
    if not isinstance(j, int) or not 0 <= j < len(hands):
        raise ValueError('无此小局')
    h = hands[j]
    seat = raw.get('seat', 0)
    rule = _norm_rule(raw.get('rule', 'tenhou'))
    deck, known = build_wall(h, (raw.get('decks') or {}).get(str(j)))
    e, acts = replay(h, deck, frame['at'], rule=rule)
    if seat not in e.active_players or set(legal(e, seat)) != set(v['options']) or sorted(map(tile, e.hands[seat])) != sorted(v['cards']):
        raise ValueError('局面未对齐，禁止从这里分支')
    return e, acts, deck, seat, None not in known


def _call_rank(events, seat, b, options):
    from core import masked
    if len(options) == 1:
        sole = next(iter(options))
        if sole.startswith('dahai:'):
            return [dict(pai=sole.split(':')[1], p=1.0)]
        return []
    r = Reader(seat, b)
    try:
        out = r.s.feed(masked(events, seat))
        rows = [dict(pai=x['mjai']['pai'], p=float(x['prob'])) for x in out['top_k'] if x['mjai']['type'] == 'dahai' and key(x['mjai']) in options]
        total = sum(x['p'] for x in rows)
        if total > 0:
            rows = [dict(pai=x['pai'], p=x['p'] / total) for x in rows]
        return rows
    finally:
        r.close()


def _rel_options(opts, seat):
    out = {}
    for o, (ev, _) in opts.items():
        d = dict(ev)
        for fld in ('actor', 'target'):
            if fld in d and isinstance(d[fld], int):
                d[fld] = (d[fld] - seat) % 4
        out[o] = d
    return out


def follow_calls(raw, idx, tracks='ABC', folder=None):
    if not isinstance(tracks, str) or not tracks or any(x not in 'ABCP' for x in tracks):
        raise ValueError('无效的模型列表')
    tracks = ''.join(b for b in 'ABCP' if b in tracks)
    e, _, _, seat, _ = position(raw, idx)
    f = raw['frames'][idx]
    rule = _norm_rule(raw.get('rule', 'tenhou'))
    cache_key = _fingerprint((e.mjai_log, seat, rule))
    with _CALL_CACHE_LOCK:
        cached_calls = _CALL_CACHE.get(cache_key)
        cached_map = copy.deepcopy(cached_calls) if cached_calls is not None else {}

    pending = {}
    branches = {}
    cache = {}
    if 'P' in tracks and folder and raw.get('id') != 'sample':
        from pxr_review import cached_review
        cache = cached_review(folder, raw)

    call_keys = [k for k in legal(e, seat) if k.startswith(('chi:', 'pon:'))]
    for k in call_keys:
        pending[k] = {}
        existing = cached_map.get(k, {})
        for b in tracks:
            if b in existing:
                pending[k][b] = [dict(x) for x in existing[b]]
        missing = [b for b in tracks if b not in pending[k]]
        if not missing:
            continue

        part = e.clone()
        step_batch = {}
        for i in part.active_players:
            opts_i = legal(part, i)
            pick = k if i == seat else ('none' if 'none' in opts_i else next(iter(opts_i)))
            step_batch[i] = opts_i[pick][1][0]
        part.step(step_batch)
        if seat not in part.active_players or key(part.mjai_log[-1]) != k:
            raise ValueError('无法形成该副露')
        part_opts = legal(part, seat)
        options = set(part_opts)

        if len(options) == 1:
            sole = next(iter(options))
            forced_row = [dict(pai=sole.split(':')[1], p=1.0)] if sole.startswith('dahai:') else []
            for b in missing:
                pending[k][b] = [dict(x) for x in forced_row]
            continue

        if f['chosen'] == k and not f.get('skip') and idx + 1 < len(raw['frames']):
            nextF = raw['frames'][idx + 1]
            if nextF['view']['handNo'] == f['view']['handNo'] and set(nextF['view']['options']) == options and nextF['at'] == len(part.mjai_log):
                if 'P' in missing and cache.get('state') == 'ready' and idx + 1 < len(cache.get('rows', [])):
                    row = cache['rows'][idx + 1]
                    pending[k]['P'] = [dict(pai=o.split(':')[1], p=row[o]) for o in sorted(row, key=row.get, reverse=True) if o.startswith('dahai:')]
                for b, d in nextF.get('models', {}).items():
                    if b not in missing or not isinstance(d, dict):
                        continue
                    if options.issubset(d):
                        total = sum(d[o][0] for o in options)
                        if total > 0:
                            pending[k][b] = [dict(pai=o.split(':')[1], p=d[o][0] / total) for o in sorted(options, key=lambda o: -d[o][0]) if o.startswith('dahai:')]

        if 'P' in tracks and 'P' not in pending[k]:
            from pxr_review import CONFIG
            if CONFIG.is_file():
                view = dict(
                    handNo=0,
                    drawn=False,
                    cards=sorted(map(tile, part.hands[seat]), key=_TILE_RANK.get),
                    options=_rel_options(part_opts, seat),
                )
                branches[k] = dict(seat=seat, events=part.mjai_log, frames=[dict(view=view, at=len(part.mjai_log))])
        for b in tracks.replace('P', ''):
            if b not in pending[k]:
                pending[k][b] = _call_pool.submit(_call_rank, part.mjai_log, seat, b, options)

    if branches:
        from pxr_review import run_batch
        try:
            for k, (row,) in zip(branches, run_batch(list(branches.values()), priority='high')):
                pending[k]['P'] = [dict(pai=o.split(':')[1], p=row[o]) for o in sorted(row, key=row.get, reverse=True) if o.startswith('dahai:')]
        except Exception:
            import traceback
            traceback.print_exc()

    result = {k: {b: (v if isinstance(v, list) else v.result()) for b, v in row.items()} for k, row in pending.items()}
    with _CALL_CACHE_LOCK:
        merged = copy.deepcopy(_CALL_CACHE.get(cache_key) or {})
        for k, row in result.items():
            merged.setdefault(k, {}).update({b: [dict(x) for x in xs] for b, xs in row.items()})
        _CALL_CACHE.set(cache_key, merged)
    return result


def practice(raw, idx):
    e, acts, deck, seat, complete = position(raw, idx)
    g = Match(1, False, seat, env=e, prior=acts, original=deck)
    g.isOriginal = complete
    return g


def recover(path, raw):
    # Check a pre-upgrade checkpoint against the original MJAI before retaining its walls.
    snap = Path(path).parent / 'active.json'
    if not snap.is_file():
        return None
    a = json.loads(snap.read_text('utf8'))
    if not a['done'] or a['id'] != raw['id']:
        return None
    g = Match(a['seed'], False, a.get('seat', 0))
    g.enabled = False
    try:
        for x in a['actions']:
            if g.hold:
                g.step()
            g.step(replay={int(i): k for i, k in x.items()})
        if g.e.done() and g.log[1:] == raw['events'][1:]:
            return g.decks
    finally:
        g.close()


def shape(hand, ms):
    if len(hand) % 3 != 1 or len(hand) + 3 * len(ms) != 13:
        return []
    pool = defaultdict(list)
    for i in range(136):
        pool[tile(i)].append(i)
    try:
        cards = [pool[k].pop() for k in hand]
        out = []
        for m in ms:
            kind = 'kakan' if m.get('added') else m['type']
            xs = [pool[k].pop() for k in m['consumed']]
            if kind != 'ankan':
                xs.append(pool[m['pai']].pop())
            if m.get('added'):
                xs.append(pool[m['added']].pop())
            out.append(Meld(getattr(MeldType, kind.capitalize()), xs, kind != 'ankan', m.get('target', 0)))
    except (KeyError, IndexError, AttributeError):
        return []
    return [tile(k * 4 + 1) for k in HandEvaluator(cards, out).get_waits()]


def shanten(hand, meld_count=0):
    """Exact Riichi Mahjong shanten (-1=complete, 0=tenpai, >=1=shanten) across standard, chiitoitsu, and kokushi."""
    if isinstance(meld_count, (list, tuple)):
        meld_count = len(meld_count)
    if isinstance(meld_count, bool) or not isinstance(meld_count, int) or not 0 <= meld_count <= 4:
        raise ValueError('副露数必须在 0..4 之间')
    counts = [0] * 34
    for t in hand:
        idx = _TILE34.get(t)
        if idx is None:
            raise ValueError(f'无效牌名: {t}')
        counts[idx] += 1
        if counts[idx] > 4:
            raise ValueError(f'牌数超过 4 张: {t}')
    total = sum(counts)
    if total + 3 * meld_count not in (13, 14):
        raise ValueError(f'手牌与副露数量不合法: {total} 张 + {meld_count} 副露')

    best = 8

    # 1. Kokushi musou (menzen only)
    if meld_count == 0:
        uniq = sum(1 for i in _TERMINAL_HONOR_34 if counts[i] >= 1)
        has_pair = any(counts[i] >= 2 for i in _TERMINAL_HONOR_34)
        kokushi = 13 - uniq - (1 if has_pair else 0)
        if kokushi < best:
            best = kokushi

        # 2. Chiitoitsu (menzen only)
        pairs = sum(1 for x in counts if x >= 2)
        kinds = sum(1 for x in counts if x >= 1)
        chiitoi = 6 - pairs + max(0, 7 - kinds)
        if chiitoi < best:
            best = chiitoi

    # 3. Regular 4-mentsu + 1-jantai hand
    needed = 4 - meld_count

    def suit_patterns(arr):
        # Return minimal-dominated list of (mentsu, taatsu) achievable in a 9-tile suit.
        best_t = {}

        def dfs(pos, m, t):
            while pos < 9 and arr[pos] == 0:
                pos += 1
            if pos >= 9:
                if t > best_t.get(m, -1):
                    best_t[m] = t
                return
            # Koutsu
            if arr[pos] >= 3:
                arr[pos] -= 3
                dfs(pos, m + 1, t)
                arr[pos] += 3
            # Shuntsu
            if pos <= 6 and arr[pos] >= 1 and arr[pos + 1] >= 1 and arr[pos + 2] >= 1:
                arr[pos] -= 1
                arr[pos + 1] -= 1
                arr[pos + 2] -= 1
                dfs(pos, m + 1, t)
                arr[pos] += 1
                arr[pos + 1] += 1
                arr[pos + 2] += 1
            # Pair taatsu
            if arr[pos] >= 2:
                arr[pos] -= 2
                dfs(pos, m, t + 1)
                arr[pos] += 2
            # Ryanmen/penchan taatsu
            if pos <= 7 and arr[pos] >= 1 and arr[pos + 1] >= 1:
                arr[pos] -= 1
                arr[pos + 1] -= 1
                dfs(pos, m, t + 1)
                arr[pos] += 1
                arr[pos + 1] += 1
            # Kanchan taatsu
            if pos <= 6 and arr[pos] >= 1 and arr[pos + 2] >= 1:
                arr[pos] -= 1
                arr[pos + 2] -= 1
                dfs(pos, m, t + 1)
                arr[pos] += 1
                arr[pos + 2] += 1
            # Skip single tile
            dfs(pos + 1, m, t)

        dfs(0, 0, 0)
        return list(best_t.items())

    def eval_regular(has_pair):
        nonlocal best
        hm = sum(1 for i in range(27, 34) if counts[i] >= 3)
        ht = sum(1 for i in range(27, 34) if counts[i] == 2)
        p0 = suit_patterns(counts[0:9])
        p1 = suit_patterns(counts[9:18])
        p2 = suit_patterns(counts[18:27])
        for m0, t0 in p0:
            for m1, t1 in p1:
                for m2, t2 in p2:
                    m = m0 + m1 + m2 + hm
                    t = min(needed - m, t0 + t1 + t2 + ht)
                    val = 8 - 2 * (meld_count + m) - t - has_pair
                    if val < best:
                        best = val

    eval_regular(0)
    for i in range(34):
        if counts[i] >= 2:
            counts[i] -= 2
            eval_regular(1)
            counts[i] += 2
    return best


def _last_tile_before(h, idx):
    for k in range(idx - 1, 0, -1):
        ev = h[k]
        if ev['type'] in ('dahai', 'kakan', 'tsumo'):
            return ev.get('pai')
        if ev['type'] == 'ankan' and ev.get('consumed'):
            return ev['consumed'][0]
    return None


def timeline(raw, j):
    hands_all = sections(raw['events'])
    if isinstance(j, bool) or not isinstance(j, int) or not 0 <= j < len(hands_all):
        raise ValueError('无此小局')
    h = hands_all[j]
    head = h[0]
    seat = raw.get('seat', 0)
    rule = _norm_rule(raw.get('rule', 'tenhou'))
    deck_spec = (raw.get('decks') or {}).get(str(j))
    cache_key = _fingerprint((h, seat, rule, deck_spec))
    cached = _TIMELINE_CACHE.get(cache_key)
    if cached is not None:
        return copy.deepcopy(cached)

    def rel(i):
        return (i - seat) % 4 if i in range(4) else i

    def rot(xs):
        return xs[seat:] + xs[:seat]

    def event(a):
        return {k: rel(v) if k in ('actor', 'target') else v for k, v in a.items()}

    out = []
    hands = [a.copy() for a in head['tehais']]
    dora = [head['dora_marker']]
    scores = head['scores'].copy()
    sticks = head['kyotaku']
    reach = [False] * 4
    rivers = [[] for _ in range(4)]
    melds = [[] for _ in range(4)]
    pending_riichi = set()
    last = None
    normal = rin = 0
    replacement = False
    turn = 1
    draw = -1
    actor = head['oya']
    waiting = [[] for _ in range(4)]

    for at, a in enumerate(h, 2):
        t = a['type']
        i = a.get('actor')
        if t in ('hora', 'ryukyoku', 'end_kyoku'):
            break
        if i is not None:
            actor = i
        if t == 'tsumo':
            hands[i].append(a['pai'])
            draw = i
            if replacement:
                rin += 1
                replacement = False
            else:
                normal += 1
        if t in ('dahai', 'kakan'):
            hands[i].remove(a['pai'])
            draw = -1
            if t == 'dahai' and i == seat:
                turn += 1
        if t in ('chi', 'pon', 'daiminkan', 'ankan'):
            for v in a['consumed']:
                hands[i].remove(v)
            draw = -1
        if t in ('ankan', 'daiminkan', 'kakan'):
            replacement = True
        if t == 'reach':
            reach[i] = True
            pending_riichi.add(i)
        if t == 'reach_accepted':
            scores[i] -= 1000
            sticks += 1
            reach[i] = True
        if t == 'dora':
            dora.append(a['dora_marker'])

        if at > 2:
            if t == 'dahai':
                rivers[i].append([a['pai'], i in pending_riichi])
                pending_riichi.discard(i)
                last = i
            elif t in ('chi', 'pon', 'daiminkan'):
                tgt = a['target']
                if rivers[tgt].pop()[1]:
                    pending_riichi.add(tgt)
                melds[i].append(dict(a))
                last = None
            elif t == 'ankan':
                melds[i].append(dict(a))
                last = None
            elif t == 'kakan':
                for m in melds[i]:
                    if m['type'] == 'pon' and m['pai'].rstrip('r') == a['pai'].rstrip('r'):
                        m['added'] = a['pai']
                        break
                last = None

        if t == 'start_kyoku':
            waiting = [shape(x, []) for x in hands]
        if t in ('dahai', 'tsumo', 'chi', 'pon', 'daiminkan', 'ankan', 'kakan'):
            waiting[i] = shape(hands[i], melds[i])

        hh = rot([sorted(x[:-1], key=_TILE_RANK.get) + x[-1:] if draw == k else sorted(x, key=_TILE_RANK.get) for k, x in enumerate(hands)])
        rivers_snap = [[[cell[0], cell[1]] for cell in row] for row in rot(rivers)]
        melds_snap = [[event(m) for m in row] for row in rot(melds)]
        view = dict(
            handNo=j,
            round=fmtRound(head),
            dealer=rel(head['oya']),
            scores=rot(scores),
            honba=head['honba'],
            sticks=sticks,
            reach=rot(reach),
            drawn=draw == seat,
            drawSeat=rel(draw),
            cards=hh[0],
            sizes=list(map(len, hh)),
            rivers=rivers_snap,
            melds=melds_snap,
            last=rel(last),
            left=70 - normal - rin,
            dora=dora.copy(),
            turn=turn,
            active=rel(actor),
            options={},
            incoming=None,
        )
        out.append(dict(at=at, action=event(a) if at > 2 else dict(type=t), view=view, peek=dict(hands=hh, draw=normal, rin=rin, waits=rot(waiting))))

    # Keep declined ron/riichi-tsumo distinct from a wait in the player's own river.
    misses = [None] * 4
    disc = [set() for _ in range(4)]
    passed = {}

    def capture(engine, n):
        seek_idx, seek = _next_action_event(h, n - 1)
        if seek is None or seek['type'] == 'end_kyoku':
            return
        if seek['type'] == 'ryukyoku' and seek.get('reason') in ('sanchaho', 'three_rons'):
            return
        winners = set()
        if seek['type'] == 'hora':
            for v in h[seek_idx:]:
                if v['type'] == 'end_kyoku':
                    break
                if v['type'] == 'hora':
                    winners.add(v['actor'])
        tile_k = _last_tile_before(h, n - 1)
        for who in engine.active_players:
            if who in winners:
                continue
            acts_who = engine._get_legal_actions(who)
            missed_ron = any(x.action_type == ActionType.RON for x in acts_who)
            missed_riichi_tsumo = engine.riichi_declared[who] and any(x.action_type == ActionType.TSUMO for x in acts_who)
            if missed_ron or missed_riichi_tsumo:
                passed.setdefault(n + 1, []).append((rel(who), engine.riichi_declared[who], tile_k))

    replay(h, build_wall(h, deck_spec)[0], audit=capture, rule=rule)
    for f in out:
        a = f['action']
        s = a.get('actor')
        for who, locked, k in passed.get(f['at'], []):
            if misses[who] and misses[who]['kind'] == 'reach' and not locked:
                continue
            misses[who] = dict(kind='reach' if locked else 'temp', tile=k)
        if a['type'] == 'dahai':
            disc[s].add(base(a['pai']))
            if misses[s] and misses[s]['kind'] == 'temp':
                misses[s] = None
        elif a['type'] in ('chi', 'pon', 'daiminkan', 'ankan', 'kakan'):
            if misses[s] and misses[s]['kind'] == 'temp':
                misses[s] = None
        f['peek']['miss'] = [dict(x) if x else None for x in misses]
        f['peek']['own'] = [[x for x in xs if x in disc[i]] for i, xs in enumerate(f['peek']['waits'])]

    res = dict(steps=out)
    _TIMELINE_CACHE.set(cache_key, copy.deepcopy(res))
    return res


def blocked(events, seat, chosen):
    took = []
    for a in events:
        t = a['type']
        if t in ('dora', 'reach_accepted'):
            continue
        if a.get('reason') in ('sanchaho', 'three_rons'):
            return dict(choice=chosen.split(':')[0], by=[], draw=True)
        if t not in ('chi', 'pon', 'daiminkan', 'hora'):
            break
        if a['actor'] != seat:
            took.append([(a['actor'] - seat) % 4, t])
    return dict(choice=chosen.split(':')[0], by=took)


def waiting_rows(f, h, seat, temporary=False, locked=False):
    v = f['view']
    cards = v['cards']
    ms = v['melds'][0]
    own = {}
    seen = Counter(base(x) for x in cards)
    seen[base(h[0]['dora_marker'])] += 1
    for a in h[1:f['at'] - 1]:
        t = a['type']
        if t in ('dahai', 'kakan'):
            seen[base(a['pai'])] += 1
        if t == 'dahai' and a['actor'] == seat:
            own[base(a['pai'])] = a['pai']
        if t == 'dora':
            seen[base(a['dora_marker'])] += 1
        if t in ('chi', 'pon', 'daiminkan', 'ankan'):
            seen.update(base(k) for k in a['consumed'])
    choices = dict.fromkeys(x['pai'] for x in v['options'].values() if x['type'] in ('dahai', 'reach_dahai'))
    if len(cards) % 3 == 1:
        choices = {'': None}
    out = []
    for k in choices:
        after = cards.copy()
        if k:
            if k not in after:
                continue
            after.remove(k)
        ws = shape(after, ms)
        if not ws:
            continue
        out.append(dict(
            cut=k,
            waits=[[x, max(0, 4 - seen[x])] for x in ws],
            own=[own[x] for x in ws if x in own],
            selfCut=bool(k and base(k) in ws),
            miss='reach' if locked else 'temp' if temporary and not k else '',
        ))
    return out


class WaitAudit:
    def __init__(self, h, seat, rows):
        self.h = h
        self.s = seat
        self.rows = rows
        self.locked = False

    def __call__(self, e, n):
        s = self.s
        if n in self.rows:
            f = self.rows[n]
            f['waitInfo'] = waiting_rows(f, self.h, s, e.missed_agari_doujun[s], self.locked)
        if e.riichi_declared[s] and s in e.active_players:
            acts_s = e._get_legal_actions(s)
            if any(a.action_type in (ActionType.RON, ActionType.TSUMO) for a in acts_s):
                seek_idx, seek = _next_action_event(self.h, n - 1)
                won = False
                if seek is not None and seek['type'] == 'hora':
                    for ev in self.h[seek_idx:]:
                        if ev['type'] == 'end_kyoku':
                            break
                        if ev['type'] == 'hora' and ev['actor'] == s:
                            won = True
                            break
                elif seek is not None and seek.get('reason') in ('sanchaho', 'three_rons'):
                    won = True
                if not won:
                    self.locked = True


def training_state(g):
    return dict(g.status(), original=g.isOriginal, branchLog=g.branchLog, canUndo=bool(g.undoStack))


def advance_training(g, k):
    if g.actionable:
        if k not in g.opts[g.seat]:
            raise ValueError('该手已变化')
        # Forced post-riichi draws belong to the preceding choice, not a new undo point.
        forced = g.e.riichi_declared[g.seat] and len(g.opts[g.seat]) == 1 and k.startswith('dahai:') and k.endswith(':1')
        if not forced:
            g.undoStack.append((g.e.clone(), g.handActs.copy(), len(g.branchLog)))
        v = g.view()
        g.branchLog.append(dict(
            action=g.event(g.opts[g.seat][k][0]),
            turn=v['turn'],
            draw=v['cards'][-1] if v['drawn'] else None,
            incoming=v['incoming'],
            left=v['left'],
        ))
    g.step(k)
    if g.blocked and g.branchLog:
        g.branchLog[-1]['blocked'] = g.blocked
    return training_state(g)


def undo_training(g):
    if not g.undoStack:
        raise ValueError('已到重打起点')
    env, prior, log_size = g.undoStack[-1]
    u = Match(1, False, g.seat, env=env.clone(), prior=prior.copy(), original=g.wall)
    u.isOriginal = g.isOriginal
    u.seq = g.seq + 1
    u.undoStack = g.undoStack[:-1]
    u.branchLog = g.branchLog[:log_size]
    g.close()
    return u

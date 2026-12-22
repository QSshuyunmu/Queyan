"""Isolated PxR v1.0.1 worker. Reads only seat-visible MJAI and legal options."""
import json, sys, hashlib
from types import SimpleNamespace
from pathlib import Path
import torch
import pxr_mahjong as pxr
from pxr_mahjong.game.tiles import parse_pai,slot_of_pai
from pxr_mahjong.game.actions import index_of
from pxr_mahjong.play.engine import batch_tensors

WEIGHT_SHA = '4a1245db306cc0b650e9608cbb4c304ef03dde72ecaa6dfb708b65a0fb747924'
TYPES = dict(dahai=0, chi=1, pon=2, daiminkan=3, reach_dahai=5, none=7, ankan=8, kakan=9, ryukyoku=10)

def tile(p):
    kind,red=parse_pai(p)
    return kind*4+int(not red)

def actions(options):
    legal,keys=[],{}
    reached=False
    for key,a in options.items():
        t=a['type']
        typ=(6 if a['target']==0 else 4) if t=='hora' else TYPES[t]
        pai=tile(a['pai']) if 'pai' in a else None
        used=[tile(x) for x in a.get('consumed',[])]
        obj=SimpleNamespace(action_type=typ,tile=pai,consume_tiles=used)
        slot=index_of(obj,slot_of_pai(a['pai']) if typ==5 else None)
        # PxR does not split discards of identical non-red copies.
        if slot not in keys or a.get('tsumogiri'):
            keys[slot]=key
        if typ==5:
            if not reached:legal.append((5,None,[]))
            reached=True
        else:legal.append((typ,pai,used))
    return legal,keys

@torch.no_grad()
def evaluate(player,games):
    iters=[iter(game) for game in games]
    result=[[] for _ in games]
    while True:
        pending=[]
        for j,it in enumerate(iters):
            row=next(it,None)
            if row is None:continue
            seat,lines,options,drawn=row
            legal,keys=actions(options)
            forced=player.seats.add(j,seat,lines,legal,tile(drawn) if drawn else None)
            pending.append((j,keys))
            if forced>=0:
                if len(keys)!=1:raise ValueError('unexpected forced choice')
                result[j].append({next(iter(keys.values())):1.})
        if not pending:break
        if player.seats.top>player.run.f.slots:player._grow()
        while (n:=player.seats.collect(player.buf)) is not None:
            x=batch_tensors(player.buf,n)
            logits=player.run(player.run.stage(x,player.mirror)).float().cpu()
            mask=x['legal'].bool()
            probs=torch.softmax(logits.masked_fill(~mask,float('-inf')),-1).tolist()
            # Recorded MJAI drives state. No pending riichi discard may carry
            # into the next turn: Queyan already joins reach and discard.
            ack=mask.clone()
            ack[:,37:74]=False
            if not ack.any(1).all():raise ValueError('empty acknowledgement')
            placed=player.seats.apply(ack.int().argmax(1).numpy())
            for r,(number,_) in enumerate(placed):
                j,keys=pending[number]
                actual=set(mask[r].nonzero().flatten().tolist())
                if actual!=set(keys):raise ValueError(f'game {j} frame {len(result[j])}: legal mismatch {actual ^ set(keys)}')
                scores={k:probs[r][i] for i,k in keys.items()}
                if not abs(sum(scores.values())-1)<1e-5:raise ValueError('invalid probabilities')
                result[j].append(scores)
    for j,game in enumerate(games):
        player.end_game(j)
        if len(result[j])!=len(game):raise ValueError('missing decisions')
    return result

if __name__=='__main__':
    weights=Path(sys.argv[1])
    if hashlib.sha256(weights.read_bytes()).hexdigest()!=WEIGHT_SHA:raise ValueError('PxR weight checksum')
    torch.set_num_threads(2)
    player=pxr.load(weights,device='cpu',sample='deterministic',threads=2)
    for line in sys.stdin:
        print(json.dumps(evaluate(player,json.loads(line)),allow_nan=False,separators=(',',':')),flush=True)

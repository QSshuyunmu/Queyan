"""One-hand playback and forks. Only archived hands and public end-of-hand details leave this module."""
import json,random,hashlib
from pathlib import Path
from collections import defaultdict
from riichienv import HandEvaluator
from core import ActionType,tile,key,legal,visible,Match,Reader,RiichiEnv,GameRule,GameType,tableNames

def sections(events):
 return [events[i:j+1] for i,j in zip([k for k,a in enumerate(events) if a['type']=='start_kyoku'],[k for k,a in enumerate(events) if a['type']=='end_kyoku'])]

def pop_order(hands,oya):
 return [v for a,b in [(0,4),(4,8),(8,12),(12,13)] for i in range(4) for v in hands[(oya+i)%4][a:b]]

def masked_wall(events):
 h=events[0];w=pop_order(h['tehais'],h['oya'])+[None]*84
 w[131]=h['dora_marker']
 live=52;rin=135;marker=129;replacement=False
 for a in events:
  t=a['type']
  if t in ('ankan','daiminkan','kakan'):replacement=True
  if t=='tsumo':
   if replacement:w[rin]=a['pai'];rin-=1;replacement=False
   else:w[live]=a['pai'];live+=1
  if t=='dora':w[marker]=a['dora_marker'];marker-=2
  if t=='hora':
   for j,k in enumerate(a.get('ura_markers',[])):w[130-j*2]=k
 return w

def build_wall(events,complete=None):
 known=masked_wall(events)
 if complete is not None:
  if sorted(complete)!=list(range(136)) or any(k and k!=tile(complete[j]) for j,k in enumerate(known)):raise ValueError('完整牌山与记录不一致')
  return complete,[tile(i) for i in complete]
 pool=defaultdict(list)
 for i in range(136):pool[tile(i)].append(i)
 deck=[pool[k].pop() if k else None for k in known]
 spare=[i for rest in pool.values() for i in rest]
 random.Random(json.dumps(known)).shuffle(spare)
 return [spare.pop() if i is None else i for i in deck],known

def single(h,deck,rule='tenhou'):
 r=GameRule.default_mjsoul() if rule=='mjsoul' else GameRule.default_tenhou()
 e=RiichiEnv(game_mode=GameType.YON_IKKYOKU,rule=r,seed=1)
 e.reset(oya=h['oya'],wall=deck,round_wind='ESWN'.index(h['bakaze']),scores=h['scores'],honba=h['honba'],kyotaku=h['kyotaku'])
 return e

def act(e,events,n):
 next_ev=events[n-1]
 seek=next((a for a in events[n-1:] if a['type'] not in ('dora','reach_accepted')),None)
 if not seek:raise ValueError('缺少后续事件')
 winners=[v['actor'] for v in events[n-1:] if v['type']=='hora'] if seek['type']=='hora' else []
 chosen={};batch={};later={}
 for i in e.active_players:
  opts=legal(e,i)
  if i in winners or (seek.get('reason') in ('sanchaho','three_rons') and 'hora' in opts):k='hora'
  elif seek['type']=='reach' and i==seek.get('actor'):k=key(dict(events[n],type='reach_dahai'))
  elif seek['type']=='ryukyoku' and seek.get('reason') in ('kyuushu','kyushu_kyuhai') and seek.get('actor',i)==i and 'ryukyoku' in opts:k='ryukyoku'
  elif seek.get('actor')==i and seek['type'] not in ('tsumo','hora'):k=key(seek)
  elif 'none' in opts:k='none'
  elif len(opts)==1:k=next(iter(opts))
  else:raise ValueError('无匹配动作 '+str((i,n,seek,list(opts))))
  chosen[i]=k
  if k not in opts:raise ValueError('非法回放 '+str((n,k,list(opts))))
  steps=opts[k][1];batch[i]=steps[0]
  if len(steps)==2:later[i]=steps[1]
 return [batch,later] if later else [batch]

def replay(events,deck,at=None,audit=None,rule='tenhou'):
 e=single(events[0],deck,rule=rule);acts=[]
 n=len(e.mjai_log)
 while not e.done() and (at is None or n<at):
  if audit:audit(e,n)
  for batch in act(e,events,n):
   e.step(batch);acts.append(batch)
  after=len(e.mjai_log)
  if after<=n:raise ValueError('回放未能推进')
  n=after
 if at is not None and n!=at:raise ValueError('决策帧不匹配')
 seen=e.mjai_log[1:at]
 for idx,(a,b) in enumerate(zip(seen,events)):
  if a['type']=='end_kyoku':break
  if a['type'] in ('hora','ryukyoku') and at is None:break
  if a!=b:
   if a['type']==b['type']=='start_kyoku' and [sorted(x) for x in a['tehais']]==[sorted(x) for x in b['tehais']] and all(a.get(k)==v for k,v in b.items() if k!='tehais'):continue
   raise ValueError('回放前缀不符 '+str((idx,a,b))[:250])
 return e,acts

def waits(e):
 return [[tile(k*4+1) for k in HandEvaluator(e.hands[i],e.melds[i]).get_waits()] for i in range(4)]
def public_end(s,hist,seat,e=None):
 h=hist[1];rel=lambda i:(i-seat)%4
 to_abs=lambda i:(i+seat)%4
 marked=[rel(a['actor']) for a in hist if a['type']=='reach_accepted']
 dora=[h['dora_marker']]+[a['dora_marker'] for a in hist if a['type']=='dora']
 s.update(dealer=rel(h['oya']),startSticks=h['kyotaku'],deposits=marked,dora=dora)
 _,melds,_=visible(hist)
 cards=[list(hh) for hh in h['tehais']]
 last=None
 for a in hist[2:]:
  t=a['type'];i=a.get('actor')
  if t=='tsumo':cards[i].append(a['pai']);last=a['pai']
  if t=='dahai':cards[i].remove(a['pai']);last=a['pai']
  if t in ('chi','pon','ankan','daiminkan'):
   for v in a['consumed']:cards[i].remove(v)
   last=a.get('pai')
  if t=='kakan':cards[i].remove(a['pai']);last=a['pai']
 rank={tile(j):j for j in reversed(range(136))}
 def exposed(i,ts=False):
  hand=cards[i].copy()
  if ts:hand.remove(last)
  return dict(hand=sorted(hand,key=rank.get),melds=[dict(m,actor=rel(i),target=rel(m.get('target',i))) for m in melds[i]])
 for v in s['events']:
  if v['type']=='hora':
   i=to_abs(v['actor']);ts=v['actor']==v['target']
   v.update(exposed(i,ts),pai=last)
   if e is not None and i in e.win_results:
    w=e.win_results[i]
    v.update(han=w.han,fu=w.fu,yaku=[k.name for k in w.yaku_list()],yakuman=w.yakuman,pao=rel(w.pao_payer) if w.pao_payer is not None else None)
   if v['actor'] not in marked:v['ura_markers']=[]
  elif v.get('reason')=='nagashimangan':
   called={a.get('target') for a in hist if a['type'] in ('chi','pon','daiminkan')}
   v['winners']=[]
   for k in range(4):
    drops=[x['pai'] for x in hist if x['type']=='dahai' and x['actor']==k]
    if drops and k not in called and all(len(x)==1 or x[0] in '19' for x in drops):v['winners'].append(rel(k))
  elif v.get('reason')=='exhaustive_draw' and e is not None:
   rows=waits(e)
   v['ready']=[dict(actor=rel(i),waits=row,**exposed(i)) for i,row in enumerate(rows) if row]
 return s

def frameinfo(events,frames,known,seat):
 h=events[0];hands=[a.copy() for a in h['tehais']]
 rank={tile(j):j for j in reversed(range(136))}
 pos=1;normal=0;rin=0;replacement=False
 for f in frames:
  while pos<f['at']-1:
   a=events[pos];i=a.get('actor');t=a['type']
   if t=='tsumo':
    hands[i].append(a['pai'])
    if replacement:rin+=1;replacement=False
    else:normal+=1
   if t in ('dahai','kakan'):hands[i].remove(a['pai'])
   if t in ('chi','pon','daiminkan','ankan'):
    for v in a['consumed']:hands[i].remove(v)
   if t in ('ankan','daiminkan','kakan'):replacement=True
   pos+=1
  rotated=[sorted(hands[(j+seat)%4],key=rank.get) for j in range(4)]
  assert list(map(len,rotated))==f['view']['sizes'] and sorted(rotated[0])==sorted(f['view']['cards'])
  assert f['view']['left']==70-normal-rin
  f['peek']=dict(hands=rotated,draw=normal,rin=rin)

def enrich(raw):
 seat=raw.get('seat',0);raw['mountains']=[]
 for j,h in enumerate(sections(raw['events'])):
  try:
   deck,known=build_wall(h,(raw.get('decks') or {}).get(str(j)))
   raw['mountains'].append(known)
   frameinfo(h,[f for f in raw['frames'] if f['view']['handNo']==j],known,seat)
   for f in raw['frames']:
    if f['view']['handNo']==j and f.get('skip'):
     f['blocked']=blocked(h[f['at']-1:],seat,f['chosen'])
   result=raw['results'][j]
   rows={f['at']:f for f in raw['frames'] if f['view']['handNo']==j}
   audit=WaitAudit(h,seat,rows)
   e,_=replay(h,deck,audit=audit,rule=raw.get('rule','tenhou'))
   if 'deposits' not in result or any((v['type']=='hora' and 'pao' not in v) or (v.get('reason')=='nagashimangan' and 'winners' not in v) for v in result['events']):
    public_end(result,[{'type':'start_game'}]+h,seat,e)
  except Exception as exc:
   if len(raw['mountains'])==j:raw['mountains'].append([])
   print('replay detail',raw.get('id'),j,repr(exc),flush=True)
 return raw

def position(raw,idx):
 if not isinstance(idx,int) or not 0<=idx<len(raw['frames']):raise ValueError('无此决策')
 frame=raw['frames'][idx];v=frame['view'];j=v['handNo']
 h=sections(raw['events'])[j];seat=raw.get('seat',0)
 deck,known=build_wall(h,(raw.get('decks') or {}).get(str(j)))
 e,acts=replay(h,deck,frame['at'],rule=raw.get('rule','tenhou'))
 if seat not in e.active_players or set(legal(e,seat))!=set(v['options']) or sorted(map(tile,e.hands[seat]))!=sorted(v['cards']):raise ValueError('局面未对齐，禁止从这里分支')
 return e,acts,deck,seat,None not in known

from concurrent.futures import ThreadPoolExecutor
_call_pool=ThreadPoolExecutor(max_workers=3)
def _call_rank(events,seat,b,options):
 from core import masked
 r=Reader(seat,b)
 try:
  out=r.s.feed(masked(events,seat))
  return [dict(pai=x['mjai']['pai'],p=x['prob']) for x in out['top_k'] if x['mjai']['type']=='dahai' and key(x['mjai']) in options]
 finally:r.close()

def follow_calls(raw,idx,tracks='ABC',folder=None):
 e,_,_,seat,_=position(raw,idx)
 pending={};branches={};f=raw['frames'][idx]
 if 'P' in tracks:
  from pxr_review import CONFIG,review,run_batch
  cache=review(folder,raw) if folder and raw.get('id')!='sample' else {}
 for k in legal(e,seat):
  if not k.startswith(('chi:','pon:')):continue
  part=e.clone()
  part.step({i:legal(part,i)[k if i==seat else 'none'][1][0] for i in part.active_players})
  if seat not in part.active_players or key(part.mjai_log[-1])!=k:raise ValueError('无法形成该副露')
  options=set(legal(part,seat))
  pending[k]={}
  if f['chosen']==k and not f.get('skip') and idx+1<len(raw['frames']):
   nextF=raw['frames'][idx+1]
   if nextF['view']['handNo']==f['view']['handNo'] and set(nextF['view']['options'])==options and nextF['at']==len(part.mjai_log):
    if 'P' in tracks and cache.get('state')=='ready':
     row=cache['rows'][idx+1]
     pending[k]['P']=[dict(pai=o.split(':')[1],p=row[o]) for o in sorted(row,key=row.get,reverse=True) if o.startswith('dahai:')]
    for b,d in nextF.get('models',{}).items():
     if b not in tracks:continue
     if options.issubset(d):
      total=sum(d[o][0] for o in options)
      pending[k][b]=[dict(pai=o.split(':')[1],p=d[o][0]/total) for o in sorted(options,key=lambda o:-d[o][0]) if o.startswith('dahai:')]
  if 'P' in tracks and 'P' not in pending[k] and CONFIG.is_file():
   view=dict(handNo=0,drawn=False,options={o:ev for o,(ev,_) in legal(part,seat).items()})
   branches[k]=dict(seat=seat,events=part.mjai_log,frames=[dict(view=view,at=len(part.mjai_log))])
  for b in tracks.replace('P',''):
   if b not in pending[k]:pending[k][b]=_call_pool.submit(_call_rank,part.mjai_log,seat,b,options)
 if branches:
  try:
   for k,(row,) in zip(branches,run_batch(list(branches.values()))):
    pending[k]['P']=[dict(pai=o.split(':')[1],p=row[o]) for o in sorted(row,key=row.get,reverse=True) if o.startswith('dahai:')]
  except Exception:
   import traceback
   traceback.print_exc()
 return {k:{b:(v if isinstance(v,list) else v.result()) for b,v in row.items()} for k,row in pending.items()}

def practice(raw,idx):
 e,acts,deck,seat,complete=position(raw,idx)
 g=Match(1,False,seat,env=e,prior=acts,original=deck)
 g.isOriginal=complete
 return g

def recover(path,raw):
 # Check a pre-upgrade checkpoint against the original MJAI before retaining its walls.
 snap=path.parent/'active.json'
 if not snap.is_file():return None
 a=json.loads(snap.read_text('utf8'))
 if not a['done'] or a['id']!=raw['id']:return None
 g=Match(a['seed'],False,a.get('seat',0));g.enabled=False
 try:
  for x in a['actions']:
   if g.hold:g.step()
   g.step(replay={int(i):k for i,k in x.items()})
  if g.e.done() and g.log[1:]==raw['events'][1:]:return g.decks
 finally:g.close()


from riichienv import Meld,MeldType
from core import fmtRound
def shape(hand,ms):
 if len(hand)%3!=1:return []
 pool=defaultdict(list)
 for i in range(136):pool[tile(i)].append(i)
 cards=[pool[k].pop() for k in hand];out=[]
 for m in ms:
  kind='kakan' if m.get('added') else m['type']
  xs=[pool[k].pop() for k in m['consumed']]
  if kind!='ankan':xs.append(pool[m['pai']].pop())
  if m.get('added'):xs.append(pool[m['added']].pop())
  out.append(Meld(getattr(MeldType,kind.capitalize()),xs,kind!='ankan',m.get('target',0)))
 return [tile(k*4+1) for k in HandEvaluator(cards,out).get_waits()]

def timeline(raw,j):
 h=sections(raw['events'])[j];head=h[0];seat=raw.get('seat',0)
 def rel(i):return (i-seat)%4 if i in range(4) else i
 def rot(xs):return xs[seat:]+xs[:seat]
 def event(a):return {k:rel(v) if k in ('actor','target') else v for k,v in a.items()}
 out=[];hands=[a.copy() for a in head['tehais']];dora=[head['dora_marker']]
 scores=head['scores'].copy();sticks=head['kyotaku'];reach=[False]*4
 rank={tile(j):j for j in reversed(range(136))}
 normal=rin=0;replacement=False;turn=1;draw=-1;actor=head['oya'];waiting=[[] for _ in range(4)]
 for at,a in enumerate(h,2):
  t=a['type'];i=a.get('actor')
  if t in ('hora','ryukyoku','end_kyoku'):break
  if i is not None:actor=i
  if t=='tsumo':
   hands[i].append(a['pai']);draw=i
   if replacement:rin+=1;replacement=False
   else:normal+=1
  if t in ('dahai','kakan'):
   hands[i].remove(a['pai']);draw=-1
   if t=='dahai' and i==seat:turn+=1
  if t in ('chi','pon','daiminkan','ankan'):
   for v in a['consumed']:hands[i].remove(v)
   draw=-1
  if t in ('ankan','daiminkan','kakan'):replacement=True
  if t=='reach':reach[i]=True
  if t=='reach_accepted':scores[i]-=1000;sticks+=1;reach[i]=True
  if t=='dora':dora.append(a['dora_marker'])
  rs,ms,last=visible([{}]+h[:at-1])
  if t=='start_kyoku':waiting=[shape(x,[]) for x in hands]
  if t in ('dahai','tsumo','chi','pon','daiminkan','ankan','kakan'):waiting[i]=shape(hands[i],ms[i])
  hh=rot([sorted(x[:-1],key=rank.get)+x[-1:] if draw==k else sorted(x,key=rank.get) for k,x in enumerate(hands)])
  view=dict(handNo=j,round=fmtRound(head),dealer=rel(head['oya']),scores=rot(scores),honba=head['honba'],sticks=sticks,reach=rot(reach),drawn=draw==seat,drawSeat=rel(draw),cards=hh[0],sizes=list(map(len,hh)),rivers=rot(rs),melds=[[event(m) for m in row] for row in rot(ms)],last=rel(last),left=70-normal-rin,dora=dora.copy(),turn=turn,active=rel(actor),options={},incoming=None)
  out.append(dict(at=at,action=event(a) if at>2 else dict(type=t),view=view,peek=dict(hands=hh,draw=normal,rin=rin,waits=rot(waiting))))
 # Keep declined ron distinct from a wait in the player's own river.
 misses=[None]*4;disc=[set() for i in range(4)];passed={}
 def capture(engine,n):
  if h[n-1]['type'] in ('hora','ryukyoku','end_kyoku'):return
  for who in engine.active_players:
   if any(x.action_type==ActionType.RON for x in engine._get_legal_actions(who)):
    passed.setdefault(n+1,[]).append((rel(who),engine.riichi_declared[who],h[n-2].get('pai')))
 replay(h,build_wall(h,(raw.get('decks') or {}).get(str(j)))[0],audit=capture,rule=raw.get('rule','tenhou'))
 for f in out:
  a=f['action'];s=a.get('actor')
  for who,locked,k in passed.get(f['at'],[]):misses[who]=dict(kind='reach' if locked else 'temp',tile=k)
  if a['type']=='dahai':
   disc[s].add(base(a['pai']))
   if misses[s] and misses[s]['kind']=='temp':misses[s]=None
  f['peek']['miss']=misses.copy()
  f['peek']['own']=[[x for x in xs if x in disc[i]] for i,xs in enumerate(f['peek']['waits'])]
 return dict(steps=out)


def blocked(events,seat,chosen):
 took=[]
 for a in events:
  t=a['type']
  if t in ('dora','reach_accepted'):continue
  if a.get('reason') in ('sanchaho','three_rons'):return dict(choice=chosen.split(':')[0],by=[],draw=True)
  if t not in ('chi','pon','daiminkan','hora'):break
  if a['actor']!=seat:took.append([(a['actor']-seat)%4,t])
 return dict(choice=chosen.split(':')[0],by=took)


from collections import Counter
def base(x):return x.rstrip('r')
def waiting_rows(f,h,seat,temporary=False,locked=False):
 v=f['view'];cards=v['cards'];ms=v['melds'][0]
 own={};seen=Counter(base(x) for x in cards)
 seen[base(h[0]['dora_marker'])]+=1
 for a in h[1:f['at']-1]:
  t=a['type']
  if t in ('dahai','kakan'):seen[base(a['pai'])]+=1
  if t=='dahai' and a['actor']==seat:own[base(a['pai'])]=a['pai']
  if t=='dora':seen[base(a['dora_marker'])]+=1
  if t in ('chi','pon','daiminkan','ankan'):seen.update(base(k) for k in a['consumed'])
 choices=dict.fromkeys(x['pai'] for x in v['options'].values() if x['type'] in ('dahai','reach_dahai'))
 if len(cards)%3==1:choices={'':None}
 out=[]
 for k in choices:
  after=cards.copy()
  if k:after.remove(k)
  ws=shape(after,ms)
  if not ws:continue
  out.append(dict(cut=k,waits=[[x,4-seen[x]] for x in ws],own=[own[x] for x in ws if x in own],selfCut=bool(k and base(k) in ws),miss='reach' if locked else 'temp' if temporary and not k else ''))
 return out

class WaitAudit:
 def __init__(self,h,seat,rows):
  self.h=h;self.s=seat;self.rows=rows;self.locked=False
 def __call__(self,e,n):
  s=self.s
  if n in self.rows:
   f=self.rows[n]
   f['waitInfo']=waiting_rows(f,self.h,s,e.missed_agari_doujun[s],self.locked)
  if e.riichi_declared[s] and s in e.active_players and any(a.action_type==ActionType.RON for a in e._get_legal_actions(s)):
   if not any(x['type']=='hora' and x['actor']==s for x in self.h[n-1:n+3]):self.locked=True

def training_state(g):
 return dict(g.status(),original=g.isOriginal,branchLog=g.branchLog,canUndo=bool(g.undoStack))
def advance_training(g,k):
 if g.actionable:
  if k not in g.opts[g.seat]:raise ValueError('该手已变化')
  # Forced post-riichi draws belong to the preceding choice, not a new undo point.
  forced=g.e.riichi_declared[g.seat] and len(g.opts[g.seat])==1 and k.startswith('dahai:') and k.endswith(':1')
  if not forced:g.undoStack.append((g.e.clone(),g.handActs.copy(),len(g.branchLog)))
  v=g.view()
  g.branchLog.append(dict(action=g.event(g.opts[g.seat][k][0]),turn=v['turn'],draw=v['cards'][-1] if v['drawn'] else None,incoming=v['incoming'],left=v['left']))
 g.step(k)
 if g.blocked and g.branchLog:g.branchLog[-1]['blocked']=g.blocked
 return training_state(g)

def undo_training(g):
 if not g.undoStack:raise ValueError('已到重打起点')
 env,prior,log_size=g.undoStack[-1]
 u=Match(1,False,g.seat,env=env.clone(),prior=prior.copy(),original=g.wall)
 u.isOriginal=g.isOriginal;u.seq=g.seq+1
 u.undoStack=g.undoStack[:-1];u.branchLog=g.branchLog[:log_size]
 g.close()
 return u

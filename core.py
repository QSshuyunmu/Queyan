"""Local 4-player match. Public frames are built from the seat's view only."""
import atexit,os,sys,secrets,json,time,math,uuid,traceback,weakref
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Event,Lock,Semaphore
os.environ.setdefault('OMP_NUM_THREADS','1')
here=Path(__file__).resolve().parent


from riichienv import RiichiEnv,GameRule,GameType,ActionType
root=Path(os.environ.get('DOJO_MIKIRI',here/'.runtime')).resolve()
_code_dir=str(root/'code')
if _code_dir not in sys.path:sys.path.insert(0,_code_dir)
from mikiri_runtime import MikiriLibrary
lib=MikiriLibrary(root/'bin/libmikiri_c.dll')
model=lib.load_file(root/'weights/riichi-4p-2612.safetensors')
TOP_K=model.info.actions
OPP_TOP_K=12
_VALUE_LO,_VALUE_HI=model.info.value_support
_VALUE_BINS=model.info.value_bins
_VALUE_GRID=tuple(_VALUE_LO+j*(_VALUE_HI-_VALUE_LO)/(_VALUE_BINS-1) for j in range(_VALUE_BINS)) if _VALUE_BINS>1 else (_VALUE_LO,)
_SCORING={b:lib.scoring(4,b) for b in lib.bots(4)}
def _scoring(bot):
 sc=_SCORING.get(bot)
 if sc is None:
  sc=lib.scoring(4,bot)
  _SCORING[bot]=sc
 return sc
_shutdown=Event()
_live_matches=weakref.WeakSet()
def _on_exit():
 _shutdown.set()
 for g in list(_live_matches):
  try:
   g.review_stop.set()
   g.close()
  except Exception:pass
atexit.register(_on_exit)
# Review workers yield to AI seats. Resume during human thinking time and hand breaks.
pool=ThreadPoolExecutor(max_workers=min(3,max(2,(os.cpu_count() or 2)-1)))
_midgame_review_sem=Semaphore(1)
resume_at=0
def _active_table_running():
 for g in list(_live_matches):
  try:
   if g.enabled and not g.hold and not g.e.done():return True
  except Exception:pass
 return False
def yield_for_table(stop):
 while not stop.is_set() and not _shutdown.is_set():
  rem=resume_at-time.monotonic()
  if rem<=0:return
  stop.wait(min(.045,rem))
lanes={j:ThreadPoolExecutor(max_workers=1) for j in range(4)}
def _submit_close(executor,reader):
 reader.cancel()
 try:executor.submit(reader.close)
 except RuntimeError:reader.close()
def advance(reader,end,history):
 with reader._lock:
  if reader._abandoned or reader.s is None:raise RuntimeError('reader closed')
  if reader.n==end:return list(reader.last)
  if reader.n>end:raise ValueError('reader ahead of history')
  res=reader.s.feed(masked(history[reader.n:end],reader.i))
  reader.n=end
  reader.last=[key(x['mjai']) for x in res.get('top_k',[])]
  return list(reader.last)
def warm(reader,end,history):
 if reader._abandoned:return []
 try:return advance(reader,end,history)
 except Exception:
  if reader._abandoned:return []
  reader.reset()
  return advance(reader,end,history)
def _coach_warm(reader,end,history):
 if reader._abandoned:return
 with reader._lock:
  if reader._abandoned or reader.s is None or reader.n>=end:return
 try:advance(reader,end,history)
 except Exception:
  if reader._abandoned:return
  try:
   reader.reset()
   advance(reader,end,history)
  except Exception:pass
tableNames=['自家','Miai A','Miai B','Miai C']
PRESETS={'ABC':('A','B','C'),'AAA':('A','A','A'),'BBB':('B','B','B'),'CCC':('C','C','C')}
coach_pool=ThreadPoolExecutor(max_workers=3)
coach_lanes={b:ThreadPoolExecutor(max_workers=1) for b in 'ABC'}
def tile(n):
 if n>=108:return 'ESWNPFC'[n//4-27]
 return str(n//4%9+1)+'mps'[n//36]+('r' if n in (16,52,88) else '')
def key(a):
 t=a['type']
 if t in ('dahai','reach_dahai'):return t+':'+a['pai']+':'+str(int(a['tsumogiri']))
 if t in ('pon','chi','daiminkan','ankan'):return t+':'+','.join(sorted(a['consumed']))
 if t=='kakan':return t+':'+a['pai']
 return t
def masked(events,i):
 out=[]
 for a in events:
  t=a['type']
  if t=='start_game':a=dict(type=t,id=i,names=a.get('names',tableNames))
  if t=='start_kyoku':a={**a,'tehais':[h if j==i else ['?']*13 for j,h in enumerate(a['tehais'])]}
  if t=='tsumo' and a['actor']!=i:a={**a,'pai':'?'}
  out.append(a)
 return out
def legal(e,i):
 out={}
 def save(a,first=None,env=e):
  ev=json.loads(a.to_mjai());k=ev['type']
  ev['actor']=i
  if k=='dahai':
   ev.update(tsumogiri=a.tile==env.drawn_tile)
   if first is not None:ev['type']='reach_dahai'
  elif k=='hora':
   selfdraw=a.action_type==ActionType.TSUMO
   tgt=i if selfdraw else (env.last_discard[0] if env.last_discard else ev.get('target',env.current_player))
   tid=env.drawn_tile if selfdraw else (env.last_discard[1] if env.last_discard else a.tile)
   ev.update(target=tgt,pai=tile(tid))
  elif k in ('chi','pon','daiminkan'):ev['target']=env.last_discard[0]
  out.setdefault(key(ev),(ev,[first,a] if first is not None else [a]))
 for a in e._get_legal_actions(i):
  if a.action_type==ActionType.RIICHI:
   c=e.clone();c.step({i:a})
   for b in c._get_legal_actions(i):save(b,a,c)
  else:save(a)
 if not out:raise RuntimeError('no actions for seat '+str(i))
 return out
class Reader:
 def __init__(self,i,bot,top_k=TOP_K):
  self.i=i;self.bot=bot;self.top_k=top_k;self.n=0;self.last=[];self._lock=Lock();self._abandoned=False
  self.s=model.new_mjai_session(seat=i,bot=bot,top_k=top_k)
 def __enter__(self):return self
 def __exit__(self,*exc):self.close()
 def cancel(self):self._abandoned=True
 def reset(self):
  with self._lock:
   if self._abandoned:raise RuntimeError('reader closed')
   old,self.s=self.s,None;self.n=0;self.last=[]
   if old is not None:old.close()
   self.s=model.new_mjai_session(seat=self.i,bot=self.bot,top_k=self.top_k)
 def run(self,history,review=False):
  with self._lock:
   if self._abandoned or self.s is None:raise RuntimeError('reader closed')
   total=len(history)
   if self.n>total:raise ValueError('reader ahead of history')
   feed=masked(history[self.n:total],self.i)
   if not feed:raise ValueError('empty prefix')
   if review and len(feed)>1:
    self.s.feed(feed[:-1])
    self.n=total-1
    feed=feed[-1:]
   r=self.s.feed(feed,with_outcome=review)
   self.n=total
   top=r.get('top_k')
   if not top:
    self.last=[]
    raise ValueError('missing top_k '+str(r)[:160])
   self.last=[key(x['mjai']) for x in top]
   if not review:return list(self.last)
   scoring=_scoring(self.bot)
   scale=scoring.pt(r['temperature'])
   z=max(x['logit'] for x in top)
   rows=[(k,math.exp(x['logit']-z),scale*(x['logit']-z)) for k,x in zip(self.last,top)]
   val=scoring.pt(sum(p*v for p,v in zip(r['value_probs'],_VALUE_GRID)))
   baseline=val-sum(w*l for _,w,l in rows)/sum(w for _,w,_ in rows)
   return {k:[w,l,baseline+l] for k,w,l in rows}
 def close(self):
  self._abandoned=True
  with self._lock:
   s,self.s=self.s,None;self.n=0;self.last=[]
   if s is not None:s.close()
 def __del__(self):
  try:self.close()
  except Exception:pass
def analyze(history,bot,items,seat,stop):
 if not items or stop.is_set() or _shutdown.is_set():return []
 result=[];r=None
 try:
  for idx,at in items:
   yield_for_table(stop)
   if stop.is_set() or _shutdown.is_set():break
   if r is None:r=Reader(seat,bot)
   throttled=_active_table_running()
   if throttled:
    while not _midgame_review_sem.acquire(timeout=.05):
     if stop.is_set() or _shutdown.is_set():return result
     yield_for_table(stop)
     if not _active_table_running():
      throttled=False;break
   try:
    yield_for_table(stop)
    if stop.is_set() or _shutdown.is_set():break
    result.append([idx,r.run(history[:at],True)])
   except Exception as er:
    result.append([idx,{'error':str(er)[:110]}])
    r.close();r=None
   finally:
    if throttled:_midgame_review_sem.release()
 finally:
  if r is not None:r.close()
 return result
def fmtRound(h):return '东南西北'['ESWN'.index(h['bakaze'])]+'一二三四'[h['kyoku']-1]+'局'
def visible(history):
 rivers=[[] for _ in range(4)];melds=[[] for _ in range(4)];pending=set();last=None
 for a in history[2:]:
  t=a['type'];i=a.get('actor')
  if t=='reach':pending.add(i)
  if t=='dahai':
   rivers[i].append([a['pai'],i in pending]);pending.discard(i);last=i
  elif t in ('chi','pon','daiminkan'):
   j=a['target']
   if rivers[j] and rivers[j].pop()[1]:pending.add(j)
   melds[i].append(dict(a));last=None
  elif t=='ankan':melds[i].append(dict(a));last=None
  elif t=='kakan':
   for m in melds[i]:
    if m['type']=='pon' and m['pai'].rstrip('r')==a['pai'].rstrip('r'):
     m['added']=a['pai'];break
   last=None
 return rivers,melds,last
def setup(seed):
 e=RiichiEnv(game_mode=GameType.YON_HANCHAN,rule=GameRule.default_tenhou(),seed=seed)
 e.reset(oya=0)
 return e
class Match:
 def rel(self,i):
  return (i-self.seat)%4 if i in range(4) else i
 def rotate(self,x):
  return list(x[self.seat:])+list(x[:self.seat])
 def event(self,a):
  if a is None:return None
  r=dict(a)
  for k in ('actor','target','oya'):
   if k in r:r[k]=self.rel(r[k])
  for k in ('scores','deltas','tehais','tenpais'):
   if isinstance(r.get(k),list) and len(r[k])==4:r[k]=self.rotate(r[k])
  return r
 def __init__(self,seed=None,review=True,seat=None,env=None,prior=None,original=None,bots='ABC',coach=False):
  self.seat=(secrets.randbelow(4) if seed is None else 0) if seat is None else seat
  assert self.seat in range(4)
  self.bots=bots if bots in PRESETS else 'ABC'
  self.coach=bool(coach)
  labels=['自家']+['Miai '+b for b in PRESETS[self.bots]]
  self.names=[labels[self.rel(i)] for i in range(4)]
  self.id=uuid.uuid4().hex[:12];self.seed=seed if seed is not None else secrets.randbits(32)
  self.review=False if self.coach else review;self.e=env if env is not None else setup(self.seed);self.decks={};self.frames=[];self.results=[];self.jobs=[];self.readers={};self.coach_readers={};self._coach_cache=None;self.botErrors=[];self.choices=[];self.hold=False;self.seq=0
  self.work={};self.coach_work={};self.enabled=True;self.motion=[];self.blocked=None
  self.review_stop=Event();self._lock=Lock();self._hand_gen=0
  _live_matches.add(self)
  self.log=self.e.mjai_log
  try:
   self.openHand(self.log[1:],prior,original);self.prepare();self.queue()
  except Exception:
   self.abandon()
   raise
 def openHand(self,events,prior=None,original=None):
  self.close()
  with self._lock:self._hand_gen+=1
  self.h=events[0];self.history=[{'type':'start_game','names':self.names}]+events
  try:
   if self.enabled:
    for i in range(4):
     if i!=self.seat:self.readers[i]=Reader(i,self.names[i][-1],top_k=OPP_TOP_K)
    if self.coach:
     for b in 'ABC':self.coach_readers[b]=Reader(self.seat,b)
  except Exception:
   self.close()
   raise
  self._coach_cache=None
  self.startIndex=len(self.frames);self.handActs=[];e=self.e
  if original is None:
   hands=e.hands;hands[e.oya].remove(e.drawn_tile)
   self.wall=[n for a,b in [(0,4),(4,8),(8,12),(12,13)] for j in range(4) for n in hands[(e.oya+j)%4][a:b]]+[e.drawn_tile]+list(reversed(e.wall))
  else:self.wall=original;self.handActs=prior
  self.decks[str(len(self.results))]=self.wall
  self.pending=[]
 def _ensure_reader(self,i):
  with self._lock:
   r=self.readers.get(i)
   if r is None or r._abandoned:
    r=Reader(i,self.names[i][-1],top_k=OPP_TOP_K)
    self.readers[i]=r
   return r
 def _ensure_coach_reader(self,b):
  with self._lock:
   r=self.coach_readers.get(b)
   if r is None or r._abandoned:
    r=Reader(self.seat,b)
    self.coach_readers[b]=r
   return r
 def queue(self):
  if not self.enabled or self.e.done():return
  hist=list(self.history);end=len(hist)
  for i in range(4):
   if i==self.seat:continue
   reader=self._ensure_reader(i)
   self.work[i]=lanes[i].submit(warm,reader,end,hist)
  if self.coach and self.actionable and end>1:
   for b in 'ABC':
    reader=self._ensure_coach_reader(b)
    prev=self.coach_work.get(b)
    if prev is not None:prev.cancel()
    self.coach_work[b]=coach_lanes[b].submit(_coach_warm,reader,end-1,hist)
 def close(self):
  with self._lock:
   self._hand_gen+=1
   work=self.work;self.work={}
   coach_work=self.coach_work;self.coach_work={}
   readers=self.readers;self.readers={}
   coach_readers=self.coach_readers;self.coach_readers={}
   self._coach_cache=None
  for f in work.values():f.cancel()
  for f in coach_work.values():f.cancel()
  for i,r in readers.items():_submit_close(lanes[i],r)
  for b,r in coach_readers.items():_submit_close(coach_lanes[b],r)
 def coach_eval(self):
  if not self.coach or not self.enabled or not self.actionable or self.hold or self.e.done():return None
  with self._lock:
   seq=self.seq;gen=self._hand_gen
   if self._coach_cache and self._coach_cache[0]==seq:return self._coach_cache[1]
   pending_warm=dict(self.coach_work)
  for f in pending_warm.values():f.cancel()
  hist=list(self.history)
  def get_or_new(b,replace=False):
   with self._lock:
    if not self.enabled or self._hand_gen!=gen:return None
    r=self.coach_readers.get(b)
    if not replace and r is not None and not r._abandoned:return r
   fresh=Reader(self.seat,b)
   with self._lock:
    if not self.enabled or self._hand_gen!=gen:
     fresh.close();return None
    old=self.coach_readers.get(b)
    self.coach_readers[b]=fresh
   if old is not None and old is not fresh:old.close()
   return fresh
  def run_one(b):
   r=get_or_new(b,replace=False)
   if r is None:return {'error':'cancelled'}
   try:return r.run(hist,True)
   except Exception:
    r.close()
    r=get_or_new(b,replace=True)
    if r is None:return {'error':'cancelled'}
    try:return r.run(hist,True)
    except Exception as er:return {'error':str(er)[:110]}
  futs={b:coach_lanes[b].submit(run_one,b) for b in 'ABC'}
  out={b:f.result() for b,f in futs.items()}
  with self._lock:
   if not self.enabled or self._hand_gen!=gen or self.seq!=seq:return None
   self._coach_cache=(seq,out)
  return out
 def coach_pxr_raw(self):
  if not self.coach or not self.enabled or not self.actionable or self.hold or self.e.done():return None
  v=self.view()
  return dict(seat=self.seat,events=list(self.history),frames=[dict(view=dict(handNo=0,drawn=v['drawn'],cards=v['cards'],options=v['options']),at=len(self.history))])
 def abandon(self):
  self.enabled=False
  self.review_stop.set()
  for _,f in self.jobs:f.cancel()
  self.jobs.clear()
  self.close()
 def prepare(self):
  self.opts={i:legal(self.e,i) for i in self.e.active_players} if not self.e.done() else {}
  self.actionable=self.seat in self.opts and not (len(self.opts[self.seat])==1 and 'none' in self.opts[self.seat])
 def view(self):
  e=self.e
  if self.hold:return self.lastView
  h=self.h;rs,ms,last=visible(self.history)
  cards=sorted(e.hands[self.seat]);drawn=e.drawn_tile is not None and e.drawn_tile in cards
  if drawn:cards.remove(e.drawn_tile);cards.append(e.drawn_tile)
  return dict(handNo=len(self.results),round=fmtRound(h),dealer=self.rel(h['oya']),scores=self.rotate(e.scores()),honba=h['honba'],sticks=e.riichi_sticks,reach=self.rotate(e.riichi_declared),drawn=drawn,drawSeat=next((self.rel(a['actor']) if a['type']=='tsumo' else -1 for a in reversed(self.history) if a['type'] in ('tsumo','chi','pon','dahai','kakan','ankan','daiminkan')),-1),cards=list(map(tile,cards)),sizes=self.rotate(list(map(len,e.hands))),rivers=self.rotate(rs),melds=[[self.event(a) for a in row] for row in self.rotate(ms)],last=self.rel(last),left=len(e.wall)-14,dora=list(map(tile,e.dora_indicators)),turn=sum(a['type']=='dahai' and a['actor']==self.seat for a in self.history)+1,active=self.rel(e.current_player),options={k:self.event(v[0]) for k,v in self.opts.get(self.seat,{}).items()} if self.actionable else {},incoming=self.event(self.history[-1]) if self.history[-1]['type'] in ('dahai','ankan','kakan') else None)
 def coach_eval_cached(self):
  if not self.coach or not self.enabled or not self.actionable or self.hold or self.e.done():return None
  with self._lock:
   return self._coach_cache[1] if self._coach_cache and self._coach_cache[0]==self.seq else None
 def coach_eval_start(self):
  """Kick off asynchronous coach_eval on coach_lanes without blocking the caller."""
  if not self.coach or not self.enabled or not self.actionable or self.hold or self.e.done():return None
  cached=self.coach_eval_cached()
  if cached is not None:return cached
  with self._lock:
   seq=self.seq;gen=self._hand_gen
   if getattr(self,'_coach_inflight',None)==(gen,seq):return None
   self._coach_inflight=(gen,seq)
  def _bg():
   try:self.coach_eval()
   finally:
    with self._lock:
     if getattr(self,'_coach_inflight',None)==(gen,seq):self._coach_inflight=None
  coach_pool.submit(_bg)
  return None
 def status(self,sync_coach=True):
  out=dict(id=self.id,seq=self.seq,bots=self.bots,names=self.rotate(self.names),blocked=self.blocked,motion=[self.event(a) for a in self.motion],view=self.view(),done=self.e.done(),prev=self.results[-1] if self.results and not self.hold else None,summary=self.results[-1] if self.hold else None,waiting=self.actionable and not self.hold,botErrors=len(self.botErrors),handCount=len(self.results))
  if self.coach:
   out['coach']=self.coach_eval() if sync_coach else self.coach_eval_start()
  return out
 def bot(self,i,opts):
  if len(opts)==1:return next(iter(opts))
  try:
   fut=self.work.get(i)
   if fut is None or fut.cancelled():
    reader=self._ensure_reader(i)
    cands=lanes[i].submit(warm,reader,len(self.history),list(self.history)).result()
   else:
    cands=fut.result()
   for k in cands:
    if k in opts:return k
   reader=self._ensure_reader(i)
   def _recover(r,end,hist):
    if r._abandoned:raise RuntimeError('reader closed')
    r.reset()
    return advance(r,end,hist)
   cands=lanes[i].submit(_recover,reader,len(self.history),list(self.history)).result()
   for k in cands:
    if k in opts:return k
   raise ValueError('no matching action')
  except Exception as err:
   self.botErrors.append((len(self.results),self.seq,i,str(err)))
   print('BOT ERROR',self.botErrors[-1],flush=True)
   with self._lock:
    old=self.readers.pop(i,None)
    if self.enabled:self.readers[i]=Reader(i,self.names[i][-1],top_k=OPP_TOP_K)
   if old is not None:_submit_close(lanes[i],old)
   if 'hora' in opts:return 'hora'
   if 'none' in opts:return 'none'
   return next((k for k in opts if k.startswith('dahai:') and k.endswith(':1')),next(iter(opts)))
 def step(self,human=None,replay=None):
  global resume_at
  self.blocked=None
  if self.hold:
   if self.e.done():raise ValueError('finished')
   self.hold=False;self.seq+=1;self.motion=[];resume_at=time.monotonic()+1.0;return
  if self.e.done():raise ValueError('finished')
  if self.actionable and human not in self.opts[self.seat] and replay is None:raise ValueError('illegal action')
  resume_at=time.monotonic()+1.8
  action={};chosen={};follow=None
  prev=self.view()
  for i,opts in self.opts.items():
   k=replay[i] if replay is not None else (self.bot(i,opts) if i!=self.seat else (human if self.actionable else 'none'))
   chosen[i]=k
   o,acts=opts[k];action[i]=acts[0]
   if len(acts)==2:follow={i:acts[1]}
  if not action:raise RuntimeError('no active players')
  n=len(self.log)
  for part in (action,follow):
   if part is not None:self.e.step(part);self.handActs.append(part)
  self.log=self.e.mjai_log;evs=self.log[n:]
  if not evs:raise RuntimeError('empty advance')
  self.choices.append(chosen)
  start=next((i for i,a in enumerate(evs) if a['type']=='start_kyoku'),len(evs))
  hand_evs=evs[:start]
  if self.actionable:
   k=chosen[self.seat];a=self.opts[self.seat][k][0]
   interrupted=a['type'] in ('pon','chi','daiminkan','hora') and not any(x.get('actor')==self.seat and x['type']==a['type'] for x in hand_evs)
   if k=='none':
    if any(x.get('reason') in ('three_rons','sanchaho') for x in hand_evs):interrupted=True
    order={'hora':3,'daiminkan':2,'pon':2,'chi':1}
    claim=max((order.get(v['type'],0) for v in hand_evs),default=0)
    if claim and any(order.get(x[0]['type'],0)<claim for k2,x in self.opts[self.seat].items() if k2!='none'):interrupted=True
   if interrupted:
    from handlab import blocked
    self.blocked=blocked(hand_evs,self.seat,k)
   self.frames.append(dict(seq=self.seq,view=prev,chosen=k,at=len(self.history),skip=interrupted,blocked=self.blocked))
  self.seq+=1;self.lastView=prev
  self.motion=[{k:a[k] for k in ('type','actor','target','tsumogiri') if k in a} for a in hand_evs if a['type'] in ('reach','dahai','pon','chi','tsumo','daiminkan','ankan','kakan','hora','ryukyoku')]
  self.history+=hand_evs
  ended=any(a['type'] in ('hora','ryukyoku') for a in hand_evs)
  if ended:
   resume_at=0
   self.settle();self.hold=True
   if start<len(evs):self.openHand(evs[start:])
   else:self.close()
  self.prepare()
  self.queue()
 def settle(self):
  h=self.h;e=self.e
  items=[(i,self.frames[i]['at']) for i in range(self.startIndex,len(self.frames)) if not self.frames[i]['skip']]
  if self.review and items:
   hist=list(self.history)
   for b in 'ABC':self.jobs.append((b,pool.submit(analyze,hist,b,items,self.seat,self.review_stop)))
  info=[];detail={};verified=None
  try:
   replay=RiichiEnv(game_mode=GameType.YON_IKKYOKU,rule=GameRule.default_tenhou(),seed=1)
   replay.reset(oya=h['oya'],wall=self.wall,round_wind='ESWN'.index(h['bakaze']),scores=h['scores'],honba=h['honba'],kyotaku=h['kyotaku'])
   for a in self.handActs:replay.step(a)
   if replay.scores()==e.scores() or e.done():
    verified=replay
    detail={i:dict(han=w.han,fu=w.fu,yaku=[x.name for x in w.yaku_list()]) for i,w in replay.win_results.items()}
  except Exception as exc:print('YAKU',exc,flush=True)
  for a in self.history:
   if a['type'] in ('hora','ryukyoku'):info.append({**a,**detail.get(a.get('actor'),{})})
  self.results.append(dict(round=fmtRound(h),honba=h['honba'],before=self.rotate(h['scores']),scores=self.rotate(e.scores()),ranks=self.rotate(e.ranks()),events=[self.event(a) for a in info],handNo=len(self.results)))
  from handlab import public_end
  public_end(self.results[-1],self.history,self.seat,verified)
  if self.blocked:self.results[-1]['blocked']=self.blocked
 def collect(self):
  remaining=[]
  for b,future in self.jobs:
   if future.cancelled():continue
   if future.done():
    try:
     for i,d in future.result():self.frames[i].setdefault('models',{})[b]=d
    except Exception:traceback.print_exc()
   else:remaining.append((b,future))
  self.jobs=remaining
  return len(remaining)
 def __del__(self):
  try:self.close()
  except Exception:pass

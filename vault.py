"""One complete, local Dojo hanchan per entry. No uploaded paths, executable payloads or archive extraction."""
import hashlib,json,re,time,math
def require(ok,reason='牌谱格式不符'):
 if not ok:raise ValueError(reason)
def checked(obj):
 if isinstance(obj,dict):
  for k,v in obj.items():
   require(k not in ('__proto__','prototype','constructor'))
   checked(k);checked(v)
 elif isinstance(obj,list):
  for a in obj:checked(a)
 elif isinstance(obj,str):require(len(obj)<1500 and not any(c in obj for c in '<>"&\x00'))
 elif isinstance(obj,(float,int)):require(math.isfinite(obj) and abs(obj)<10**13)
 else:require(obj is None)
def canonical(obj):
 return json.dumps(obj,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(',',':'))
def pack(data):
 text=canonical(data)
 return dict(payload=text,sha256=hashlib.sha256(text.encode()).hexdigest())
def unpack(q):
 if 'payload' in q:
  text=q['payload']
  require(isinstance(text,str) and hashlib.sha256(text.encode()).hexdigest()==q.get('sha256'),'牌谱校验失败')
  d=json.loads(text)
 else:d=q['game']
 require(isinstance(d,dict))
 r={k:d[k] for k in ('id','seat','decks','events','results','frames','errors','at','origin','rule','title','bots') if k in d}
 for f in r['frames']:
  for field in ('line','peek'):f.pop(field,None)
 checked(r)
 require(isinstance(r['id'],str) and re.fullmatch('[0-9a-f]{12}',r['id']))
 require(isinstance(r.get('at',0),int))
 for key,bound in [('events',50000),('frames',5000),('results',160)]:
  require(isinstance(r[key],list) and 0<len(r[key])<=bound)
 require(r.get('seat',0) in range(4))
 return r
def validate(r):
 from handlab import sections,build_wall,replay,fmtRound,tile
 ev=r['events'];hands=sections(ev);seat=r.get('seat',0)
 require(ev[0]['type']=='start_game' and ev[-1]['type']=='end_game' and len(hands)==len(r['results']) and sum(map(len,hands))==len(ev)-2,'牌谱缺少局或终局事件')
 tiles={tile(i) for i in range(136)}
 def rot(x):return x[seat:]+x[:seat]
 for j,h in enumerate(hands):
  a=h[0];res=r['results'][j]
  require(a['oya'] in range(4) and a['bakaze'] in 'ESWN' and a['kyoku'] in range(1,5))
  require(all(isinstance(a[k],int) and 0<=a[k]<200 for k in ('honba','kyotaku')))
  require(len(a['tehais'])==4 and all(len(xs)==13 and set(xs)<=tiles for xs in a['tehais']))
  require(len(a['scores'])==4 and all(type(x) is int and abs(x)<=1000000 for x in a['scores']))
  require(res['round']==fmtRound(a) and res['before']==rot(a['scores']) and sorted(res['ranks'])==[1,2,3,4])
  require(len(h)<500 and h[-2]['type'] in ('hora','ryukyoku'))
  for x in h:
   for k in ('actor','target'):
    if k in x:require(x[k] in range(4))
  d,_=build_wall(h,r.get('decks',{}).get(str(j)))
  require(all(type(x) is int for x in d))
  e,_=replay(h,d,rule=r.get('rule','tenhou'))
  terms=[x for x in h if x['type'] in ('hora','ryukyoku')]
  require(len(terms)==len(res['events']) and e.done())
  for i,x in enumerate(terms):require(rot(x['deltas'])==res['events'][i]['deltas'])
  require(len(res['scores'])==4 and all(type(x) is int for x in res['scores']))
  if j+1<len(hands):require(res['scores']==rot(hands[j+1][0]['scores']),'局间分数不连续')
 for f in r['frames']:
  v=f['view'];j=v['handNo']
  require(0<=j<len(hands) and 2<=f['at']<=len(hands[j]) and f['chosen'] in v['options'])
  require(len(v['cards'])<=14 and set(v['cards'])<=tiles)
  for k in ('scores','sizes','rivers','melds','reach'):require(len(v[k])==4)
  for key in v['options']:require(re.fullmatch('[a-zA-Z0-9_,:]+',key))
 return r
def restore(q,folder,archived,live,atomic):
 try:
  r=unpack(q);i=r['id']
  require(i not in live,'仍在对局或分析中')
  try:f=archived(i)
  except ValueError:f=None
  if f:
   old=json.loads(f.read_text('utf8'))
   require(old.get('events')==r['events'] and old.get('seat',0)==r.get('seat',0),'同编号但内容不同，已保留本地记录')
   return dict(id=i,status='duplicate')
  validate(r)
  dest=folder/(i+'.json')
  require(not dest.exists())
  atomic(dest,r)
  return dict(id=i,status='added')
 except Exception as exc:
  if type(exc) is ValueError and str(exc) in ['牌谱校验失败','同编号但内容不同，已保留本地记录','局间分数不连续','仍在对局或分析中']:raise
  raise ValueError('内容不完整或与雀研格式不兼容，未替换记录') from exc

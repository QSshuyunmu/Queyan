from pathlib import Path
import os,sys,json,time,webbrowser,traceback,urllib.request
from http.server import BaseHTTPRequestHandler,HTTPServer
from socketserver import TCPServer
APP=Path(__file__).resolve().parent
os.chdir(APP)
sys.dont_write_bytecode=True
os.environ['OMP_NUM_THREADS']='1'
port=int(os.environ.get('DOJO_PORT','18687'))
addr='127.0.0.1:'+str(port)
url='http://'+addr
folder=Path(os.environ.get('DOJO_SAVE',str(Path(os.getenv('LOCALAPPDATA',APP))/'Queyan'/'records')));folder.mkdir(exist_ok=True)
savepath=folder/'active.json'
def atomic(dest,obj):
 tmp=dest.with_suffix('.tmp')
 tmp.write_text(json.dumps(obj,ensure_ascii=False,separators=(',',':'),allow_nan=False),encoding='utf8')
 os.replace(tmp,dest)
pending={}
pending_dir=folder/'pending'
def snapshot(g):
 return dict(id=g.id,seed=g.seed,seat=g.seat,bots=g.bots,sources={f["seq"]:f["inputSource"] for f in g.frames if "inputSource" in f},actions=g.choices,hold=g.hold,seq=g.seq,done=g.e.done(),errors=g.botErrors)
def save():
 atomic(savepath,snapshot(m))
def rebuild(a):
 g=Match(a['seed'],seat=a.get('seat',0),bots=a.get('bots','ABC'));g.id=a['id'];g.enabled=False
 for x in a['actions']:
  if g.hold:g.step()
  g.step(replay={int(i):k for i,k in x.items()})
 if not a['hold'] and g.hold:g.step()
 assert g.seq==a['seq'] and g.e.done()==a['done']
 for f in g.frames:
  source=a.get('sources',{}).get(str(f['seq']))
  if source in ('manual','auto'):f['inputSource']=source
 g.botErrors=a['errors'];g.enabled=True
 if a['actions']:g.queue()
 return g
def restore():
 global m
 if savepath.exists():
  a=json.loads(savepath.read_text(encoding='utf8'))
  if not a['done'] or not (folder/(a['id']+'.json')).exists():m=rebuild(a)
 for path in pending_dir.glob('*.json'):
  if (folder/path.name).exists() or (m and path.stem==m.id):continue
  a=json.loads(path.read_text('utf8'))
  if a['done'] and a['id']==path.stem:pending[a['id']]=rebuild(a)
def donefile(g):
 return folder/(g.id+'.json')
def store():
 for g in [*pending.values(),m]:
  if not g or not g.e.done() or g.collect():continue
  if not donefile(g).exists():
   events=[dict(g.log[0],names=g.names)]+g.log[1:]
   atomic(donefile(g),dict(id=g.id,seat=g.seat,decks=g.decks,frames=g.frames,results=g.results,events=events,errors=g.botErrors,at=int(time.time())))
   try:
    from pxr_review import CONFIG,review
    if CONFIG.is_file():review(folder,json.loads(donefile(g).read_text('utf8')))
   except Exception:traceback.print_exc()
  if pending.pop(g.id,None):(pending_dir/(g.id+'.json')).unlink(missing_ok=True)
def past():
 return sorted([x.stem for x in folder.glob('*.json') if x!=savepath],key=lambda k:(folder/(k+'.json')).stat().st_mtime,reverse=True)
catalog_cache={}
def detail(i):
 if i not in catalog_cache:
  try:
   f=folder/(i+'.json')
   d=json.loads(f.read_text('utf8'))
   end=d['results'][-1]
   catalog_cache[i]=dict(at=d.get('at') or int(f.stat().st_mtime),rank=end['ranks'][0],points=end['scores'][0],seat=d.get('seat',0),hands=len(d['results']))
  except (ValueError,KeyError,IndexError,OSError,TypeError):return None
 return catalog_cache[i]
def archive_paths():
 yield 'Rhythm',folder
def archive_index():
 seen=set();items=[];unfinished=[]
 for source,directory in archive_paths():
  if not directory.is_dir():continue
  for f in directory.glob('*.json'):
   key=f.stem
   if len(key)!=12 or any(c not in '0123456789abcdef' for c in key) or key in seen or f.is_symlink():continue
   st=f.stat();seen.add(key)
   items.append(dict(id=key,source=source,version=str(st.st_mtime_ns)+'-'+str(st.st_size),at=int(st.st_mtime)))
  checkpoint=directory/'active.json'
  if checkpoint.exists():
   try:
    snap=json.loads(checkpoint.read_text('utf8'))
    if snap['id'] not in seen:unfinished.append(dict(source=source,done=snap['done'],seq=snap['seq']))
   except (OSError,ValueError,KeyError,TypeError):pass
 from pxr_review import CONFIG,VERSION
 return dict(pxr=CONFIG.is_file() or (folder/VERSION).is_dir(),items=sorted(items,key=lambda r:r['at']),unfinished=unfinished,pending=len(pending),sample=(APP/'sample.json').exists())
def archived(i):
 if not isinstance(i,str) or len(i)!=12 or any(c not in '0123456789abcdef' for c in i):raise ValueError('无效的牌谱编号')
 for _,directory in archive_paths():
  file=directory/(i+'.json')
  if file.is_file() and not file.is_symlink():return file
 raise ValueError('该牌谱尚未开放复盘')
sparring={}
coach=None
from concurrent.futures import ThreadPoolExecutor
analysis_lane=ThreadPoolExecutor(max_workers=1)
coach_pxr_lane=ThreadPoolExecutor(max_workers=1)
continuations={}
coach_pxr_jobs={}
def coach_pxr_result(cid,seq):
 from pxr_review import CONFIG,run_batch
 if not CONFIG.is_file():return dict(state='off')
 if not coach or coach.id!=cid or coach.seq!=seq:return dict(state='stale')
 token=(cid,seq)
 job=coach_pxr_jobs.get(token)
 if job is None:
  for old,task in list(coach_pxr_jobs.items()):
   if old!=token:task.cancel();coach_pxr_jobs.pop(old,None)
  raw=coach.coach_pxr_raw()
  if not raw:return dict(state='stale')
  job=coach_pxr_lane.submit(lambda r=raw:run_batch([r])[0][0])
  coach_pxr_jobs[token]=job
 if not job.done():return dict(state='pending')
 try:return dict(state='ready',row=job.result())
 except Exception:
  coach_pxr_jobs.pop(token,None)
  traceback.print_exc()
  return dict(state='error')
def call_result(i,idx,tracks='ABC'):
 from handlab import follow_calls
 if not isinstance(tracks,str) or not tracks or len(tracks)>4 or any(x not in 'ABCP' for x in tracks):raise ValueError('Invalid reviewers')
 tracks=''.join(b for b in 'ABCP' if b in tracks)
 token=(i,idx,tracks)
 if token not in continuations:
  for old,task in list(continuations.items()):
   if task.cancel() or (task.done() and len(continuations)>256):continuations.pop(old)
  continuations[token]=analysis_lane.submit(follow_calls,read_archive(i),idx,tracks,folder)
 job=continuations[token]
 if not job.done():return {'working':True}
 try:return job.result()
 except Exception:
  continuations.pop(token,None)
  raise
def read_archive(i):
 from handlab import recover
 f=APP/'sample.json' if i=='sample' else archived(i)
 data=json.loads(f.read_text('utf8'))
 if i!='sample' and not data.get('decks'):
  wallpath=folder/'wallbank'/(i+'.json')
  if wallpath.exists():data['decks']=json.loads(wallpath.read_text('utf8'))
  else:
   walls=recover(f,data)
   if walls:
    wallpath.parent.mkdir(exist_ok=True)
    atomic(wallpath,walls)
    data['decks']=walls
 return data
def api(path,q):
 global m,coach
 store()
 if path=='coach_state':
  from pxr_review import CONFIG
  return dict(game=coach.status() if coach else None,pxr=CONFIG.is_file())
 if path=='coach_new':
  old=coach
  fresh=Match(review=False,bots=q.get('bots','ABC'),coach=True)
  coach=fresh
  coach_pxr_jobs.clear()
  if old:old.abandon()
  from pxr_review import CONFIG
  return dict(game=coach.status(),pxr=CONFIG.is_file())
 if path=='coach_step':
  if not coach or coach.id!=q['id'] or coach.seq!=q['seq']:raise ValueError('学习局进度已变化，请重开或刷新')
  coach.step(q.get('key'))
  return coach.status()
 if path=='coach_pxr':
  return coach_pxr_result(q.get('id'),q.get('seq'))
 if path=='coach_drop':
  if coach:coach.abandon();coach=None
  coach_pxr_jobs.clear()
  return {}
 if path=='study':
  from review_edits import commit
  data=commit(folder,q)
  return data
 if path=='portable':
  from vault import pack
  data=read_archive(q['id'])
  return pack(data)
 if path=='export_tenhou6':
  from tenhou6 import export_tenhou6
  data=read_archive(q['id'])
  obj=export_tenhou6(data)
  return dict(data=obj,filename=f"queyan-{q['id']}-tenhou6.json")
 if path=='ext_preview':
  from tenhou6 import preview_external
  return preview_external(text=q.get('text'),url=q.get('url'))
 if path=='ext_import':
  from tenhou6 import start_import_external
  return start_import_external(q.get('token'),q.get('seat',0),folder,atomic)
 if path=='ext_import_status':
  from tenhou6 import poll_import_external
  return poll_import_external(q.get('job'))
 if path=='restore':
  from vault import restore as restore_entry
  return restore_entry(q,folder,archived,set(pending)|({m.id} if m and not m.e.done() else set()),atomic)
 if path=='history':return archive_index()
 if path=='catalog':
  ids=past()
  return dict(past=ids,details={i:detail(i) for i in ids},pending=list(pending),sample=(APP/'sample.json').exists())
 if path=='state':
  return dict(game=m.status() if m else None,past=past(),pending=list(pending),sample=(APP/'sample.json').exists())
 if path=='timeline':
  from handlab import timeline
  return timeline(read_archive(q['id']),q['hand'])
 if path in ('inspect','continuation','train'):
  from handlab import enrich,follow_calls,practice
  if path=='continuation':return call_result(q['id'],q['index'],q.get('tracks','ABC'))
  if path=='inspect' and (q['id'] in pending or (m and m.id==q['id'] and m.e.done() and not donefile(m).exists())):
   g=pending.get(q['id'],m)
   return dict(pending=len(g.jobs),total=len(g.results)*3)
  raw=read_archive(q['id'])
  if path=='inspect':
   from pxr_review import review
   try:status=review(folder,raw) if q['id']!='sample' else dict(state='off')
   except Exception:
    traceback.print_exc()
    status=dict(state='error')
   if q.get('pxrOnly'):return status
   raw['pxr']=status
   return enrich(raw)
  g=practice(raw,q['index']);g.undoStack=[];g.branchLog=[]
  if len(sparring)>=3:sparring.pop(next(iter(sparring))).close()
  sparring[g.id]=g
  return dict(g.status(),original=g.isOriginal,branchLog=[])
 if path in ('trainstep','drop','undo'):
  from handlab import training_state,undo_training,advance_training
  g=sparring.get(q['id'])
  if path=='drop':
   if g:sparring.pop(g.id).close()
   return {}
  if path=='undo' and g and q['seq']==g.seq:
   u=undo_training(g);del sparring[g.id];sparring[u.id]=u
   return training_state(u)
  if not g or q['seq']!=g.seq or g.hold:raise ValueError('重打已结束或进度已变化')
  return advance_training(g,q.get('key'))
 if path=='restart':
  if not m or m.id!=q.get('id') or m.seq!=q.get('seq') or m.e.done():
   raise ValueError('牌局已变化或半庄已结束，请刷新后再试。')
  old=m
  fresh=Match(bots=q.get('bots',old.bots))
  try:
   status=fresh.status()
   atomic(savepath,snapshot(fresh))
  except Exception:
   fresh.abandon()
   raise
  m=fresh
  old.abandon()
  return status
 if path=='new':
  if not m and savepath.is_file():
   prior=json.loads(savepath.read_text('utf8'))
   if prior.get('done') and (folder/(prior['id']+'.json')).is_file():read_archive(prior['id'])
  if m and not m.e.done():raise ValueError('先完成当前半庄')
  if m and not donefile(m).exists():
   pending_dir.mkdir(exist_ok=True)
   atomic(pending_dir/(m.id+'.json'),snapshot(m))
   pending[m.id]=m
  m=Match(bots=q.get('bots','ABC'));save();return m.status()
 if path=='step':
  if not m or m.id!=q['id'] or m.seq!=q['seq']:raise ValueError('进度已变化，请刷新页面')
  count=len(m.frames)
  m.step(q.get('key'))
  if len(m.frames)>count and q.get('inputSource') in ('auto','manual'):
   m.frames[-1]['inputSource']=q['inputSource']
  save();store();return m.status()
 if path=='report':
  i=q['id']
  if i=='sample':f=APP/'sample.json'
  elif i in pending or (m and m.id==i and m.e.done() and not donefile(m).exists()):
   g=pending.get(i,m)
   return dict(pending=len(g.jobs),total=len(g.results)*3)
  else:f=archived(i)
  raw=json.loads(f.read_text(encoding='utf8'))
  from pxr_review import review
  if i!='sample':
   try:raw['pxr']=review(folder,raw)
   except Exception:
    traceback.print_exc()
    raw['pxr']=dict(state='error')
  return raw
 raise ValueError('unsupported')
class Handler(BaseHTTPRequestHandler):
 timeout=1.5
 def log_message(self,*a):pass
 def sendb(self,data,typ='application/json',status=200):
  if not isinstance(data,bytes):data=json.dumps(data,ensure_ascii=False,allow_nan=False).encode()
  self.send_response(status)
  self.send_header('Content-Type',typ+';charset=utf-8');self.send_header('Content-Length',str(len(data)))
  self.send_header('Cache-Control','no-store');self.send_header('X-Frame-Options','DENY')
  self.end_headers()
  try:self.wfile.write(data)
  except OSError:pass
 def do_GET(self):
  Handler.last=time.monotonic()
  if self.path=='/three.min.js' and self.headers.get('Host')==addr:return self.sendb((APP/'three.min.js').read_bytes(),'application/javascript')
  if self.headers.get('Host')!=addr:return self.send_error(403)

  if self.path=='/ping':return self.sendb({'app':'queyan-public-1'})
  if self.path=='/favicon.ico':return self.sendb((APP/'jade.ico').read_bytes(),'image/x-icon')
  if self.path=='/':
   return self.sendb((APP/'live.html').read_bytes(),'text/html')
  return self.send_error(404)
 def do_POST(self):
  Handler.last=time.monotonic()
  if self.headers.get('Host')!=addr or self.headers.get('Origin')!=url or self.headers.get('X-Dojo')!='1':return self.send_error(403)
  try:
   n=int(self.headers.get('Content-Length',0))
   if n<2 or n>(16777216 if self.path in ('/restore','/study','/ext_preview') else 4096):raise ValueError('invalid length')
   self.sendb(api(self.path[1:],json.loads(self.rfile.read(n))))
  except ValueError as ex:self.sendb({'error':str(ex)},status=409)
  except Exception:
   traceback.print_exc();self.sendb({'error':'牌局未能推进，刷新可重新读取已保存进度。'},status=500)
def own_records():
 import msvcrt
 lock=open(folder/'.queyan.lock','a+b')
 try:msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
 except OSError:
  lock.close()
  raise RuntimeError('Close the other Queyan window before using this folder.')
 return lock
def main():
 global m,Match
 m=None
 try:
  ping=urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url+'/ping',timeout=3)
  if json.load(ping).get('app')=='queyan-public-1':
   if '--quiet' not in sys.argv:webbrowser.open(url)
   return
 except Exception:pass
 guard=own_records()
 from core import Match
 restore()
 with HTTPServer(('127.0.0.1',port),Handler) as server:
  if '--quiet' not in sys.argv:webbrowser.open(url)
  print('ready',url,flush=True)
  server.timeout=.8
  until=time.monotonic()+10800
  while True:
   server.handle_request();store()
   if time.monotonic()>until and time.monotonic()-getattr(Handler,'last',0)>7200:break
if __name__=='__main__':
 if '--quiet' not in sys.argv:
  sys.stdout=sys.stderr=open(folder.parent/'runtime.log','a',encoding='utf8',buffering=1)
 try:main()
 except Exception:
  traceback.print_exc()
  if '--quiet' not in sys.argv:
   import ctypes
   language=ctypes.windll.kernel32.GetUserDefaultUILanguage() & 1023
   msg={4:'启动失败，请检查 runtime.log 中的运行环境说明。',17:'起動に失敗しました。runtime.log を確認してください。'}.get(language,'Startup failed. Check runtime.log for details.')
   ctypes.windll.user32.MessageBoxW(None,msg,'雀研' if language in (4,17) else 'Queyan',16)
  else:raise

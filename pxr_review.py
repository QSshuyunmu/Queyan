"""Local PxR review cache and optional offline backfill."""
import hashlib, json, os, subprocess, sys, threading, uuid
from pathlib import Path
def prepare(raw):
    seat=raw.get('seat',0)
    lines=[json.dumps({'type':'start_game','id':seat})]
    hands=[]
    for event in raw['events']:
        e=event.copy()
        t=e['type']
        if t=='start_game':continue
        if t=='start_kyoku':
            hands.append(len(lines))
            e['tehais']=[h if i==seat else ['?']*13 for i,h in enumerate(e['tehais'])]
        if t=='tsumo' and e['actor']!=seat:e['pai']='?'
        e.pop('ura_markers',None)
        lines.append(json.dumps(e,separators=(',',':')))
    last=0
    rows=[]
    for f in raw['frames']:
        v=f['view']
        end=hands[v['handNo']]+f['at']-1
        if not last<end<=len(lines):raise ValueError('invalid event index')
        rows.append((seat,lines[last:end],v['options'],v['cards'][-1] if v['drawn'] else None))
        last=end
    return rows

APP=Path(__file__).resolve().parent
VERSION="pxr-7m-v1.2-api1.0.1-r1"
CONFIG=Path(os.environ.get('LOCALAPPDATA',Path.home()))/'Queyan'/'pxr-enabled'
def location(folder,raw):
    relevant=(raw.get('seat',0),raw['events'],[(f['at'],f['view']['handNo'],f['view']['options']) for f in raw['frames']])
    digest=hashlib.sha256(json.dumps(relevant,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    return folder/VERSION/(digest+'.json')

def check(raw,scores):
    if len(scores)!=len(raw['frames']):raise ValueError('wrong frame count')
    for f,d in zip(raw['frames'],scores):
        if not d or not d.keys()<=f['view']['options'].keys() or any(not 0<=p<=1 for p in d.values()) or abs(sum(d.values())-1)>1e-5:
            raise ValueError('invalid PxR result')
    return scores

NATIVE=CONFIG.parent/'pxr-win-101'
PYTHON=NATIVE/'env'/'Scripts'/'python.exe'
_native_lock=threading.Lock()
_child=None

def native_run(data):
    global _child
    with _native_lock:
        if _child is None or _child.poll() is not None:
            with (NATIVE/'inference.log').open('ab') as log:
                _child=subprocess.Popen([str(PYTHON),'-I','-B',str(APP/'pxr_worker.py'),str(NATIVE/'pxr_7M_v1.2.pt')],
                    cwd=APP,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=log,
                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        deadline=threading.Timer(900,_child.kill)
        deadline.daemon=True
        deadline.start()
        try:
            _child.stdin.write(data)
            _child.stdin.flush()
            reply=_child.stdout.readline()
            if not reply:raise RuntimeError('PxR stopped. See '+str(NATIVE/'inference.log'))
            return json.loads(reply)
        except Exception:
            _child.kill()
            _child=None
            raise
        finally:deadline.cancel()

def run_batch(games):
    cmd=['wsl.exe','--exec','bash','-c','export OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=2; D="$HOME/.local/share/queyan-pxr"; exec "$D/env/bin/python" -B pxr_worker.py "$D/pxr_7M_v1.2.pt"']
    data=json.dumps([prepare(g) for g in games],separators=(',',':')).encode()+b'\n'
    if CONFIG.is_file() and CONFIG.read_text('utf8').strip()=='native':
        result=native_run(data)
    else:
        result=wsl_run(cmd,data)
    if len(result)!=len(games):raise ValueError('wrong match count')
    return [check(g,d) for g,d in zip(games,result)]

def wsl_run(cmd,data):
    p=subprocess.run(cmd,cwd=APP,input=data,capture_output=True,timeout=900,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if p.returncode:raise RuntimeError(p.stderr.decode('utf8','replace')[-1100:])
    return json.loads(p.stdout)

def write(path,scores):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.'+uuid.uuid4().hex+'.tmp')
    tmp.write_text(json.dumps(scores,allow_nan=False,separators=(',',':')),'utf8')
    tmp.replace(path)

def backfill(folder,dirs):
    jobs={}
    for directory in dirs:
        for p in directory.glob('????????????.json'):
            if not all(c in '0123456789abcdef' for c in p.stem) or p.is_symlink():continue
            g=json.loads(p.read_text('utf8'))
            if not g.get('results') or g['events'][-1]['type']!='end_game':continue
            path=location(folder,g)
            if path.exists():
                try:
                    check(g,json.loads(path.read_text('utf8')))
                    continue
                except (ValueError,TypeError,AttributeError,OSError):pass
            jobs[path]=g
    print('pending',len(jobs),'frames',sum(len(g['frames']) for g in jobs.values()),flush=True)
    def process(batch):
        try:
            scores=run_batch([g for _,g in batch])
        except Exception as e:
            print('error',len(batch),str(e)[-650:],flush=True)
            if len(batch)==1:raise
            m=len(batch)//2
            process(batch[:m]);process(batch[m:]);return
        for (path,g),d in zip(batch,scores):write(path,d)
        print('saved',len(batch),sum(map(len,scores)),flush=True)
    for i in range(0,len(jobs),32):process(list(jobs.items())[i:i+32])

# Optional review only. One background process at a time, never block a game.
_lock=threading.Lock()
_queue={}
_errors=set()

def _work():
    while True:
        with _lock:
            if not _queue:return
            path=next(iter(_queue))
            raw=_queue[path]
        try:
            write(path,run_batch([raw])[0])
        except Exception as exc:
            with _lock:_errors.add(path)
            print('PxR:',str(exc)[-500:],file=sys.stderr)
        finally:
            with _lock:
                _queue.pop(path,None)
                if not _queue:return

def review(folder,raw):
    path=location(folder,raw)
    if path.exists():
        try:return dict(state='ready',rows=check(raw,json.loads(path.read_text('utf8'))))
        except (ValueError,TypeError,AttributeError,OSError):pass
    if not CONFIG.is_file():return dict(state='off')
    with _lock:
        if path in _errors:return dict(state='error')
        if path not in _queue:
            start=not _queue
            _queue[path]=raw
            if start:threading.Thread(target=_work,daemon=True).start()
    return dict(state='pending')

if __name__=='__main__':
    home=Path(os.environ.get('DOJO_SAVE',Path(os.environ['LOCALAPPDATA'])/'Queyan'/'records'))
    paths=list(map(Path,sys.argv[1:])) or [home]
    if not paths[0].is_dir():raise SystemExit('No records directory')
    backfill(paths[0],paths)

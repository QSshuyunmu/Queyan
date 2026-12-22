"""Local immutable review edits. Store concurrent versions of a note, never silently discard them."""
import json,re,time,uuid,os
from pathlib import Path
ID=re.compile(r'[0-9a-f]{12}-[0-9]{1,6}')
def valid(ch):
 return isinstance(ch,dict) and all(k.partition(':')[0] in ('star','todo','notes','mark') and ID.fullmatch(k.partition(':')[2]) and (isinstance(v,str) and len(v)<=160000 if k.startswith('notes:') else type(v) is bool) for k,v in ch.items())
def commit(folder,q):
 folder=folder/'study'
 folder.mkdir(exist_ok=True)
 if not valid(q.get('changes',{})):raise ValueError('标记格式错误')
 token=q.get('token','')
 if not re.fullmatch('[0-9a-f]{32}',token):raise ValueError('无效标识')
 entries={}
 for f in folder.glob('*.json'):
  packet=json.loads(f.read_text('utf8'))
  for k,v in packet['changes'].items():
   entries.setdefault(k,[]).append((packet['clock'],f.stem,v,packet['parents'].get(k,[])))
 data={};versions={}
 for k,values in entries.items():
  dead={p for _,_,_,ps in values for p in ps}
  tips=sorted(a for a in values if a[1] not in dead)
  if not tips:continue
  versions[k]=[a[1] for a in tips]
  if k.startswith('notes:'):data[k]='\n\n—— 另一端的笔记 ——\n\n'.join(dict.fromkeys(a[2] for a in tips if a[2]))
  else:data[k]=tips[-1][2]
 changed={k:v for k,v in q.get('changes',{}).items() if data.get(k)!=v}
 target=folder/(token+'.json')
 if changed and not target.exists():
  parents={}
  for k in changed:
   prior=q.get('base',{}).get(k,[])
   if not isinstance(prior,list):raise ValueError('版本格式错误')
   parents[k]=[p for p in prior if p in versions.get(k,[])]
  tmp=target.with_suffix('.tmp')
  tmp.write_text(json.dumps(dict(changes=changed,parents=parents,clock=time.time_ns())),encoding='utf8')
  os.replace(tmp,target)
  return commit(folder.parent,dict(token=token))
 return dict(data=data,versions=versions)

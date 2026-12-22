"""Install the pinned upstream release locally. Do not commit the runtime directory."""
import hashlib,io,os,sys,urllib.request,zipfile,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parent/'.runtime'
URL='https://github.com/nanomena/mikiri/releases/download/v2612/'
BINDING='https://raw.githubusercontent.com/nanomena/mikiri/05481ce19ef2c0ad3bc366204fa2584005a33796/bindings/python/mikiri/runtime.py'
def get(url,sha):
    print('Downloading',url.rsplit('/',1)[-1],flush=True)
    with urllib.request.urlopen(url,timeout=90) as r:
        data=r.read(64000000)
    if hashlib.sha256(data).hexdigest()!=sha:
        raise ValueError('Checksum mismatch: '+url)
    return data
def put(name,data):
    dest=ROOT/name
    dest.parent.mkdir(exist_ok=True,parents=True)
    if dest.exists() and dest.read_bytes()==data:return
    with tempfile.NamedTemporaryFile(dir=dest.parent,delete=False) as fp:
        fp.write(data)
    os.replace(fp.name,dest)
def main():
    if sys.platform!='win32' or sys.maxsize<2**32:
        raise SystemExit('This preview supports Windows x64 only')
    z=get(URL+'Mikiri-2612-win-x64.zip','07421c270583463349ce7e20b0ec4358b713fd714bf07536cb8a0a32977876fa')
    with zipfile.ZipFile(io.BytesIO(z)) as pkg:
        for k in ['LICENSE','libmikiri_c.dll','mikiri.json']:
            put('bin/'+k,pkg.read('Mikiri-2612-win-x64/'+k))
    put('code/mikiri_runtime.py',get(BINDING,'dee27a1eaDeDda967d0d2c8c085b30cdd274e48dd37e21fa7494edcb8d62923c'.lower()))
    put('weights/MODEL-LICENSE.txt',get(URL+'MODEL-LICENSE.txt','b11e4bdff0567412fb02aa0825bf3b4ffed9e3bde3f2703544c394a20b8e2f3b'))
    put('weights/riichi-4p-2612.safetensors',get(URL+'riichi-4p-2612.safetensors','00c647edef44bccef45b5df36ee5f2181fc6070bd26253968461dcb3892bae04'))
    print('Mikiri v2612 installed.')
if __name__=='__main__':main()

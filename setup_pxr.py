"""Install Queyan's inference-only PxR adapter without touching the game environment."""
import argparse, hashlib, os, subprocess, sys, tempfile, urllib.request, venv, zipfile
from pathlib import Path
from pxr_review import APP, CONFIG, NATIVE, PYTHON, native_run

BUNDLE_SHA='082ccb81e7892f96220752a2e13700439000a039d02c83f547fe9dd290d560dd'
MODEL_SHA='4a1245db306cc0b650e9608cbb4c304ef03dde72ecaa6dfb708b65a0fb747924'
MODEL='pxr_7M_v1.2.pt'
URL='https://github.com/ShintaroMinami/pxr-mahjong/releases/download/models/'+MODEL
def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def install():
    if sys.platform!='win32' or sys.version_info[:2]!=(3,11) or sys.maxsize<2**32:
        raise SystemExit('Use 64-bit Windows Python 3.11')
    bundle=APP/'pxr-win311.zip'
    if sha(bundle)!=BUNDLE_SHA:raise ValueError('PxR runtime checksum failed')
    NATIVE.mkdir(exist_ok=True,parents=True)
    weight=NATIVE/MODEL
    if not weight.exists() or sha(weight)!=MODEL_SHA:
        print('Downloading PxR 7M v1.2 by Shintaro Minami (CC BY-NC 4.0)',flush=True)
        with urllib.request.urlopen(URL,timeout=150) as response:
            data=response.read(30000000)
        if hashlib.sha256(data).hexdigest()!=MODEL_SHA:raise ValueError('Weight checksum failed')
        with tempfile.NamedTemporaryFile(dir=NATIVE,delete=False) as f:f.write(data)
        os.replace(f.name,weight)
    if not PYTHON.exists():venv.create(NATIVE/'env',with_pip=True)
    pip=[str(PYTHON),'-I','-m','pip','install','--disable-pip-version-check','--only-binary=:all:','--timeout','150']
    subprocess.run(pip+['riichienv==0.4.8','numpy==2.4.6'],check=True)
    subprocess.run(pip+['torch==2.15.0+cpu','--index-url','https://download.pytorch.org/whl/cpu'],check=True)
    with zipfile.ZipFile(bundle) as z:z.extractall(NATIVE/'env/Lib/site-packages')
    if native_run(b'[]\n')!=[]:raise RuntimeError('PxR smoke test failed')
    CONFIG.write_text('native',encoding='utf8')
    print('PxR 7M v1.2 ready. Restart Queyan to use four reviewers.')

if __name__=='__main__':
    parser=argparse.ArgumentParser(description='PxR weights by Shintaro Minami. Non-commercial use only. See PXR.md.')
    flags=parser.add_mutually_exclusive_group(required=True)
    flags.add_argument('--accept-cc-by-nc',action='store_true')
    flags.add_argument('--disable',action='store_true')
    args=parser.parse_args()
    if args.disable:
        CONFIG.unlink(missing_ok=True)
        print('Future PxR jobs disabled. Existing results retained.')
    else:install()

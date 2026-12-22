"""Optional Windows/WSL setup. Run from the Queyan source directory."""
import argparse
import subprocess
from pxr_review import CONFIG,run_batch

SETUP = r"""set -eu
export PATH="$HOME/.local/bin:$PATH"
mkdir -p ~/.local/share/queyan-pxr
cd ~/.local/share/queyan-pxr
python3 - <<'PY'
import urllib.request as u, json,zipfile,hashlib,io
from pathlib import Path
p=Path('pxr_7M_v1.2.pt')
if not p.exists():
    data=u.urlopen('https://github.com/ShintaroMinami/pxr-mahjong/releases/download/models/'+p.name,timeout=120).read()
    if hashlib.sha256(data).hexdigest()!='4a1245db306cc0b650e9608cbb4c304ef03dde72ecaa6dfb708b65a0fb747924':
        raise SystemExit('Bad weight checksum')
    p.write_bytes(data)
if Path('uv').exists():raise SystemExit(0)
j=json.load(u.urlopen('https://pypi.org/pypi/uv/0.14.0/json'))
w=next(w for w in j['urls'] if 'manylinux' in w['filename'] and 'x86_64' in w['filename'])
d=u.urlopen(w['url']).read();assert hashlib.sha256(d).hexdigest()==w['digests']['sha256']
z=zipfile.ZipFile(io.BytesIO(d));open('uv','wb').write(z.read(next(n for n in z.namelist() if n.endswith('/uv'))))
PY
chmod +x uv
export UV_SYSTEM_CERTS=true UV_HTTP_TIMEOUT=160
test -x env/bin/python || ./uv venv --python 3.12 env
./uv pip install --python env/bin/python torch==2.15.0 --index https://download.pytorch.org/whl/cpu
./uv pip install --python env/bin/python pxr-mahjong==1.0.1 --find-links https://shintarominami.github.io/pxr-mahjong --index https://download.pytorch.org/whl/cpu
"""

if __name__ == '__main__':
    parser=argparse.ArgumentParser(description='PxR model by ShintaroMinami. Non-commercial use. See PXR.md.')
    flags=parser.add_mutually_exclusive_group(required=True)
    flags.add_argument('--accept-cc-by-nc',action='store_true')
    flags.add_argument('--disable',action='store_true')
    args=parser.parse_args()
    if args.disable:
        CONFIG.unlink(missing_ok=True)
        print('PxR background inference disabled. Existing results retained.')
    else:
        subprocess.run(['wsl.exe','--exec','bash','-s'],input=SETUP.encode(),check=True)
        run_batch([])
        CONFIG.parent.mkdir(parents=True,exist_ok=True)
        CONFIG.write_text('enabled',encoding='utf8')
        print('PxR 7M v1.2 ready')

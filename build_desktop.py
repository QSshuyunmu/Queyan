"""Build with Python 3.11 x64 on Windows. Run setup.cmd once first."""
from pathlib import Path
import shutil, subprocess, hashlib, os, urllib.request, zipfile, argparse
src=Path(__file__).resolve().parent
ap=argparse.ArgumentParser()
ap.add_argument('--cache',type=Path,default=src/'build')
ap.add_argument('--deps',type=Path,default=src)
ap.add_argument('--test',action='store_true')
args=ap.parse_args()
cache=args.cache.resolve()
dest=cache/('trial' if args.test else 'app')
dest.mkdir(exist_ok=True,parents=True)
def package(file,url,sha):
    f=cache/file
    if not f.exists():
        with urllib.request.urlopen(url,timeout=90) as r:
            content=r.read()
        if hashlib.sha256(content).hexdigest()!=sha:raise ValueError(file)
        f.write_bytes(content)
    if hashlib.sha256(f.read_bytes()).hexdigest()!=sha:raise ValueError(file)
    return zipfile.ZipFile(f)
with package('sdk.zip','https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.2903.40/microsoft.web.webview2.1.0.2903.40.nupkg','ef128016dd1e51c59178c827ed5b8aa3322c57afa8675d930f8109505542ad74') as z:
    for name in ['build/native/x64/WebView2Loader.dll','lib/net462/Microsoft.Web.WebView2.Core.dll','lib/net462/Microsoft.Web.WebView2.WinForms.dll','LICENSE.txt']:
        (dest/('WebView2-LICENSE.txt' if name=='LICENSE.txt' else Path(name).name)).write_bytes(z.read(name))
py=dest/'python'
with package('py.zip','https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip','009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b') as z:
    z.extractall(py)
(py/'python311._pth').write_text('python311.zip\n.\n..\n','ascii')
site=args.deps/'.venv/Lib/site-packages'
for name in ['numpy','numpy.libs','riichienv','numpy-2.4.6.dist-info','riichienv-0.4.12.dist-info']:
    shutil.copytree(site/name,py/name,dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__','tests','*.pyi'))
for file in ('bin/LICENSE','bin/libmikiri_c.dll','bin/mikiri.json','code/mikiri_runtime.py','weights/riichi-4p-2612.safetensors','weights/MODEL-LICENSE.txt'):
    target=dest/'.runtime'/file
    target.parent.mkdir(parents=True,exist_ok=True)
    shutil.copy2(args.deps/'.runtime'/file,target)
for name in ['core.py','serve.py','review_edits.py','vault.py','handlab.py','tenhou6.py','desktop_worker.py','pxr_review.py','pxr_worker.py','setup_pxr.py','queyan_mcp.py','MCP.md','pxr-win311.zip','PXR.md','jade.ico','LICENSE','CREDITS.txt','smoke.py']:
    shutil.copy2(src/name,dest/name)
ui=dest/'ui'
shutil.copy2(src/'DESKTOP.md',dest)
ui.mkdir(exist_ok=True)
shutil.copy2(src/'jade.ico',ui/'favicon.ico')
shutil.copy2(src/'three.min.js',ui)
html=(src/'live.html').read_text('utf8')
assert html.count('await fetch(')==2
html=html.replace('await fetch(','await window.queRequest(').replace('<head>','<head><script>'+ (src/'desktop.js').read_text('utf8')+'</script>',1)
(ui/'live.html').write_text(html,'utf8')
csc=Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
subprocess.run([str(csc),'/nologo','/target:winexe','/platform:x64','/optimize+','/codepage:65001','/win32icon:jade.ico','/out:Queyan.exe','/r:Microsoft.Web.WebView2.Core.dll','/r:Microsoft.Web.WebView2.WinForms.dll']+(['/define:TEST'] if args.test else [])+[str(src/'Queyan.cs')],cwd=dest,check=True)
subprocess.run([str(py/'python.exe'),'-B','smoke.py'],cwd=dest,check=True)
print(dest)

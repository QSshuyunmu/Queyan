"""Optional, temporary personal LAN access. Close the window to disconnect."""
import secrets,ipaddress,sys,threading,socket,http.client,os,json,time
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
ROOT=Path(__file__).resolve().parent

PORT=int(os.environ.get('DOJO_PORT','18687'))
backend='127.0.0.1:'+str(PORT)
def request(method,path,data=None):
 c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=90)
 try:
  c.request(method,path,data,{'Origin':'http://'+backend,'X-Dojo':'1','Content-Type':'application/json'})
  r=c.getresponse()
  return r.status,r.getheader('Content-Type'),r.read()
 finally:c.close()
inject=b"""<script>
(()=>{const auth=location.hash.slice(1);if(auth){sessionStorage.setItem('pair',auth);history.replaceState(null,'','/')}
const send=window.fetch.bind(window);window.fetch=(url,o={})=>{
if(new URL(url,location.href).origin===location.origin&&o.method==='POST')
o.headers={...o.headers,'X-Table':sessionStorage.getItem('pair')||''};return send(url,o)}})()
</script>"""
class Mobile(BaseHTTPRequestHandler):
 timeout=8
 def log_message(self,*a):pass
 def reply(self,status,typ,data):
  self.send_response(status);self.send_header('Content-Type',typ);self.send_header('Content-Length',str(len(data)))
  self.send_header('Cache-Control','no-store');self.send_header('Referrer-Policy','no-referrer');self.send_header('X-Frame-Options','DENY');self.end_headers();self.wfile.write(data)
 def proxy(self):
  host='%s:%s'%self.server.server_address
  if self.headers.get('Host')!=host or not ipaddress.ip_address(self.client_address[0]).is_private:return self.send_error(403)
  body=None
  if self.command=='GET':
   if self.path not in ('/','/three.min.js','/favicon.ico'):return self.send_error(404)
  else:
   if self.headers.get('Origin')!='http://'+host or not secrets.compare_digest(self.headers.get('X-Table','').encode(),self.server.key.encode()):return self.reply(403,'application/json',json.dumps(dict(error='请重新扫码连接电脑')).encode())
   if self.path not in self.server.ops:return self.send_error(403)
   n=self.headers.get('Content-Length','')
   if not n.isdigit() or len(n)>8 or not 2<=int(n)<=(16777216 if self.path=='/study' else 4096):return self.send_error(413)
   body=self.rfile.read(int(n))
  try:code,typ,data=request(self.command,self.path,body)
  except (OSError,http.client.HTTPException):return self.reply(503,'application/json',json.dumps(dict(error='请先在电脑上打开雀研')).encode())
  if self.path=='/':data=data.replace(b'<head>',b'<head>'+inject,1)
  self.reply(code,typ,data)
 do_GET=do_POST=proxy
def bridge(ip,port=18668):
 srv=ThreadingHTTPServer((ip,port),Mobile)
 srv.key=secrets.token_urlsafe(24)
 srv.ops=set('/'+i for i in 'state history catalog report new restart step study timeline inspect continuation train trainstep drop undo'.split())
 threading.Thread(target=srv.serve_forever,daemon=True).start()
 return srv
def main():
 import ctypes
 # Native windows follow the Windows display language, independent of browser profiles.
 language=ctypes.windll.kernel32.GetUserDefaultUILanguage() & 1023
 def tr(zh,en,ja):
  return {4:zh,17:ja}.get(language,en)
 import tkinter as tk
 from tkinter import messagebox
 root=tk.Tk();root.title(tr('雀研 · 手机连接','Queyan · Phone link','雀研 · スマホ接続'));root.minsize(435,535)
 root.configure(bg='#10252a');root.resizable(False,False)
 def label(s,size=11):
  w=tk.Label(root,text=s,bg='#10252a',fg='#ecf7f4',wraplength=450,font=('Microsoft YaHei',size));w.pack(pady=5);return w
 label(tr('雀研  /  手机连接','Queyan  /  Phone link','雀研  /  スマホ接続'),16)
 try:
  if json.loads(request('GET','/ping')[2]).get('app')!='queyan-public-1':raise ValueError()
 except Exception:
  messagebox.showinfo(tr('雀研','Queyan','雀研'),tr('请先关闭独立桌面版，再打开雀研网页版。','Close the desktop app and start the web version first.','デスクトップ版を閉じてブラウザ版を起動してください。'));return
 ips=list(dict.fromkeys(addr[4][0] for addr in socket.getaddrinfo(socket.gethostname(),None,socket.AF_INET) if any(ipaddress.ip_address(addr[4][0]) in ipaddress.ip_network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16'))))
 if not ips:messagebox.showinfo(tr('雀研','Queyan','雀研'),tr('没有找到局域网地址，请检查 Wi-Fi。','No local address found. Check your Wi-Fi connection.','LANアドレスが見つかりません。Wi-Fiを確認してください。'));return
 label(tr('选择与手机同一网络的电脑地址','Select the PC address on your phone’s network','スマホと同じネットワークのPCのアドレスを選択'))
 try:
  with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
   sock.connect(('192.0.2.1',9))
   first=sock.getsockname()[0]
   if first in ips:ips.remove(first);ips.insert(0,first)
 except OSError:pass
 ip=tk.StringVar(value=ips[0]);tk.OptionMenu(root,ip,*ips).pack()
 label(tr('仅限可信家庭网络 · HTTP 未加密\n扫码者可以操作当前对局和查看牌谱，请勿分享链接。','Trusted home networks only. HTTP is unencrypted.\nAnyone with the link can play and read records. Keep it private.','信頼できる家庭内LAN専用・HTTPは暗号化されません。\nリンクから操作と牌譜閲覧が可能です。共有しないでください。'),10)
 def start():
  try:srv=bridge(ip.get())
  except OSError as e:messagebox.showerror(tr('连接失败','Connection failed','接続失敗'),str(e));return
  button.destroy()
  url='http://'+ip.get()+':18668/#'+srv.key
  try:
   import qrcode
   qr=qrcode.QRCode(border=4);qr.add_data(url);qr.make()
   m=qr.get_matrix();n=len(m);scale=240//n
   canvas=tk.Canvas(root,width=n*scale,height=n*scale,bg='white',highlightthickness=0);canvas.pack()
   for y,row in enumerate(m):
    for x,b in enumerate(row):
     if b:canvas.create_rectangle(x*scale,y*scale,(x+1)*scale,(y+1)*scale,fill='black',outline='')
  except ImportError:label(tr('在手机浏览器打开下面的临时链接','Open this temporary link on your phone','スマホでこの一時リンクを開いてください'))
  value=tk.StringVar(value=url);tk.Entry(root,textvariable=value,state='readonly',width=57).pack(pady=5)
  label(tr('关闭此窗口即断开 · 请勿两端同时出牌','Close to disconnect. Use one device at a time.','閉じると切断します。同時操作はお控えください。'),10)
  root.protocol('WM_DELETE_WINDOW',root.destroy)
 button=tk.Button(root,text=tr('开启临时连接','Enable temporary access','一時接続を開始'),command=start,padx=24,pady=8);button.pack(pady=5)
 root.mainloop()
if __name__=='__main__':main()

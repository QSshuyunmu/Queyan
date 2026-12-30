"""Optional, temporary personal LAN access. Close the window to disconnect."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import atexit
import gzip
import hashlib
import http.client
import ipaddress
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import urllib.parse

ROOT = Path(__file__).resolve().parent
PORT = int(os.environ.get('DOJO_PORT', '18687'))
DEFAULT_BRIDGE_PORT = 18668
backend = '127.0.0.1:' + str(PORT)

LAN_NETWORKS = (
    ipaddress.IPv4Network('10.0.0.0/8'),
    ipaddress.IPv4Network('172.16.0.0/12'),
    ipaddress.IPv4Network('192.168.0.0/16'),
)

VIRTUAL_ADAPTER_RE = re.compile(
    r'(?:^|[^a-z0-9])('
    r'wsl\w*|hyper-v|vethernet|docker\w*|vmware\w*|vmnet\d*|virtualbox\w*|vbox\w*|'
    r'loopback|teredo|isatap|bluetooth|tailscale\w*|zerotier\w*|wireguard\w*|'
    r'wintun\w*|openvpn\w*|tap-windows|nordlynx\w*|clash\w*|mihomo\w*|sing-box|'
    r'hamachi\w*|radmin\w*|npcap\w*|utun\d*|tun\d*|wg\d*|veth\w*|br-[0-9a-f]+'
    r')(?:[^a-z0-9]|$)',
    re.IGNORECASE,
)

WIFI_ADAPTER_RE = re.compile(r'(wi-?fi|wlan|wireless|无线|無線)', re.IGNORECASE)
ETH_ADAPTER_RE = re.compile(r'(ethernet|lan|以太网|イーサネット|本地连接)', re.IGNORECASE)
IPV4_RE = re.compile(r'\b((?:\d{1,3}\.){3}\d{1,3})\b')

MOBILE_OPS = frozenset(
    '/' + op
    for op in (
        'state',
        'history',
        'records',
        'catalog',
        'report',
        'new',
        'restart',
        'step',
        'study',
        'timeline',
        'inspect',
        'continuation',
        'train',
        'trainstep',
        'drop',
        'undo',
        'coach_state',
        'coach_new',
        'coach_step',
        'coach_eval',
        'coach_pxr',
        'coach_drop',
        'ext_import_cancel',
    )
)


def is_lan_ipv4(ip_str):
    """Return True iff ip_str is a usable RFC1918 IPv4 address (never loopback/link-local/public)."""
    if not isinstance(ip_str, str):
        return False
    try:
        addr = ipaddress.IPv4Address(ip_str.strip())
    except ValueError:
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_unspecified or addr.is_multicast or addr.is_reserved:
        return False
    return any(addr in net for net in LAN_NETWORKS)


def is_virtual_adapter(name='', description=''):
    """Heuristic check for virtual/container/VPN/loopback network adapters."""
    combined = f'{name or ""} {description or ""}'
    return bool(VIRTUAL_ADAPTER_RE.search(combined))


def _is_likely_virtual_subnet(ip_str):
    """Fallback subnet heuristic when OS adapter metadata is unavailable."""
    try:
        addr = ipaddress.IPv4Address(ip_str)
    except ValueError:
        return True
    # Common VirtualBox host-only (192.168.56.0/24) and Docker default bridge (172.17.0.0/16)
    return addr in ipaddress.IPv4Network('192.168.56.0/24') or addr in ipaddress.IPv4Network('172.17.0.0/16')


def rank_lan_candidates(candidates, default_ip=None, include_virtual=False):
    """Filter and rank LAN IPv4 candidates, preferring real Wi-Fi/Ethernet adapters over virtual NICs."""
    merged = {}
    for raw in candidates:
        ip_str = (raw.get('ip') or '').strip()
        if not is_lan_ipv4(ip_str):
            continue
        name = (raw.get('name') or '').strip()
        desc = (raw.get('description') or '').strip()
        has_gateway = bool(raw.get('has_gateway'))
        virtual = raw.get('virtual')
        if virtual is None:
            virtual = is_virtual_adapter(name, desc) if (name or desc) else _is_likely_virtual_subnet(ip_str)
        existing = merged.get(ip_str)
        if existing is None:
            merged[ip_str] = {
                'ip': ip_str,
                'name': name,
                'description': desc,
                'has_gateway': has_gateway,
                'virtual': bool(virtual),
            }
        else:
            if name and not existing['name']:
                existing['name'] = name
            if desc and not existing['description']:
                existing['description'] = desc
            existing['has_gateway'] = existing['has_gateway'] or has_gateway
            if name or desc:
                existing['virtual'] = is_virtual_adapter(existing['name'], existing['description'])

    def score(item):
        ip_str = item['ip']
        name_desc = f"{item['name']} {item['description']}"
        is_default = bool(default_ip and ip_str == default_ip)
        is_wifi = bool(WIFI_ADAPTER_RE.search(name_desc))
        is_eth = bool(ETH_ADAPTER_RE.search(name_desc))
        is_192 = ip_str.startswith('192.168.')
        is_10 = ip_str.startswith('10.')
        return (
            0 if not item['virtual'] else 1,
            0 if (is_default and not item['virtual']) else 1,
            0 if item['has_gateway'] else 1,
            0 if is_wifi else (1 if is_eth else 2),
            0 if is_192 else (1 if is_10 else 2),
            0 if is_default else 1,
            ip_str,
        )

    physical = [c for c in merged.values() if not c['virtual']]
    selected = list(merged.values()) if (include_virtual or not physical) else physical
    selected.sort(key=score)
    for item in selected:
        item['label'] = f"{item['ip']} ({item['name']})" if item['name'] else item['ip']
    return selected


def _parse_windows_ipconfig(output):
    """Parse `ipconfig /all` output across zh/en/ja Windows locales."""
    results = []
    section = ''
    desc = ''
    ips = []
    has_gateway = False
    in_gateway = False

    def flush():
        if not section or not ips:
            return
        for ip_str in ips:
            results.append({
                'ip': ip_str,
                'name': section,
                'description': desc,
                'has_gateway': has_gateway,
            })

    for raw_line in output.splitlines():
        line = raw_line.rstrip()
        if not line:
            in_gateway = False
            continue
        if not line[0].isspace() and line.endswith(':'):
            flush()
            section = line[:-1].strip()
            desc = ''
            ips = []
            has_gateway = False
            in_gateway = False
            continue
        if not section:
            continue
        head, sep, tail = line.partition(':')
        is_field = bool(sep) and not (re.fullmatch(r'\s*[0-9a-fA-F]{1,4}', head) and ':' in tail)
        if is_field:
            head_low = head.lower()
            val = tail.strip()
            in_gateway = False
            if any(k in head_low for k in ('description', '描述', '説明')):
                if val:
                    desc = val
            elif 'ipv4' in head_low:
                for m in IPV4_RE.findall(val):
                    if is_lan_ipv4(m) and m not in ips:
                        ips.append(m)
            elif any(k in head_low for k in ('default gateway', '默认网关', 'デフォルト ゲートウェイ')):
                in_gateway = True
                if IPV4_RE.search(val):
                    has_gateway = True
        elif in_gateway and IPV4_RE.search(line):
            has_gateway = True
    flush()
    return results


def _windows_ipconfig_candidates():
    if os.name != 'nt':
        return []
    try:
        proc = subprocess.run(
            ['ipconfig', '/all'],
            capture_output=True,
            timeout=2.0,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        if proc.returncode != 0:
            return []
        for enc in ('utf-8', 'mbcs', 'cp936', 'cp932', 'latin-1'):
            try:
                text = proc.stdout.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = proc.stdout.decode('utf-8', errors='replace')
        return _parse_windows_ipconfig(text)
    except (OSError, subprocess.SubprocessError):
        return []


def _udp_default_ip():
    for target in (('192.0.2.1', 9), ('192.168.1.1', 80), ('10.0.0.1', 80)):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect(target)
                ip_str = sock.getsockname()[0]
                if is_lan_ipv4(ip_str):
                    return ip_str
        except OSError:
            continue
    return None


def _hostname_ipv4s():
    out = []
    try:
        for addr in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip_str = addr[4][0]
            if is_lan_ipv4(ip_str) and ip_str not in out:
                out.append(ip_str)
    except OSError:
        pass
    return out


def detect_lan_candidates(include_virtual=False):
    """Detect and rank local LAN IPv4 adapters, avoiding virtual/WSL/Docker/loopback NICs."""
    default_ip = _udp_default_ip()
    candidates = _windows_ipconfig_candidates()
    known_ips = {c['ip'] for c in candidates}
    for ip_str in _hostname_ipv4s():
        if ip_str not in known_ips:
            candidates.append({'ip': ip_str})
            known_ips.add(ip_str)
    if default_ip and default_ip not in known_ips:
        candidates.append({'ip': default_ip, 'has_gateway': True})
    return rank_lan_candidates(candidates, default_ip=default_ip, include_virtual=include_virtual)


def detect_lan_ips(include_virtual=False):
    """Return ordered list of usable local LAN IPv4 addresses."""
    return [c['ip'] for c in detect_lan_candidates(include_virtual=include_virtual)]


def select_lan_ip():
    """Return the single best LAN IPv4 address for mobile pairing, or None."""
    ips = detect_lan_ips(include_virtual=False)
    return ips[0] if ips else None


_MOBILE_ASSET_LOCK = threading.Lock()
_MOBILE_ASSET_CACHE = {}  # route -> (backend_etag, typ, raw_bytes, gz_bytes, mobile_etag)


def _accepts_gzip(header_val):
    if not header_val:
        return False
    for part in header_val.split(','):
        segs = [s.strip().lower() for s in part.split(';') if s.strip()]
        if not segs or segs[0] != 'gzip':
            continue
        q = 1.0
        for param in segs[1:]:
            if param.startswith('q='):
                try:
                    q = float(param[2:])
                except ValueError:
                    q = 0.0
        if q > 0.0:
            return True
    return False


def _etag_matches(if_none_match, etag):
    if not if_none_match or not etag:
        return False
    for raw_tag in if_none_match.split(','):
        tag = raw_tag.strip()
        if tag == '*' or tag == etag or (tag.startswith('W/') and tag[2:].strip() == etag):
            return True
    return False


def _request_raw(method, path, data=None, extra_headers=None):
    c = http.client.HTTPConnection('127.0.0.1', PORT, timeout=90)
    try:
        hdrs = {'Origin': 'http://' + backend, 'X-Dojo': '1', 'Content-Type': 'application/json'}
        if extra_headers:
            hdrs.update(extra_headers)
        c.request(method, path, data, hdrs)
        r = c.getresponse()
        return r.status, r.getheader('Content-Type') or 'application/json;charset=utf-8', r.read(), r.getheader('ETag')
    finally:
        c.close()


def request(method, path, data=None):
    code, typ, body, _ = _request_raw(method, path, data)
    return code, typ, body


inject = b"""<script>
(()=>{const auth=location.hash.slice(1);if(auth){sessionStorage.setItem('pair',auth);history.replaceState(null,'','/')}
const send=window.fetch.bind(window);window.fetch=(url,o={})=>{
if(new URL(url,location.href).origin===location.origin&&o.method==='POST')
o.headers={...o.headers,'X-Table':sessionStorage.getItem('pair')||''};return send(url,o)}})()
</script>"""


class BridgeHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class Mobile(BaseHTTPRequestHandler):
    timeout = 8

    def log_message(self, *a):
        pass

    def reply(self, status, typ, data, close=False, extra_headers=None):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False, allow_nan=False).encode('utf-8')
        if close:
            self.close_connection = True
        self.send_response(status)
        if status != 304:
            self.send_header('Content-Type', typ)
            self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Pragma', 'no-cache')
        self.send_header('Expires', '0')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'DENY')
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        if close:
            self.send_header('Connection', 'close')
        self.end_headers()
        if status != 304 and data:
            try:
                self.wfile.write(data)
                self.wfile.flush()
            except OSError:
                pass

    def _reject_early(self, status, message):
        self.reply(status, 'application/json;charset=utf-8', {'error': message}, close=True)
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(0.05)
            drained = 0
            while drained < 262144:
                chunk = self.connection.recv(16384)
                if not chunk:
                    break
                drained += len(chunk)
        except OSError:
            pass

    def proxy(self):
        host = '%s:%s' % self.server.server_address
        try:
            client_ip = ipaddress.ip_address(self.client_address[0])
        except ValueError:
            return self._reject_early(403, 'forbidden')
        if self.headers.get('Host') != host or not client_ip.is_private:
            return self._reject_early(403, 'forbidden')
        route = urllib.parse.urlsplit(self.path).path
        body = None
        if self.command == 'GET':
            if route not in ('/', '/three.min.js', '/favicon.ico'):
                return self.reply(404, 'application/json;charset=utf-8', {'error': 'not found'})
            with _MOBILE_ASSET_LOCK:
                cached = _MOBILE_ASSET_CACHE.get(route)
            extra = {'If-None-Match': cached[0]} if (cached and cached[0]) else None
            try:
                code, typ, data, backend_etag = _request_raw('GET', route, extra_headers=extra)
            except (OSError, http.client.HTTPException):
                return self.reply(503, 'application/json;charset=utf-8', {'error': '请先在电脑上打开雀研'})
            if code == 304 and cached is not None:
                _, typ, raw_bytes, gz_bytes, mobile_etag = cached
            elif code == 200:
                raw_bytes = data.replace(b'<head>', b'<head>' + inject, 1) if route == '/' else data
                gz_bytes = gzip.compress(raw_bytes, compresslevel=6)
                mobile_etag = '"' + hashlib.sha256(raw_bytes).hexdigest()[:16] + '"'
                with _MOBILE_ASSET_LOCK:
                    _MOBILE_ASSET_CACHE[route] = (backend_etag or mobile_etag, typ, raw_bytes, gz_bytes, mobile_etag)
            else:
                return self.reply(code, typ, data)
            if _etag_matches(self.headers.get('If-None-Match'), mobile_etag):
                return self.reply(304, typ, b'', extra_headers={'ETag': mobile_etag, 'Vary': 'Accept-Encoding'})
            use_gz = _accepts_gzip(self.headers.get('Accept-Encoding')) and len(gz_bytes) < len(raw_bytes)
            hdrs = {'ETag': mobile_etag, 'Vary': 'Accept-Encoding'}
            if use_gz:
                hdrs['Content-Encoding'] = 'gzip'
            return self.reply(200, typ, gz_bytes if use_gz else raw_bytes, extra_headers=hdrs)
        else:
            if (
                self.headers.get('Origin') != 'http://' + host
                or not secrets.compare_digest(self.headers.get('X-Table', '').encode('utf-8'), self.server.key.encode('utf-8'))
            ):
                return self._reject_early(403, '请重新扫码连接电脑')
            if route not in self.server.ops:
                return self._reject_early(403, 'forbidden')
            raw_len = (self.headers.get('Content-Length') or '').strip()
            if not raw_len or not raw_len.isascii() or not raw_len.isdigit():
                return self._reject_early(400, '无效的请求长度')
            if len(raw_len) > 9:
                return self._reject_early(413, '请求内容过大')
            n = int(raw_len)
            limit = 16777216 if route == '/study' else 4096
            if n > limit:
                return self._reject_early(413, '请求内容过大')
            if n < 2:
                return self._reject_early(400, '无效的请求长度')
            body = self.rfile.read(n)
        try:
            code, typ, data, _ = _request_raw(self.command, route, body)
        except (OSError, http.client.HTTPException):
            return self.reply(503, 'application/json;charset=utf-8', {'error': '请先在电脑上打开雀研'})
        self.reply(code, typ, data)

    do_GET = do_POST = proxy


def _validate_bind_address(ip, port):
    if not isinstance(ip, str):
        raise ValueError('无效的绑定地址')
    try:
        addr = ipaddress.IPv4Address(ip.strip())
    except ValueError as exc:
        raise ValueError('无效的绑定地址') from exc
    if addr.is_unspecified or addr.is_multicast or addr.is_link_local or not addr.is_private:
        raise ValueError('仅允许绑定局域网私有 IPv4 地址')
    if type(port) is not int or not (0 <= port <= 65535):
        raise ValueError('无效的端口号')
    return str(addr), port


def bridge(ip, port=DEFAULT_BRIDGE_PORT):
    """Start a temporary token-gated LAN HTTP bridge bound safely to a single private IPv4."""
    bind_ip, bind_port = _validate_bind_address(ip, port)
    srv = BridgeHTTPServer((bind_ip, bind_port), Mobile)
    srv.key = secrets.token_urlsafe(24)
    srv.ops = set(MOBILE_OPS)
    srv._closed = False
    srv._thread = threading.Thread(target=srv.serve_forever, kwargs={'poll_interval': 0.25}, daemon=True)
    srv._thread.start()
    return srv


def close_bridge(srv):
    """Cleanly stop and close a running bridge server (idempotent)."""
    if srv is None or getattr(srv, '_closed', False):
        return
    srv._closed = True
    try:
        srv.shutdown()
    except Exception:
        pass
    try:
        srv.server_close()
    except Exception:
        pass


def main():
    import ctypes
    # Native windows follow the Windows display language, independent of browser profiles.
    language = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 1023

    def tr(zh, en, ja):
        return {4: zh, 17: ja}.get(language, en)

    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.title(tr('雀研 · 手机连接', 'Queyan · Phone link', '雀研 · スマホ接続'))
    root.minsize(450, 560)
    root.configure(bg='#10252a')
    root.resizable(False, False)

    def label(s, size=11, fg='#ecf7f4'):
        w = tk.Label(root, text=s, bg='#10252a', fg=fg, wraplength=430, font=('Microsoft YaHei', size))
        w.pack(pady=5)
        return w

    label(tr('雀研  /  手机连接', 'Queyan  /  Phone link', '雀研  /  スマホ接続'), 16)
    try:
        if json.loads(request('GET', '/ping')[2]).get('app') != 'queyan-public-1':
            raise ValueError()
    except Exception:
        messagebox.showinfo(
            tr('雀研', 'Queyan', '雀研'),
            tr('请先关闭独立桌面版，再打开雀研网页版。', 'Close the desktop app and start the web version first.', 'デスクトップ版を閉じてブラウザ版を起動してください。'),
        )
        root.destroy()
        return

    candidates = detect_lan_candidates(include_virtual=False)
    if not candidates:
        messagebox.showinfo(
            tr('雀研', 'Queyan', '雀研'),
            tr('没有找到局域网地址，请检查 Wi-Fi。', 'No local address found. Check your Wi-Fi connection.', 'LANアドレスが見つかりません。Wi-Fiを確認してください。'),
        )
        root.destroy()
        return

    label(tr('选择与手机同一网络的电脑地址', 'Select the PC address on your phone’s network', 'スマホと同じネットワークのPCのアドレスを選択'))
    label_to_ip = {c['label']: c['ip'] for c in candidates}
    choices = [c['label'] for c in candidates]
    selected = tk.StringVar(value=choices[0])
    menu = tk.OptionMenu(root, selected, *choices)
    menu.pack()
    label(
        tr(
            '仅限可信家庭网络 · HTTP 未加密\n扫码者可以操作当前对局和查看牌谱，请勿分享链接。',
            'Trusted home networks only. HTTP is unencrypted.\nAnyone with the link can play and read records. Keep it private.',
            '信頼できる家庭内LAN専用・HTTPは暗号化されません。\nリンクから操作と牌譜閲覧が可能です。共有しないでください。',
        ),
        10,
        fg='#b9d6cf',
    )

    active = {'srv': None}

    def cleanup():
        close_bridge(active['srv'])
        active['srv'] = None

    atexit.register(cleanup)
    if threading.current_thread() is threading.main_thread():
        for sig_name in ('SIGINT', 'SIGTERM'):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    signal.signal(sig, lambda *_: (cleanup(), root.quit()))
                except (OSError, ValueError):
                    pass

    def on_close():
        cleanup()
        root.destroy()

    root.protocol('WM_DELETE_WINDOW', on_close)

    def start():
        chosen_ip = label_to_ip[selected.get()]
        try:
            srv = bridge(chosen_ip)
        except (OSError, ValueError) as e:
            messagebox.showerror(tr('连接失败', 'Connection failed', '接続失敗'), str(e))
            return
        active['srv'] = srv
        button.destroy()
        menu.configure(state='disabled')
        bind_port = srv.server_address[1]
        short_url = f'http://{chosen_ip}:{bind_port}'
        full_url = f'{short_url}/#{srv.key}'
        label(tr(f'局域网地址：{short_url}', f'LAN address: {short_url}', f'LANアドレス: {short_url}'), 10, fg='#8fe3cf')
        try:
            import qrcode
            qr = qrcode.QRCode(border=4)
            qr.add_data(full_url)
            qr.make()
            mat = qr.get_matrix()
            n = len(mat)
            scale = max(3, min(6, 240 // n))
            canvas = tk.Canvas(root, width=n * scale, height=n * scale, bg='white', highlightthickness=0)
            canvas.pack(pady=4)
            for y, row in enumerate(mat):
                for x, b in enumerate(row):
                    if b:
                        canvas.create_rectangle(x * scale, y * scale, (x + 1) * scale, (y + 1) * scale, fill='black', outline='')
        except ImportError:
            label(tr('在手机浏览器打开下面的临时链接', 'Open this temporary link on your phone', 'スマホでこの一時リンクを開いてください'))

        value = tk.StringVar(value=full_url)
        tk.Entry(root, textvariable=value, state='readonly', width=58).pack(pady=5)

        def copy_url():
            root.clipboard_clear()
            root.clipboard_append(full_url)
            copy_btn.configure(text=tr('已复制链接', 'Copied', 'コピーしました'))

        copy_btn = tk.Button(root, text=tr('复制完整链接', 'Copy full link', 'リンクをコピー'), command=copy_url, padx=14, pady=4)
        copy_btn.pack(pady=3)
        label(
            tr('关闭此窗口即断开 · 请勿两端同时出牌', 'Close to disconnect. Use one device at a time.', '閉じると切断します。同時操作はお控えください。'),
            10,
            fg='#b9d6cf',
        )

    button = tk.Button(root, text=tr('开启临时连接', 'Enable temporary access', '一時接続を開始'), command=start, padx=24, pady=8)
    button.pack(pady=6)
    root.mainloop()


if __name__ == '__main__':
    main()

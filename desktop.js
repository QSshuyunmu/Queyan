// The virtual host serves static assets only. Each navigation has its own request IDs.
(() => {
  const pending = new Map();
  const nonce = crypto.randomUUID();
  const LONG_OPS = new Set([
    'report',
    'inspect',
    'ext_preview',
    'ext_import',
    'restore',
    'continuation',
    'export_tenhou6',
    'portable'
  ]);
  const DEFAULT_TIMEOUT_MS = 45000;
  const LONG_TIMEOUT_MS = 180000;
  let seq = 0;
  let workerError = null;

  function failAllPending(message) {
    for (const [id, entry] of pending.entries()) {
      clearTimeout(entry.timer);
      pending.delete(id);
      entry.reject(new Error(message));
    }
  }

  window.chrome.webview.addEventListener('message', ({data}) => {
    if (!Array.isArray(data) || data.length < 3) return;
    const [id, status, body] = data;
    if (id === '__fatal__') {
      workerError = (body && body.error) || '后台引擎已停止，请重新启动雀研。';
      failAllPending(workerError);
      return;
    }
    const entry = pending.get(id);
    if (!entry) return;
    clearTimeout(entry.timer);
    pending.delete(id);
    entry.resolve({ok: status === 200, status, json: async () => body});
  });

  window.queRequest = (path, opts) => new Promise((resolve, reject) => {
    if (workerError) {
      reject(new Error(workerError));
      return;
    }
    const op = typeof path === 'string' && path.startsWith('/') ? path.slice(1) : String(path || '');
    const id = nonce + ':' + ++seq;
    const timeoutMs = LONG_OPS.has(op) ? LONG_TIMEOUT_MS : DEFAULT_TIMEOUT_MS;
    const timer = setTimeout(() => {
      if (!pending.has(id)) return;
      pending.delete(id);
      reject(new Error(`请求超时 (${op})，后台引擎无响应，请稍后重试或查看 desktop.log。`));
    }, timeoutMs);
    pending.set(id, {resolve, reject, timer});
    try {
      const rawBody = opts && opts.body !== undefined ? opts.body : '{}';
      const payload = typeof rawBody === 'string' ? JSON.parse(rawBody) : rawBody;
      window.chrome.webview.postMessage([id, op, payload]);
    } catch (e) {
      clearTimeout(timer);
      pending.delete(id);
      reject(e);
    }
  });
})();

// The virtual host serves static assets only. Each navigation has its own request IDs.
(() => {
  const pending = new Map(), nonce = crypto.randomUUID();
  let seq = 0;
  window.chrome.webview.addEventListener('message', ({data}) => {
    const [id, status, body] = data;
    if (!pending.has(id)) return;
    pending.get(id)({ok:status === 200, status, json:async()=>body});
    pending.delete(id);
  });
  window.queRequest = (path, opts) => new Promise((resolve, reject) => {
    const id = nonce + ':' + ++seq;
    pending.set(id, resolve);
    try { window.chrome.webview.postMessage([id,path.slice(1),JSON.parse(opts.body)]); }
    catch(e) {pending.delete(id);reject(e);}
  });
})();

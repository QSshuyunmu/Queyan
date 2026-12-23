"""Single-owner game loop for the desktop application. Stdout is reserved for replies."""
import sys, os, json, traceback, queue, threading

def main():
    import serve
    replies = sys.stdout.buffer
    sys.stdout = sys.stderr = open(serve.folder.parent / 'desktop.log', 'a', encoding='utf8', buffering=1)
    guard = serve.own_records()
    from core import Match
    serve.Match = Match
    serve.m = None
    serve.restore()
    incoming = queue.Queue()
    def receive():
        try:
            for line in sys.stdin.buffer:
                incoming.put(line)
        finally:
            incoming.put(None)
    threading.Thread(target=receive, daemon=True).start()
    while True:
        try:
            line = incoming.get(timeout=.8)
        except queue.Empty:
            if serve.pending or (serve.m and serve.m.e.done() and not serve.donefile(serve.m).exists()):
                serve.store()
            continue
        if line is None:
            break
        ticket, path, args = json.loads(line)
        try:
            data = serve.api(path, args)
            answer = [ticket, 200, data]
        except ValueError as ex:
            answer = [ticket, 409, {'error':str(ex)}]
        except Exception:
            traceback.print_exc()
            answer = [ticket, 500, {'error':'牌局未能推进，刷新可重新读取已保存进度。'}]
        replies.write(json.dumps(answer, ensure_ascii=False, allow_nan=False, separators=(',',':')).encode()+b'\n')
        replies.flush()
    serve.store()
    for g in [serve.m, serve.coach, *serve.pending.values(), *serve.sparring.values()]:
        if g is not None:
            g.review_stop.set()
            if getattr(g, 'coach', False):
                g.abandon()

if __name__ == '__main__':
    try:
        main()
    except BrokenPipeError:
        os._exit(0)
    except Exception:
        traceback.print_exc()
        raise


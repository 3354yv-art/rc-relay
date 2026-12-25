#!/usr/bin/env python3
# ממסר לשליטה מרחוק: מעביר הודעות מוצפנות בין המחשב השולט למחשב הנשלט. לא יכול לקרוא את התוכן.
import asyncio, base64, hashlib, os, re, secrets, struct, sys, time
from urllib.parse import urlsplit, parse_qsl

PORT = int(os.environ.get("RC_PORT", "18765"))
HERE = os.path.dirname(os.path.abspath(__file__))
hosts = {}      # id -> (hash של הטוקן, חיבור)
sessions = {}   # sid -> {viewer, hs, evt}
conns = {}      # cid -> חיבור
act = {}        # id -> כמה שיחות שליטה פעילות
IDLE_MAX = int(os.environ.get("RC_IDLE", "180"))  # שניות בלי שליטה -> ניתוק


def log(*a):
    print(time.strftime("%d/%m %H:%M:%S"), *a, flush=True)


class Conn:
    def __init__(self, kind):
        self.kind = kind
        self.cid = secrets.token_hex(16)
        self.inq = asyncio.Queue()
        self.outq = asyncio.Queue()
        self.done = asyncio.Event()
        self.closed = False
        self.seen = time.time()

    def send(self, op, data=b""):
        if self.closed:
            return
        if self.outq.qsize() > 300:
            self.shut()
            return
        self.outq.put_nowait((op, data))

    def shut(self):
        if self.closed:
            return
        self.closed = True
        self.outq.put_nowait((8, b""))
        self.inq.put_nowait(None)
        self.done.set()


async def pipe(a, b):
    while True:
        m = await a.inq.get()
        if m is None:
            return
        if b.closed:
            return
        b.send(*m)


async def run_host(c, q):
    id_, tok = q.get("id", ""), q.get("tok", "")
    if not re.fullmatch(r"[0-9a-f]{20}", id_) or len(tok) < 16:
        c.shut()
        return
    th = hashlib.sha256(tok.encode()).hexdigest()
    old = hosts.get(id_)
    if old and not old[1].closed:
        if old[0] != th:
            c.shut()
            return
        old[1].shut()
    hosts[id_] = (th, c)
    c.hid = id_
    c.idle_since = time.time()
    log("host online", id_[:4])
    await c.done.wait()
    cur = hosts.get(id_)
    if cur and cur[1] is c:
        del hosts[id_]
    log("host offline", id_[:4])


async def run_view(c, q):
    id_ = q.get("id", "")
    h = hosts.get(id_)
    if not h or h[1].closed:
        log("view: host not online", id_[:4])
        c.shut()
        return
    sid = secrets.token_hex(12)
    s = {"viewer": c, "hs": None, "evt": asyncio.Event()}
    sessions[sid] = s
    h[1].send(1, ("S:" + sid).encode())
    try:
        await asyncio.wait_for(s["evt"].wait(), 25)
    except asyncio.TimeoutError:
        sessions.pop(sid, None)
        c.shut()
        return
    hs = s["hs"]
    act[id_] = act.get(id_, 0) + 1
    log("session start", id_[:4])
    t1 = asyncio.ensure_future(pipe(c, hs))
    t2 = asyncio.ensure_future(pipe(hs, c))
    await asyncio.wait([t1, t2], return_when=asyncio.FIRST_COMPLETED)
    # נותנים רגע לשלוח הודעות אחרונות
    await asyncio.sleep(0.3)
    c.shut()
    hs.shut()
    t1.cancel()
    t2.cancel()
    sessions.pop(sid, None)
    act[id_] = max(0, act.get(id_, 1) - 1)
    h2 = hosts.get(id_)
    if h2:
        h2[1].idle_since = time.time()
    log("session end", id_[:4])


async def run_hs(c, q):
    s = sessions.get(q.get("sid", ""))
    if not s or s["hs"] is not None:
        c.shut()
        return
    s["hs"] = c
    s["evt"].set()
    await c.done.wait()


async def run_peer(c, kind, q):
    try:
        if kind == "host":
            await run_host(c, q)
        elif kind == "view":
            await run_view(c, q)
        elif kind == "hs":
            await run_hs(c, q)
        else:
            c.shut()
    except Exception as e:
        log("peer error", repr(e))
    finally:
        c.shut()


def pack(frames):
    return b"".join(bytes([op]) + struct.pack(">I", len(d)) + d for op, d in frames)


def unpack(b):
    i, out = 0, []
    while i + 5 <= len(b):
        op = b[i]
        n = struct.unpack(">I", b[i + 1:i + 5])[0]
        if i + 5 + n > len(b):
            break
        out.append((op, b[i + 5:i + 5 + n]))
        i += 5 + n
    return out


def reply(w, status, body, ctype="text/plain; charset=utf-8"):
    if isinstance(body, str):
        body = body.encode()
    w.write(("HTTP/1.1 %s\r\nContent-Type: %s\r\nCache-Control: no-store\r\nAccess-Control-Allow-Origin: *\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % (status, ctype, len(body))).encode() + body)


async def read_body(r, hd):
    if "chunked" in hd.get("transfer-encoding", "").lower():
        out = b""
        while True:
            n = int((await r.readline()).split(b";")[0].strip() or b"0", 16)
            if n == 0:
                await r.readline()
                break
            out += await r.readexactly(n)
            await r.readline()
            if len(out) > 26 << 20:
                break
        return out
    n = int(hd.get("content-length", "0") or 0)
    if n > 26 << 20:
        raise ValueError("big")
    return await r.readexactly(n) if n else b""


async def handle(r, w):
    try:
        line = await asyncio.wait_for(r.readline(), 20)
        if not line:
            return
        method, target, _ = line.decode("latin1").split(" ", 2)
        hd = {}
        while True:
            l = await r.readline()
            if l in (b"\r\n", b"\n", b""):
                break
            k, _, v = l.decode("latin1").partition(":")
            hd[k.strip().lower()] = v.strip()
        body = await read_body(r, hd)
        u = urlsplit(target)
        q = dict(parse_qsl(u.query))
        path = u.path
        if path in ("/", "/index.html"):
            with open(os.path.join(HERE, "viewer.html"), "rb") as f:
                reply(w, "200 OK", f.read(), "text/html; charset=utf-8")
        elif path == "/health":
            reply(w, "200 OK", "ok")
        elif path.startswith("/p/"):
            await http_poll(method, path[3:], q, body, w)
        else:
            reply(w, "404 Not Found", "no")
        await w.drain()
    except Exception:
        pass
    finally:
        try:
            w.close()
        except Exception:
            pass


async def http_poll(method, kind, q, body, w):
    if kind == "open":
        k = q.get("k", "")
        if k not in ("host", "view", "hs"):
            reply(w, "400 Bad Request", "bad")
            return
        if len(conns) > 400:
            reply(w, "503 Busy", "busy")
            return
        c = Conn(k)
        conns[c.cid] = c
        asyncio.ensure_future(run_peer(c, k, q))
        reply(w, "200 OK", c.cid)
        return
    c = conns.get(q.get("c", ""))
    if kind == "g":
        if not c:
            reply(w, "200 OK", base64.b64encode(pack([(8, b"")])))
            return
        c.seen = time.time()
        frames = []
        try:
            frames.append(await asyncio.wait_for(c.outq.get(), 25))
        except asyncio.TimeoutError:
            reply(w, "200 OK", "")
            return
        while not c.outq.empty() and len(frames) < 64:
            frames.append(c.outq.get_nowait())
        c.seen = time.time()
        if any(op == 8 for op, _ in frames):
            conns.pop(c.cid, None)
        reply(w, "200 OK", base64.b64encode(pack(frames)))
    elif kind == "t":
        if not c:
            reply(w, "200 OK", "ok")
            return
        c.seen = time.time()
        try:
            data = base64.b64decode(body) if body else b""
        except Exception:
            reply(w, "400 Bad Request", "bad")
            return
        for op, d in unpack(data):
            if op == 8:
                c.shut()
            elif op in (1, 2) and not c.closed:
                c.inq.put_nowait((op, d))
        reply(w, "200 OK", "ok")
    elif kind == "close":
        if c:
            c.shut()
            conns.pop(c.cid, None)
        reply(w, "200 OK", "ok")
    else:
        reply(w, "404 Not Found", "no")


async def reaper():
    while True:
        await asyncio.sleep(15)
        now = time.time()
        for id_, (th, hc) in list(hosts.items()):
            if hc.closed or act.get(id_, 0) > 0:
                continue
            if now - getattr(hc, "idle_since", now) > IDLE_MAX:
                log("host idle, disconnect", id_[:4])
                hc.shut()
        for cid, c in list(conns.items()):
            if not c.closed and now - c.seen > 75:
                c.shut()
            if c.closed and now - c.seen > 60:
                conns.pop(cid, None)


async def main():
    srv = await asyncio.start_server(handle, "127.0.0.1", PORT, limit=1 << 26)
    asyncio.ensure_future(reaper())
    log("relay listening on", PORT)
    async with srv:
        await srv.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())

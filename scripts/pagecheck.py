"""用无界面的 Edge 逐页检查、截图（只用标准库，经调试协议）。

用法：python3 pagecheck.py <服务地址> <输出目录> <页面清单.json> [--dpr 1]
页面清单：[{"name": "pulse", "hash": "#/pulse", "widths": [1440, 1024, 390], "themes": ["dark", "light"],
           "shot": true, "after": "要在截图前跑的一段 JS（可不给）", "settle": 1.0, "height": 1000}]
"height" 不给时按宽度取（1440 → 900、1024 → 768、390 → 844）。
每一页每种宽度、主题都重新载入一次，记下：最后停在哪个地址、脚本错误、失败的请求、横向溢出的像素、页面里的大标题。
"""
import base64
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request

EDGE = "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
HEIGHTS = {1440: 900, 1024: 768, 390: 844}


class WS:
    def __init__(self, url):
        rest = url[len("ws://"):]
        hostport, path = rest.split("/", 1)
        host, port = hostport.split(":")
        self.s = socket.create_connection((host, int(port)), timeout=60)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.s.recv(4096)
        head, self.buf = buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise ConnectionError(head.decode("latin1"))

    def _frame(self, op, data):
        mask, n = os.urandom(4), len(data)
        if n < 126:
            head = bytes([0x80 | op, 0x80 | n])
        elif n < 65536:
            head = bytes([0x80 | op, 0x80 | 126]) + struct.pack(">H", n)
        else:
            head = bytes([0x80 | op, 0x80 | 127]) + struct.pack(">Q", n)
        self.s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def send(self, text):
        self._frame(1, text.encode())

    def _read(self, n):
        chunks, have = [self.buf], len(self.buf)
        while have < n:
            chunk = self.s.recv(1 << 20)
            if not chunk:
                raise ConnectionError("连接断了")
            chunks.append(chunk)
            have += len(chunk)
        data = b"".join(chunks)
        self.buf = data[n:]
        return data[:n]

    def recv(self):
        parts = []
        while True:
            b0, b1 = self._read(2)
            fin, op, n = b0 & 0x80, b0 & 0x0F, b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            payload = self._read(n)
            if op == 8:
                raise ConnectionError("对方关了连接")
            if op == 9:
                self._frame(10, payload)
                continue
            if op == 10:
                continue
            parts.append(payload)
            if fin:
                return b"".join(parts).decode("utf-8", "replace")


class Page:
    def __init__(self, ws):
        self.ws, self.id, self.events = ws, 0, []

    def call(self, method, **params):
        self.id += 1
        mine = self.id
        self.ws.send(json.dumps({"id": mine, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mine:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})
            if "method" in msg:
                self.events.append(msg)

    def js(self, expr, wait=False):
        r = self.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=wait)
        if "exceptionDetails" in r:
            raise RuntimeError("JS: " + json.dumps(r["exceptionDetails"], ensure_ascii=False)[:300])
        return r["result"].get("value")


def launch():
    profile = tempfile.mkdtemp(prefix="edge-profile.")
    proc = subprocess.Popen([EDGE, "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={profile}",
                             "--no-first-run", "--no-default-browser-check", "--hide-scrollbars", "--mute-audio",
                             "--disable-features=Translate", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    port_file = os.path.join(profile, "DevToolsActivePort")
    for _ in range(100):
        if os.path.exists(port_file) and open(port_file).read().strip():
            break
        time.sleep(0.1)
    port = open(port_file).read().split()[0]
    req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?about:blank", method="PUT")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 本机地址不走系统代理
    info = json.loads(opener.open(req, timeout=10).read())
    return proc, Page(WS(info["webSocketDebuggerUrl"]))


def settle(page, quiet=1.0, limit=25.0):
    """等到页面载完、没有还在路上的请求（一直连着的事件流不算）、安静了 quiet 秒；最多等 limit 秒。"""
    pending, seen, start, last_busy = {}, 0, time.time(), time.time()
    while time.time() - start < limit:
        page.js("1")
        for e in page.events[seen:]:
            m, p = e["method"], e.get("params", {})
            if m == "Network.requestWillBeSent" and p.get("type") not in ("EventSource", "WebSocket"):
                pending[p["requestId"]] = p["request"]["url"]
            elif m in ("Network.loadingFinished", "Network.loadingFailed"):
                pending.pop(p["requestId"], None)
            elif m == "Network.responseReceived" and "event-stream" in (p.get("response", {}).get("mimeType") or ""):
                pending.pop(p["requestId"], None)
        seen = len(page.events)
        ready = page.js("document.readyState") == "complete"
        if pending or not ready:
            last_busy = time.time()
        elif time.time() - last_busy >= quiet:
            return True
        time.sleep(0.2)
    return False


def check(page, base, item, width, theme, out, dpr):
    height = item.get("height") or HEIGHTS.get(width, 900)
    mobile = width < 600
    page.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=dpr if not mobile else 2,
              mobile=mobile)
    page.call("Emulation.setTouchEmulationEnabled", enabled=mobile)
    page.call("Page.navigate", url="about:blank")
    script = page.call("Page.addScriptToEvaluateOnNewDocument",
                       source=f"try {{ localStorage.setItem('sa-theme', '{theme}'); }} catch (e) {{}}")
    page.events.clear()
    page.call("Page.navigate", url=base + "/" + item["hash"])
    ok = settle(page, quiet=item.get("settle", 1.0))
    if item.get("after"):
        page.js(item["after"], wait=True)
        settle(page, quiet=item.get("settle", 1.0))
    page.js("document.getAnimations().forEach((a) => { try { a.finish(); } catch (e) {} })")
    time.sleep(0.15)
    info = page.js("""(() => {
      const de = document.documentElement;
      const wide = [];
      for (const el of document.querySelectorAll('body *')) {
        const r = el.getBoundingClientRect();
        if (r.width > 0 && r.right > innerWidth + 1 && !el.closest('[data-scroll-x], .table-wrap, .scroll-x, pre, canvas')) {
          const st = getComputedStyle(el.parentElement || el);
          if (!/auto|scroll|hidden/.test(st.overflowX)) { wide.push((el.className || el.tagName) + ':' + Math.round(r.right)); if (wide.length >= 3) break; }
        }
      }
      const h = document.querySelector('.view:not([hidden]) h1, .page-head h1, h1');
      return { hash: location.hash, title: document.title, h1: h ? h.textContent.trim().slice(0, 40) : null,
               overflow: Math.max(de.scrollWidth, document.body.scrollWidth) - innerWidth, wide,
               theme: de.dataset.theme, text: document.body.innerText.length };
    })()""")
    errors, failed = [], []
    for e in page.events:
        m, p = e["method"], e.get("params", {})
        if m == "Runtime.exceptionThrown":
            d = p.get("exceptionDetails", {})
            errors.append((d.get("exception", {}).get("description") or d.get("text") or "")[:200])
        elif m == "Runtime.consoleAPICalled" and p.get("type") == "error":
            errors.append(" ".join(str(a.get("value", a.get("description", ""))) for a in p.get("args", []))[:200])
        elif m == "Log.entryAdded" and p.get("entry", {}).get("level") == "error":
            errors.append((p["entry"].get("text", "") + " " + p["entry"].get("url", ""))[:200])
        elif m == "Network.responseReceived" and p.get("response", {}).get("status", 0) >= 400:
            failed.append(f"{p['response']['status']} {p['response']['url'][:120]}")
        elif m == "Network.loadingFailed" and not p.get("canceled"):
            failed.append(f"{p.get('errorText')} {p.get('requestId')}")
    shot = None
    if item.get("shot", True):
        data = page.call("Page.captureScreenshot", format="png")["data"]
        shot = os.path.join(out, f"{item['name']}-{width}-{theme}.png")
        with open(shot, "wb") as f:
            f.write(base64.b64decode(data))
    page.call("Page.removeScriptToEvaluateOnNewDocument", identifier=script["identifier"])
    return {"name": item["name"], "width": width, "theme": theme, "settled": ok, **info, "errors": errors,
            "failed": failed, "shot": shot}


def main():
    base, out, listing = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3]
    dpr = float(sys.argv[sys.argv.index("--dpr") + 1]) if "--dpr" in sys.argv else 1
    os.makedirs(out, exist_ok=True)
    items = json.load(open(listing, encoding="utf-8"))
    proc, page = launch()
    results = []
    try:
        for domain in ("Page", "Runtime", "Network", "Log"):
            page.call(domain + ".enable")
        for item in items:
            for width in item.get("widths", [1440]):
                for theme in item.get("themes", ["dark"]):
                    try:
                        r = check(page, base, item, width, theme, out, dpr)
                    except Exception as exc:                      # 一页出错不拖累别的页
                        r = {"name": item["name"], "width": width, "theme": theme, "crash": repr(exc)[:300]}
                    results.append(r)
                    bad = r.get("crash") or r.get("errors") or r.get("failed") or (r.get("overflow") or 0) > 0 \
                        or not r.get("settled")
                    print(("!! " if bad else "ok ") + f"{r['name']:<22}{width:>5} {theme:<5} "
                          f"停在 {r.get('hash')}  溢出 {r.get('overflow')}  错误 {len(r.get('errors', []))}  "
                          f"失败请求 {len(r.get('failed', []))}  字数 {r.get('text')}"
                          + (f"  {r.get('crash')}" if r.get("crash") else ""), flush=True)
    finally:
        with open(os.path.join(out, "report.json"), "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=1)
        proc.terminate()


if __name__ == "__main__":
    main()

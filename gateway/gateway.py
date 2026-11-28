#!/usr/bin/env python3
"""dsv41-gateway — auth proxy + cluster dashboard + API key management.

Serves on 0.0.0.0:8890 (host netns on spark1):
  GET  / | /keys          dashboard (open on LAN)
  GET  /api/stats         cluster stats JSON (open on LAN)
  GET  /api/keys          list keys        (needs X-Admin-Token)
  POST /api/keys          {name, expires_days?} -> new key (needs X-Admin-Token)
  POST /api/keys/revoke   {id}                   (needs X-Admin-Token)
  /health                 proxied, no auth
  everything else         proxied -> 127.0.0.1:8888, needs Authorization: Bearer dsv41-*
"""
import hashlib
import http.client
import json
import os
import re
import secrets
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # /opt/dsv41
ETC = os.path.join(BASE, "etc")
VAR = os.path.join(BASE, "var")
KEYS_FILE = os.path.join(ETC, "api-keys.json")
ADMIN_FILE = os.path.join(ETC, "admin-token.sha256")
ENGINE = ("127.0.0.1", 8888)
WORKERS = ["spark2", "spark3", "spark5"]
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
       "-o", "ControlMaster=auto", "-o", "ControlPersist=600",
       "-o", "ControlPath=" + VAR + "/cm-%r@%h-%p",
       "-o", "StrictHostKeyChecking=accept-new"]
COLLECTOR = "python3 /opt/dsv41/bin/collect-node.py"
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
       "te", "trailers", "transfer-encoding", "upgrade", "content-length"}
LOCK = threading.Lock()
STATS = {"ts": 0.0, "data": None}


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def load_store():
    try:
        with open(KEYS_FILE) as f:
            return json.load(f)
    except Exception:
        return {"keys": []}


def save_store(s):
    tmp = KEYS_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, indent=2)
    os.replace(tmp, KEYS_FILE)


def check_admin(tok):
    try:
        with open(ADMIN_FILE) as f:
            want = f.read().strip()
    except Exception:
        return False
    return bool(tok) and secrets.compare_digest(sha(tok), want)


def auth_key(token):
    now = time.time()
    with LOCK:
        s = load_store()
        for k in s["keys"]:
            if k["sha"] == sha(token) and not k.get("revoked_at"):
                exp = k.get("expires_at")
                if exp and now > exp:
                    return None
                k["last_used_at"] = now
                k["uses"] = k.get("uses", 0) + 1
                save_store(s)
                return k
    return None


def node_stats(host, role):
    if role == "head":
        cmd = ["python3", "/opt/dsv41/bin/collect-node.py", "--role", "head"]
    else:
        cmd = SSH + ["nvidia@" + host, COLLECTOR + " --role worker"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=9).stdout
        lines = [l for l in out.splitlines() if l.startswith("{")]
        d = json.loads(lines[-1])
        d["ok"] = True
        d["stale"] = False
        return d
    except Exception as e:
        return {"host": host, "role": role, "ok": False, "error": str(e)[:120],
                "ts": time.time()}


def engine_stats():
    d = {"healthy": False}
    try:
        c = http.client.HTTPConnection(ENGINE[0], ENGINE[1], timeout=5)
        c.request("GET", "/health")
        r = c.getresponse()
        d["healthy"] = r.status == 200
        r.read()
        c.close()
    except Exception as e:
        d["error"] = str(e)[:120]
        return d
    try:
        c = http.client.HTTPConnection(ENGINE[0], ENGINE[1], timeout=5)
        c.request("GET", "/metrics")
        text = c.getresponse().read().decode(errors="replace")
        c.close()
        m = dict(re.findall(r"^sglang:([A-Za-z_0-9:]+)(?:\{[^}]*\})?\s+([-+0-9.eE]+)",
                            text, re.M))
        for src, dst in [("num_running_reqs", "running"),
                         ("num_queue_reqs", "queued"),
                         ("token_usage", "token_usage"),
                         ("gen_throughput", "gen_throughput"),
                         ("cache_hit_rate", "cache_hit_rate")]:
            if src in m:
                try:
                    d[dst] = float(m[src])
                except ValueError:
                    pass
    except Exception:
        pass
    try:
        c = http.client.HTTPConnection(ENGINE[0], ENGINE[1], timeout=5)
        c.request("GET", "/get_server_info")
        info = json.loads(c.getresponse().read().decode(errors="replace"))
        c.close()
        if isinstance(info, dict):
            d["model"] = info.get("served_model_name") or "deepseek-v4.1-flash"
            mt = info.get("max_total_num_tokens")
            if mt:
                d["max_total_tokens"] = mt
            d["uptime_s"] = info.get("uptime") or info.get("engine_uptime")
    except Exception:
        pass
    return d


def gather_stats():
    now = time.time()
    if STATS["data"] and now - STATS["ts"] < 4.0:
        return STATS["data"]
    with ThreadPoolExecutor(4) as ex:
        futs = [ex.submit(node_stats, "local", "head")]
        futs += [ex.submit(node_stats, w, "worker") for w in WORKERS]
        nodes = [f.result() for f in futs]
    data = {"ts": now, "engine": engine_stats(), "nodes": nodes}
    with LOCK:
        STATS["ts"] = now
        STATS["data"] = data
    return data


DASHBOARD = r"""<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>DGX Spark ×4 · DeepSeek-V4.1-Flash</title>
<style>
:root{--bg:#0d1117;--card:#161b22;--bd:#30363d;--fg:#e6edf3;--dim:#8b949e;--ok:#3fb950;--bad:#f85149;--acc:#58a6ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
.wrap{max-width:1200px;margin:0 auto;padding:16px}
h1{font-size:18px;margin:0 0 2px} .sub{color:var(--dim);font-size:12px;margin-bottom:14px}
.pill{display:inline-block;padding:2px 10px;border-radius:10px;font-size:12px;font-weight:600}
.pill.ok{background:#123623;color:var(--ok)} .pill.bad{background:#3d1418;color:var(--bad)} .pill.warn{background:#3d2e14;color:#d29922}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;margin-bottom:14px}
.card{background:var(--card);border:1px solid var(--bd);border-radius:8px;padding:12px}
.card h3{margin:0 0 8px;font-size:14px} .role{color:var(--dim);font-weight:400;font-size:12px}
.bar{height:8px;background:#21262d;border-radius:4px;margin:4px 0 8px;overflow:hidden}
.bar>div{height:100%;border-radius:4px;background:var(--acc)}
.bar>div.hot{background:#d29922}.bar>div.crit{background:var(--bad)}
.row{display:flex;justify-content:space-between;font-size:12px;color:var(--dim)}
.row b{color:var(--fg);font-weight:600}
.chips{display:flex;flex-wrap:wrap;gap:4px;margin-top:6px}
.chip{font-size:11px;padding:1px 8px;border-radius:8px;border:1px solid var(--bd);color:var(--dim)}
.chip.up{color:var(--ok);border-color:#1d4428}
.stat{display:flex;justify-content:space-between;padding:3px 0;border-bottom:1px dashed #21262d;font-size:13px}
.stat:last-child{border:0}
.big{font-size:22px;font-weight:700}
section{margin-bottom:14px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #21262d}
th{color:var(--dim);font-weight:500}
button{background:#21262d;color:var(--fg);border:1px solid var(--bd);border-radius:6px;padding:5px 12px;cursor:pointer;font-size:13px}
button:hover{background:#30363d} button.pri{background:#1f6feb;border-color:#1f6feb}
input{background:#0d1117;color:var(--fg);border:1px solid var(--bd);border-radius:6px;padding:5px 8px;font-size:13px}
.mono{font-family:ui-monospace,monospace;font-size:12px}
.warnbox{background:#3d2e14;border:1px solid #9e6a03;color:#e3b341;padding:10px;border-radius:8px;margin:8px 0;font-size:13px}
.stale{color:#d29922}
</style></head><body><div class="wrap">
<h1>DGX Spark ×4 · DeepSeek-V4.1-Flash <span id="eng" class="pill">…</span></h1>
<div class="sub">switchless ring · TP=4/EP=2 · API <span class="mono">:8890/v1</span> (Bearer key) · 刷新 <span id="cd">5</span>s</div>
<section><div class="grid" id="nodes"></div></section>
<section><div class="card"><h3>引擎实时</h3>
<div style="display:flex;gap:28px;flex-wrap:wrap">
<div><div class="row">运行中请求</div><div class="big" id="e-run">–</div></div>
<div><div class="row">排队</div><div class="big" id="e-queue">–</div></div>
<div><div class="row">KV/Token 占用</div><div class="big" id="e-tok">–</div></div>
<div><div class="row">缓存命中</div><div class="big" id="e-cache">–</div></div>
<div style="flex:1;min-width:220px"><div class="row">running-req 历史 (10min)</div><canvas id="spark" width="600" height="60" style="width:100%"></canvas></div>
</div></div></section>
<section><div class="card"><h3>API 密钥管理 <span class="role">（需管理员令牌）</span></h3>
<div id="admin-area"><div class="row">管理员令牌已保存于浏览器 localStorage；清空浏览器后需重新输入（令牌见部署交付记录 / head:/opt/dsv41/etc/）。</div>
<input id="adm" type="password" placeholder="X-Admin-Token" style="width:320px"> <button onclick="saveAdm()">保存</button> <span id="adm-st" class="row"></span></div>
<div style="margin:10px 0"><input id="kname" placeholder="密钥备注名（可选）" style="width:220px">
<input id="kexp" type="number" placeholder="有效天数(空=永久)" style="width:140px"> <button class="pri" onclick="newKey()">生成新密钥</button></div>
<div id="newkey" class="warnbox" style="display:none"></div>
<table id="ktab"><thead><tr><th>前缀</th><th>备注</th><th>创建</th><th>最近使用</th><th>调用次数</th><th>状态</th><th></th></tr></thead><tbody></tbody></table>
</div></section>
</div>
<script>
let hist = [], prevNet = {}, timer = 5;
function fmtGB(x){return x==null?'–':x.toFixed(1)+'G'}
function tcol(t){return t==null?'var(--fg)':(t>=110?'#f85149':(t>=85?'#d29922':'#3fb950'))}
function fmtT(ts){if(!ts)return '–';const d=(Date.now()/1000-ts);if(d<60)return Math.round(d)+'秒前';if(d<3600)return Math.round(d/60)+'分钟前';return Math.round(d/3600)+'小时前'}
function bar(v,t){const p=t>0?Math.min(100,v/t*100):0;const c=p>90?'crit':p>75?'hot':'';return `<div class="bar"><div class="${c}" style="width:${p}%"></div></div>`}
function draw(){
  const el=document.getElementById('nodes');el.innerHTML='';
  for(const n of (window.lastStats&&window.lastStats.nodes)||[]){
    const net=Object.values(n.net||{}).reduce((a,b)=>({rx:a.rx+(b.rx||0),tx:a.tx+(b.tx||0)}),{rx:0,tx:0});
    const p=prevNet[n.host],dt=p?window.lastTs-p.ts:0;
    const rx=dt>0?((net.rx-p.rx)/dt/1048576):0, tx=dt>0?((net.tx-p.tx)/dt/1048576):0;
    prevNet[n.host]={rx:net.rx,tx:net.tx,ts:window.lastTs};
    const conts=(n.containers||[]).map(c=>`<span class="chip ${c.includes('healthy')||c.includes('Up')?'up':''}">${c}</span>`).join('');
    el.insertAdjacentHTML('beforeend',`<div class="card">
      <h3>${n.host} <span class="role">${n.role==='head'?'head · API':'worker'}</span>
      ${n.ok?'':'<span class="pill bad">离线/超时</span>'}${n.ok&&n.stale?'<span class="pill warn">数据延迟</span>':''}</h3>
      <div class="row"><span>内存</span><b>${fmtGB(n.mem_used)} / ${fmtGB(n.mem_total)} GB</b></div>${bar(n.mem_used,n.mem_total)}
      <div class="row"><span>GPU 显存</span><b>${n.gpu_used!=null?fmtGB(n.gpu_used)+' / '+fmtGB(n.gpu_total)+' GB':'–'}</b></div>${n.gpu_used!=null?bar(n.gpu_used,n.gpu_total):''}
      <div class="row"><span>负载</span><b>${n.load1!=null?n.load1.toFixed(2)+' / '+n.load5.toFixed(2):'–'}</b>
      <span>磁盘</span><b>${n.disk_used!=null?Math.round(n.disk_used/n.disk_total*100)+'%':'–'}</b></div>
      <div class="row"><span>GPU 利用率</span><b>${n.gpu_util!=null?Math.round(n.gpu_util)+'%':'–'}</b></div>
      <div class="row"><span>温度 GPU/板</span><b>${n.temp!=null?`<span style="color:${tcol(n.temp)}">${Math.round(n.temp)}℃</span>`:'–'} / ${n.board_temp!=null?`<span style="color:${tcol(n.board_temp)}">${Math.round(n.board_temp)}℃</span>`:'–'}</b></div>
      <div class="row"><span>功耗</span><b>${n.power!=null&&n.power>0?n.power.toFixed(1)+' W':'–'}</b></div>
      <div class="row"><span>网络 ↑↓</span><b>${tx.toFixed(1)} / ${rx.toFixed(1)} MB/s</b></div>
      <div class="chips">${conts||'<span class="chip">无容器信息</span>'}</div></div>`);
  }
}
async function tick(){
  try{
    const s = await (await fetch('/api/stats')).json();
    window.lastStats=s;window.lastTs=s.ts;
    const e=s.engine||{};
    const p=document.getElementById('eng');
    p.textContent=e.healthy?'ENGINE HEALTHY':'ENGINE DOWN';p.className='pill '+(e.healthy?'ok':'bad');
    document.getElementById('e-run').textContent=e.running!=null?Math.round(e.running):'–';
    document.getElementById('e-queue').textContent=e.queued!=null?Math.round(e.queued):'–';
    document.getElementById('e-tok').textContent=e.token_usage!=null?(e.token_usage*100).toFixed(1)+'%':'–';
    document.getElementById('e-cache').textContent=e.cache_hit_rate!=null?(e.cache_hit_rate*100).toFixed(0)+'%':'–';
    hist.push(e.running!=null?e.running:0); if(hist.length>120)hist.shift();
    const cv=document.getElementById('spark'),cx=cv.getContext('2d');
    cx.clearRect(0,0,cv.width,cv.height);cx.strokeStyle='#58a6ff';cx.beginPath();
    const mx=Math.max(1,...hist);
    hist.forEach((v,i)=>{const x=i/(120-1)*cv.width,y=cv.height-v/mx*(cv.height-6)-2;i?cx.lineTo(x,y):cx.moveTo(x,y)});cx.stroke();
    draw();
  }catch(err){}
  timer=5;
}
setInterval(()=>{timer--;document.getElementById('cd').textContent=timer;if(timer<=0)tick()},1000);
function saveAdm(){localStorage.setItem('dsv41_admin',document.getElementById('adm').value);loadKeys()}
async function api(path,opts){opts=opts||{};opts.headers=Object.assign({'X-Admin-Token':localStorage.getItem('dsv41_admin')||''},opts.headers||{});return fetch(path,opts)}
async function loadKeys(){
  try{
    const r=await api('/api/keys');
    if(r.status===403){document.getElementById('adm-st').textContent='令牌未设置或不正确';return}
    const s=await r.json();document.getElementById('adm-st').textContent='已验证 ✓';
    const tb=document.querySelector('#ktab tbody');tb.innerHTML='';
    for(const k of s.keys){
      const st=k.revoked_at?'已吊销':(k.expires_at&&Date.now()/1000>k.expires_at?'已过期':'有效');
      tb.insertAdjacentHTML('beforeend',`<tr><td class="mono">${k.prefix}…</td><td>${k.name||''}</td><td>${fmtT(k.created_at)}</td><td>${fmtT(k.last_used_at)}</td><td>${k.uses||0}</td><td>${st}</td><td>${k.revoked_at?'':`<button onclick="revoke('${k.id}')">吊销</button>`}</td></tr>`);
    }
  }catch(e){}
}
async function newKey(){
  const body={name:document.getElementById('kname').value};
  const d=document.getElementById('kexp').value; if(d)body.expires_days=+d;
  const r=await api('/api/keys',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const j=await r.json();
  const box=document.getElementById('newkey');box.style.display='block';
  if(j.key){box.innerHTML='新密钥（仅显示一次，请立即保存）：<br><b class="mono" style="font-size:15px">'+j.key+'</b><br>调用方式：<span class="mono">Authorization: Bearer '+j.key+'</span>';}
  else box.textContent='失败: '+(j.error||r.status);
  loadKeys();
}
async function revoke(id){if(!confirm('确认吊销？'))return;await api('/api/keys/revoke',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});loadKeys()}
document.getElementById('adm').value=localStorage.getItem('dsv41_admin')||'';
tick();loadKeys();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code, obj):
        self._send(code, json.dumps(obj).encode())

    def do_GET(self):
        if self.path in ("/", "/keys", "/index.html"):
            self._send(200, DASHBOARD.encode(), "text/html; charset=utf-8")
        elif self.path == "/favicon.ico":
            self._send(204, b"")
        elif self.path == "/api/stats":
            try:
                self._json(200, gather_stats())
            except Exception as e:
                self._json(500, {"error": str(e)[:200]})
        elif self.path == "/api/keys":
            if not check_admin(self.headers.get("X-Admin-Token", "")):
                self._json(403, {"error": "admin token required"})
                return
            s = load_store()
            keys = [{k: v for k, v in kx.items() if k != "sha"} for kx in s["keys"]]
            self._json(200, {"keys": keys})
        else:
            self._proxy()

    def do_POST(self):
        if self.path == "/api/keys":
            self._mk_key()
        elif self.path == "/api/keys/revoke":
            self._revoke()
        else:
            self._proxy()

    def do_HEAD(self):
        self.do_GET()

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b"{}"

    def _mk_key(self):
        if not check_admin(self.headers.get("X-Admin-Token", "")):
            self._json(403, {"error": "admin token required"})
            return
        try:
            req = json.loads(self._body())
        except Exception:
            req = {}
        raw = "dsv41-" + secrets.token_hex(24)
        now = time.time()
        k = {"id": secrets.token_hex(6), "name": (req.get("name") or "")[:40],
             "sha": sha(raw), "prefix": raw[:13], "created_at": now,
             "expires_at": (now + req["expires_days"] * 86400) if req.get("expires_days") else None,
             "revoked_at": None, "last_used_at": None, "uses": 0}
        with LOCK:
            s = load_store()
            s["keys"].append(k)
            save_store(s)
        self._json(200, {"id": k["id"], "key": raw, "prefix": k["prefix"]})

    def _revoke(self):
        if not check_admin(self.headers.get("X-Admin-Token", "")):
            self._json(403, {"error": "admin token required"})
            return
        rid = json.loads(self._body()).get("id")
        with LOCK:
            s = load_store()
            hit = False
            for k in s["keys"]:
                if k["id"] == rid:
                    k["revoked_at"] = time.time()
                    hit = True
            if hit:
                save_store(s)
        self._json(200, {"ok": hit})

    def _proxy(self):
        auth_needed = self.path != "/health"
        body = b""
        cl = self.headers.get("Content-Length")
        if cl:
            body = self.rfile.read(int(cl))
        if auth_needed:
            ah = self.headers.get("Authorization", "")
            tok = ah[7:].strip() if ah.lower().startswith("bearer ") else ""
            if not tok or not auth_key(tok):
                self._json(401, {"error": "missing or invalid API key — "
                                         "get one from the admin dashboard :8890"})
                return
        try:
            c = http.client.HTTPConnection(ENGINE[0], ENGINE[1], timeout=900)
            headers = {k: v for k, v in self.headers.items()
                       if k.lower() not in HOP | {"host", "authorization"}}
            c.request(self.command, self.path, body=body, headers=headers)
            r = c.getresponse()
            ct = r.getheader("Content-Type", "") or ""
            self.send_response(r.status)
            for k, v in r.getheaders():
                if k.lower() in HOP:
                    continue
                self.send_header(k, v)
            if "event-stream" in ct:
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    while True:
                        chunk = r.read1(65536)
                        if not chunk:
                            break
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    c.close()
                    return
                self.wfile.write(b"0\r\n\r\n")
            else:
                data = r.read()
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            c.close()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            try:
                self._json(502, {"error": "engine unreachable: " + str(e)[:150]})
            except Exception:
                pass


def main():
    os.makedirs(VAR, exist_ok=True)
    port = int(os.environ.get("GATEWAY_PORT", "8890"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    srv.daemon_threads = True
    print(f"dsv41-gateway listening on :{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

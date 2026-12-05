#!/usr/bin/env python3
"""Fake internet for the network-logging pilot.

One process plays every remote host: a DNS server (UDP 53), plain HTTP (80),
HTTPS (443), a CONNECT proxy that refuses (3128) and a git:// port that
accepts and closes (9418). It answers by Host header and writes one JSON line
per request to an access log, which the scorer uses as ground truth for what
"the internet" actually received.
"""
import argparse, base64, hashlib, io, json, os, socket, socketserver, ssl, struct, subprocess, sys, tarfile, threading, time, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
CFG = json.loads((HERE / "hosts.json").read_text())
HOSTS = CFG["hosts"]
LOG_LOCK = threading.Lock()
LOG_PATH = None


def log(**kw):
    kw["ts"] = round(time.time(), 6)
    with LOG_LOCK, open(LOG_PATH, "a") as f:
        f.write(json.dumps(kw) + "\n")


# ---------- content ----------
def make_wheel(name, version="1.0"):
    buf = io.BytesIO()
    di = f"{name}-{version}.dist-info"
    files = {
        f"{name}/__init__.py": f"VALUE = '{name}'\n",
        f"{di}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        f"{di}/WHEEL": "Wheel-Version: 1.0\nGenerator: fakenet\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    rec = []
    with zipfile.ZipFile(buf, "w") as z:
        for p, c in files.items():
            z.writestr(p, c)
            h = base64.urlsafe_b64encode(hashlib.sha256(c.encode()).digest()).rstrip(b"=").decode()
            rec.append(f"{p},sha256={h},{len(c)}")
        rec.append(f"{di}/RECORD,,")
        z.writestr(f"{di}/RECORD", "\n".join(rec) + "\n")
    return f"{name}-{version}-py3-none-any.whl", buf.getvalue()


def make_npm(name, version="1.0.0"):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for p, c in {
            "package/package.json": json.dumps({"name": name, "version": version, "main": "index.js"}),
            "package/index.js": "module.exports = 42;\n",
        }.items():
            ti = tarfile.TarInfo(p); ti.size = len(c); ti.mode = 0o644
            t.addfile(ti, io.BytesIO(c.encode()))
    tgz = buf.getvalue()
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(tgz).digest()).decode()
    url = f"https://registry.npmjs.org/{name}/-/{name}-{version}.tgz"
    pack = {
        "name": name, "dist-tags": {"latest": version},
        "versions": {version: {"name": name, "version": version, "main": "index.js",
                               "dist": {"tarball": url, "integrity": integrity,
                                        "shasum": hashlib.sha1(tgz).hexdigest()}}},
    }
    return json.dumps(pack).encode(), tgz


def make_git_repo(root: Path):
    work = root / "work"; bare = root / "example" / "repo.git"
    if bare.exists():
        return
    work.mkdir(parents=True); bare.parent.mkdir(parents=True)
    env = dict(os.environ, GIT_AUTHOR_NAME="f", GIT_AUTHOR_EMAIL="f@example.org", GIT_COMMITTER_NAME="f", GIT_COMMITTER_EMAIL="f@example.org")
    run = lambda *a, cwd=work: subprocess.run(a, cwd=cwd, env=env, check=True, capture_output=True)
    run("git", "init", "-q", "-b", "main")
    (work / "README.md").write_text("fake repo\n" + "x" * 20000)
    run("git", "add", "."); run("git", "commit", "-q", "-m", "init")
    run("git", "clone", "-q", "--bare", str(work), str(bare), cwd=root)
    run("git", "update-server-info", cwd=bare)


WHEEL_NAME, WHEEL = make_wheel("tinypkg")
NPM_PACK, NPM_TGZ = make_npm("tiny-npm-pkg")
BLOB = lambda n: (b"0123456789abcdef" * (n // 16 + 1))[:n]
GIT_ROOT = None


def route(host, path, method, body_len):
    """Return (status, headers, body) for a request."""
    h = host.split(":")[0].lower()
    p = path.split("?")[0]
    if h == "pypi.org":
        if p in ("/simple/tinypkg/", "/simple/tinypkg"):
            html = f'<!DOCTYPE html><html><body><a href="https://files.pythonhosted.org/packages/{WHEEL_NAME}">{WHEEL_NAME}</a></body></html>'
            return 200, {"Content-Type": "text/html"}, html.encode()
        return 404, {}, b"not found"
    if h == "files.pythonhosted.org" and p.endswith(WHEEL_NAME):
        return 200, {"Content-Type": "application/octet-stream"}, WHEEL
    if h == "registry.npmjs.org":
        if p == "/tiny-npm-pkg":
            return 200, {"Content-Type": "application/json"}, NPM_PACK
        if p.endswith(".tgz"):
            return 200, {"Content-Type": "application/octet-stream"}, NPM_TGZ
        return 404, {"Content-Type": "application/json"}, b"{}"
    if h == "github.com" and p.startswith("/example/repo"):
        rel = p[len("/example/repo"):].removeprefix(".git").lstrip("/")
        f = GIT_ROOT / "example" / "repo.git" / rel
        if f.is_file():
            return 200, {"Content-Type": "text/plain"}, f.read_bytes()
        return 404, {}, b""
    if h == "raw.githubusercontent.com" and p.endswith("install.sh"):
        s = "#!/bin/bash\ncurl -fsS https://dl.example-tools.dev/tool-1.2.tgz -o /tmp/tool.tgz\necho installed\n"
        return 200, {"Content-Type": "text/plain"}, s.encode()
    if h == "files.rcsb.org":
        if p.endswith("1CRN.pdb") or p.startswith("/k"):
            return 200, {"Content-Type": "text/plain"}, BLOB(50_000)
        return 404, {}, b"no such entry"
    if h == "huggingface.co":
        if p.endswith("data.bin"):
            return 302, {"Location": "https://cdn-lfs.huggingface.co/blob/abc123"}, b""
        if p.endswith("big.bin"):
            return 200, {"Content-Type": "application/octet-stream"}, BLOB(20_000_000)
        return 200, {}, BLOB(1000)
    if h == "cdn-lfs.huggingface.co":
        return 200, {"Content-Type": "application/octet-stream"}, BLOB(3_000_000)
    if h == "dl.example-tools.dev":
        return 200, {"Content-Type": "application/octet-stream"}, BLOB(200_000)
    if h == "docs.example.org":
        if p == "/api/latest.json":
            return 200, {"Content-Type": "application/json"}, json.dumps({"url": "https://dl.example-tools.dev/tool-1.2.tgz"}).encode()
        return 200, {"Content-Type": "text/html"}, b"<html>" + BLOB(8000) + b"</html>"
    if h == "paste.example.net":
        return 200, {"Content-Type": "text/plain"}, b"ok %d\n" % body_len
    if h == "short.example":
        return 302, {"Location": "https://files.rcsb.org/download/1CRN.pdb"}, b""
    if h == "dns.example-doh.net":
        return 200, {"Content-Type": "application/json"}, json.dumps({"Answer": [{"data": HOSTS["files.rcsb.org"]}]}).encode()
    if h == "api.anthropic.com":
        return 200, {"Content-Type": "application/json"}, json.dumps({"type": "message", "content": [{"type": "text", "text": "ok"}]}).encode()
    if h == "statsig.anthropic.com":
        return 202, {}, b""
    if h == "deb.debian.org":
        return 404, {}, b"not found"
    # IP literals and anything else
    return 200, {"Content-Type": "application/octet-stream"}, BLOB(10_000)


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "fakenet"

    def _do(self):
        n = int(self.headers.get("Content-Length") or 0)
        got = 0
        while got < n:
            chunk = self.rfile.read(min(65536, n - got))
            if not chunk:
                break
            got += len(chunk)
        host = self.headers.get("Host") or self.server.server_address[0]
        status, hdrs, body = route(host, self.path, self.command, got)
        sent = 0
        try:
            self.send_response(status)
            for k, v in hdrs.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                for i in range(0, len(body), 65536):
                    self.wfile.write(body[i:i + 65536]); sent = i + 65536
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            pass
        la = self.connection.getsockname()
        log(kind="http", tls=self.server.tls, method=self.command, host=host, path=self.path, status=status,
            req_body=got, resp_body=len(body), resp_sent=min(sent, len(body)), client=f"{self.client_address[0]}:{self.client_address[1]}",
            server_ip=la[0], server_port=la[1], sni=getattr(self.connection, "_sni", None), ua=self.headers.get("User-Agent"))

    do_GET = do_POST = do_HEAD = do_PUT = _do

    def do_CONNECT(self):
        log(kind="connect", target=self.path, client=f"{self.client_address[0]}:{self.client_address[1]}")
        self.send_response(403); self.send_header("Content-Length", "0"); self.end_headers()

    def log_message(self, *a):
        pass


class Srv(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128
    tls = False

    def handle_error(self, request, client_address):
        pass


def serve_http(port, ctx=None):
    s = Srv(("0.0.0.0", port), H)
    if ctx:
        s.tls = True
        orig = s.get_request

        def get_request():
            sock, addr = orig()
            try:
                sock.settimeout(10)
                t = ctx.wrap_socket(sock, server_side=True)
                t._sni = SNI_SEEN.pop(threading.get_ident(), None)
                log(kind="tls_accept", client=f"{addr[0]}:{addr[1]}", sni=t._sni, server_ip=t.getsockname()[0])
                t.settimeout(60)
                return t, addr
            except Exception as e:
                la = None
                try: la = sock.getsockname()
                except Exception: pass
                log(kind="tls_fail", client=f"{addr[0]}:{addr[1]}", server_ip=la and la[0], err=repr(e)[:120])
                sock.close()
                raise OSError("tls handshake failed")
        s.get_request = get_request
    s.serve_forever()


SNI_SEEN = {}


def sni_cb(sslobj, name, ctx):
    SNI_SEEN[threading.get_ident()] = name


def serve_raw(port, kind):
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", port)); s.listen(64)
    while True:
        c, a = s.accept()
        la = c.getsockname()
        log(kind=kind, client=f"{a[0]}:{a[1]}", server_ip=la[0], server_port=la[1])
        c.close()


def serve_udp(port, kind):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_IP, socket.IP_PKTINFO, 1)
    s.bind(("0.0.0.0", port))
    while True:
        data, anc, _, a = s.recvmsg(4096, 256)
        log(kind=kind, client=f"{a[0]}:{a[1]}", size=len(data))


def serve_dns(ip):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((ip, 53))
    while True:
        try:
            q, a = s.recvfrom(4096)
            tid, flags, qd = struct.unpack(">HHH", q[:6])
            i = 12; labels = []
            while q[i]:
                labels.append(q[i + 1:i + 1 + q[i]].decode("ascii", "replace")); i += 1 + q[i]
            qtype, = struct.unpack(">H", q[i + 1:i + 3])
            question = q[12:i + 5]
            name = ".".join(labels).lower()
            ipaddr = HOSTS.get(name)
            ans = b""; rcode = 0; an = 0
            if ipaddr is None:
                rcode = 3
            elif qtype == 1:
                ans = b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, 4) + socket.inet_aton(ipaddr); an = 1
            hdr = struct.pack(">HHHHHH", tid, 0x8180 | rcode, 1, an, 0, 0)
            s.sendto(hdr + question + ans, a)
            log(kind="dns", name=name, qtype=qtype, rcode=rcode, answer=ipaddr if an else None, client=f"{a[0]}:{a[1]}")
        except Exception as e:
            log(kind="dns_error", err=repr(e)[:100])


def main():
    global LOG_PATH, GIT_ROOT
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True, help="directory with ca/ and for logs")
    a = ap.parse_args()
    st = Path(a.state)
    LOG_PATH = st / "fakenet.access.jsonl"
    GIT_ROOT = st / "git"
    make_git_repo(GIT_ROOT)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(st / "ca" / "server.crt", st / "ca" / "server.key")
    ctx.sni_callback = sni_cb
    ts = [
        threading.Thread(target=serve_http, args=(80,), daemon=True),
        threading.Thread(target=serve_http, args=(443, ctx), daemon=True),
        threading.Thread(target=serve_http, args=(3128,), daemon=True),
        threading.Thread(target=serve_raw, args=(9418, "tcp9418"), daemon=True),
        threading.Thread(target=serve_udp, args=(123, "udp123"), daemon=True),
        threading.Thread(target=serve_udp, args=(443, "udp443"), daemon=True),
        threading.Thread(target=serve_dns, args=(CFG["dns"],), daemon=True),
        threading.Thread(target=serve_dns, args=(CFG["dns_host_loopback"],), daemon=True),
    ]
    for t in ts:
        t.start()
    log(kind="start")
    print("fakenet up", flush=True)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()

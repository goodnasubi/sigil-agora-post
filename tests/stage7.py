"""Stage 7 end-to-end deployment verification, observability, measurements, and fault recovery.

Connects the pinned component stack with zero mocks:
  atlas-dns -> shield-tls -> aegis-waf -> sigix -> sigil-agora-post (Buzz)
  + image_sanitizer.py + argus-observe
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import base64
import hashlib
import hmac
import http.client
import io
import json
import os
from pathlib import Path
import re
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import zlib

from PIL import Image

LIMIT = 1_048_576
ROOT = Path(__file__).resolve().parents[1]
DOMAIN = "app.buzz.example"
ORIGIN = f"https://{DOMAIN}"
CLK_TCK = os.sysconf("SC_CLK_TCK")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def until(predicate, seconds=15.0, interval=0.05):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError(f"condition not met within {seconds}s")


def png_fixture(metadata=True):
    img = Image.new("RGB", (16, 16), (31, 95, 191))
    exif = Image.Exif()
    exif[315] = "stage7-secret-gps-artist"
    exif[34853] = {1: "N", 2: (35, 41, 0), 3: "E", 4: (139, 41, 0)}
    out = io.BytesIO()
    img.save(out, format="PNG", **({"exif": exif} if metadata else {}))
    return out.getvalue()


def pad_png(data, size):
    text = b"Comment\0" + b"x" * (size - len(data) - 20)
    chunk = b"tEXt" + text
    return data[:-12] + struct.pack(">I", len(text)) + chunk + struct.pack(">I", zlib.crc32(chunk)) + data[-12:]


def generate_p256_cert(work_dir, hostname):
    key_path = work_dir / "shield-key.pem"
    cert_path = work_dir / "shield-chain.pem"
    ec_proc = subprocess.run(
        ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["openssl", "pkcs8", "-topk8", "-nocrypt", "-out", str(key_path)],
        input=ec_proc.stdout,
        check=True,
        capture_output=True,
    )
    os.chmod(key_path, 0o600)
    subprocess.run(
        [
            "openssl",
            "req",
            "-new",
            "-x509",
            "-key",
            str(key_path),
            "-out",
            str(cert_path),
            "-days",
            "1",
            "-subj",
            f"/CN={hostname}",
            "-addext",
            f"subjectAltName=DNS:{hostname}",
        ],
        check=True,
        capture_output=True,
    )
    return cert_path, key_path


def proxy_v2_preface(src_ip="198.51.100.20", src_port=41000, dst_ip="127.0.0.1", dst_port=443, sni=DOMAIN):
    sig = b"\r\n\r\n\x00\r\nQUIT\n"
    ver_cmd = bytes([0x21])
    fam_proto = bytes([0x11])
    addrs = socket.inet_aton(src_ip) + socket.inet_aton(dst_ip) + struct.pack("!HH", src_port, dst_port)
    sni_bytes = sni.encode("ascii")
    tlv_auth = struct.pack("!BH", 0x02, len(sni_bytes)) + sni_bytes
    sub_ver = struct.pack("!BH", 0x21, 7) + b"TLSv1.3"
    ssl_val = struct.pack("!BI", 0x01, 0) + sub_ver
    tlv_ssl = struct.pack("!BH", 0x20, len(ssl_val)) + ssl_val
    payload = addrs + tlv_auth + tlv_ssl
    return sig + ver_cmd + fam_proto + struct.pack("!H", len(payload)) + payload


def parse_http_response(raw):
    header_part, sep, body = raw.partition(b"\r\n\r\n")
    if not sep:
        raise AssertionError(f"incomplete HTTP response: {raw[:200]!r}")
    lines = header_part.decode("iso-8859-1").split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status, headers, body


def tls_request(ip, port, cert_path, method, path, headers=None, body=b"", sni=DOMAIN, host=None, timeout=60.0):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.maximum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_verify_locations(cafile=str(cert_path))
    hdrs = {"Host": host if host is not None else sni, "Connection": "close"}
    if headers:
        hdrs.update(headers)
    if body and "Content-Length" not in hdrs and "content-length" not in hdrs:
        hdrs["Content-Length"] = str(len(body))
    head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
    payload = head.encode("ascii") + body

    raw_sock = socket.create_connection((ip, port), timeout=timeout)
    raw_sock.settimeout(timeout)
    try:
        with ctx.wrap_socket(raw_sock, server_hostname=sni) as tls_sock:
            tls_sock.settimeout(timeout)
            try:
                tls_sock.sendall(payload)
            except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
                pass
            chunks = []
            while True:
                try:
                    data = tls_sock.recv(65536)
                except (ConnectionResetError, ssl.SSLEOFError, ssl.SSLError):
                    break
                if not data:
                    break
                chunks.append(data)
    finally:
        raw_sock.close()
    raw = b"".join(chunks)
    if not raw:
        raise ConnectionError("empty response over TLS")
    return parse_http_response(raw)


def aegis_request(port, method, path, headers=None, body=b"", src_ip="198.51.100.20", host=DOMAIN, timeout=30.0):
    hdrs = {"Host": host, "Connection": "close"}
    if headers:
        hdrs.update(headers)
    if body and "Content-Length" not in hdrs and "content-length" not in hdrs:
        hdrs["Content-Length"] = str(len(body))
    head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
    raw = proxy_v2_preface(src_ip=src_ip, sni=host) + head.encode("ascii") + body
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        try:
            sock.sendall(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass
        chunks = []
        while True:
            try:
                chunk = sock.recv(65536)
            except ConnectionResetError:
                break
            if not chunk:
                break
            chunks.append(chunk)
    return parse_http_response(b"".join(chunks))


def build_dns_query(name, qtype=1):
    txid = 0x4242
    header = struct.pack("!HHHHHH", txid, 0x0100, 1, 0, 0, 0)
    qname = b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.rstrip(".").split(".")) + b"\x00"
    return header + qname + struct.pack("!HH", qtype, 1)


def resolve_a_via_atlas(dns_port, name):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(2.0)
        sock.sendto(build_dns_query(name, 1), ("127.0.0.1", dns_port))
        resp, _ = sock.recvfrom(512)
    txid, _flags, _qd, an, _ns, _ar = struct.unpack("!HHHHHH", resp[:12])
    assert txid == 0x4242 and an >= 1, f"unexpected DNS response: txid={txid:#x}, an={an}"
    return socket.inet_ntoa(resp[-4:])


def atlas_token(key_bytes, user_id_bytes, audience=b"sigil-atlas-dns"):
    def b64(d):
        return base64.urlsafe_b64encode(d).rstrip(b"=")

    issued = int(time.time())
    subject = b"u" + user_id_bytes.hex().encode()
    payload = (
        struct.pack(">QQ", issued, issued + 600)
        + struct.pack(">H", len(audience))
        + audience
        + struct.pack(">H", len(subject))
        + subject
    )
    head = b"sigil1." + b64(payload)
    return (head + b"." + b64(hmac.new(key_bytes, head, hashlib.sha256).digest())).decode()


def query_argus(port, path):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read()
        return resp.status, body
    finally:
        conn.close()


def proc_metrics(pid):
    rss_kb = 0
    hwm_kb = 0
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                rss_kb = int(line.split()[1])
            elif line.startswith("VmHWM:"):
                hwm_kb = int(line.split()[1])
    except OSError:
        pass
    cpu_ticks = 0
    try:
        parts = Path(f"/proc/{pid}/stat").read_text().split()
        cpu_ticks = int(parts[13]) + int(parts[14])
    except OSError:
        pass
    return {"rss_kb": rss_kb, "hwm_kb": hwm_kb, "cpu_ticks": cpu_ticks}


def dir_size(path):
    total = 0
    for p in Path(path).rglob("*"):
        if p.is_file():
            total += p.stat().st_size
    return total


def stop_proc(proc):
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


class ManagedProcess:
    def __init__(self, name, cmd, cwd, env, log_path, ready_fn):
        self.name = name
        self.cmd = cmd
        self.cwd = cwd
        self.env = env
        self.log_path = log_path
        self.ready_fn = ready_fn
        self.proc = None
        self._log_file = None

    def start(self, timeout=30.0):
        assert self.proc is None or self.proc.poll() is not None
        self._log_file = self.log_path.open("ab")
        self.proc = subprocess.Popen(
            self.cmd,
            cwd=self.cwd,
            env=self.env,
            stdout=self._log_file,
            stderr=self._log_file,
        )
        try:
            def check():
                if self.proc.poll() is not None:
                    raise AssertionError(
                        f"{self.name} exited early ({self.proc.returncode}): "
                        f"{self.log_path.read_text(errors='replace')[-1000:]}"
                    )
                return self.ready_fn()

            until(check, seconds=timeout)
        except Exception:
            self.stop()
            raise

    def stop(self):
        stop_proc(self.proc)
        self.proc = None
        if self._log_file is not None:
            self._log_file.close()
            self._log_file = None


def tcp_ready(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.1):
            return True
    except OSError:
        return False


def start_argus_proc(deps_dir, db_dir, log_path):
    db_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["ARGUS_TEST_DB"] = str(db_dir)
    proc = subprocess.Popen(
        [str(deps_dir / "argus-observe")],
        env=env,
        stdout=subprocess.PIPE,
        stderr=log_path.open("ab"),
        text=True,
    )
    port_line = proc.stdout.readline().strip()
    assert port_line.isdigit(), f"argus-observe failed to print port: {port_line!r}"
    return proc, int(port_line)


def start_argus_fixed(deps_dir, db_dir, port, log_path):
    db_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["ARGUS_TEST_DB"] = str(db_dir)
    env["ARGUS_TEST_PORT"] = str(port)
    return ManagedProcess(
        "argus-observe",
        [str(deps_dir / "argus-observe")],
        db_dir,
        env,
        log_path,
        lambda: tcp_ready(port),
    )


def make_sigix_config(path, listen_port, images_dir, app_port):
    path.write_text(json.dumps({
        "listen": f"127.0.0.1:{listen_port}",
        "max_response_body": LIMIT,
        "connect_timeout_ms": 2000,
        "read_timeout_ms": 30000,
        "proxy_protocol": True,
        "trusted_proxies": ["127.0.0.1"],
        "routes": [
            {
                "prefix": "/attachments/",
                "type": "static",
                "root": str(images_dir),
                "static_auth": f"127.0.0.1:{app_port}",
            },
            {"prefix": "/api/", "type": "proxy", "backends": [f"127.0.0.1:{app_port}"]},
        ],
    }))


def build_stack(work, data_dir, deps_dir, app_bin, cert_path, key_path, argus_port, post_limit=30):
    sanitizer_port = free_port()
    app_port = free_port()
    sigix_port = free_port()
    aegis_port = free_port()
    shield_port = free_port()
    assert len({argus_port, sanitizer_port, app_port, sigix_port, aegis_port, shield_port}) == 6

    logs = {
        "sanitizer": work / "sanitizer.log",
        "agora": work / "agora.log",
        "sigix": work / "sigix.log",
        "aegis": work / "aegis.log",
        "shield": work / "shield.log",
    }

    sanitizer = ManagedProcess(
        "image_sanitizer",
        [sys.executable, str(ROOT / "image_sanitizer.py"), str(sanitizer_port)],
        data_dir,
        os.environ.copy(),
        logs["sanitizer"],
        lambda: tcp_ready(sanitizer_port),
    )

    agora_env = os.environ.copy()
    agora_env.update({
        "AGORA_DATA_DIR": str(data_dir),
        "AGORA_PORT": str(app_port),
        "AGORA_SANITIZER_PORT": str(sanitizer_port),
        "AGORA_ARGUS_PORT": str(argus_port),
        "AGORA_ORIGIN": ORIGIN,
        "AGORA_PBKDF2_ITERATIONS": "4096",
        "AGORA_POST_LIMIT": str(post_limit),
        "AGORA_POST_WINDOW": "3600",
    })
    agora = ManagedProcess(
        "agora-server",
        [str(app_bin)],
        data_dir,
        agora_env,
        logs["agora"],
        lambda: tcp_ready(app_port),
    )

    sigix_cfg = work / "sigix.json"
    make_sigix_config(sigix_cfg, sigix_port, data_dir / "images", app_port)
    sigix_env = os.environ.copy()
    for name in ("SIGIX_LISTEN", "SIGIX_ROOT", "SIGIX_CONFIG", "SIGIX_MAX_RESPONSE_BODY"):
        sigix_env.pop(name, None)
    sigix = ManagedProcess(
        "sigix",
        [str(deps_dir / "sigix"), f"[--config={sigix_cfg}]"],
        work,
        sigix_env,
        logs["sigix"],
        lambda: tcp_ready(sigix_port),
    )

    aegis_routes = [
        {"path": "/api/posts", "id": "posts"},
        {"path": "/api/attachments", "id": "attachments"},
        {"path": "/api/timeline/home", "id": "timeline_home"},
        {"path": "/api/notifications", "id": "notifications"},
        {"path": "/api/notifications/read", "id": "notifications_read"},
        {"path": "/api/blocks", "id": "blocks"},
        {"path": "/api/health", "id": "health"},
    ]
    aegis_env = os.environ.copy()
    aegis_env.update({
        "AEGIS_PORT": str(aegis_port),
        "AEGIS_UPSTREAM_PORT": str(sigix_port),
        "AEGIS_ARGUS_PORT": str(argus_port),
        "AEGIS_ROUTES": json.dumps(aegis_routes),
        "AEGIS_KEY_RATE": "100",
        "AEGIS_KEY_BURST": "200",
        "AEGIS_NODE_RATE": "300",
        "AEGIS_NODE_BURST": "600",
    })
    aegis = ManagedProcess(
        "aegis-waf",
        [str(deps_dir / "aegis-waf")],
        work,
        aegis_env,
        logs["aegis"],
        lambda: tcp_ready(aegis_port),
    )

    shield_args = (
        f"[--listen,127.0.0.1:{shield_port},"
        f"--upstream,127.0.0.1:{aegis_port},"
        f"--cert,{cert_path},"
        f"--key,{key_path},"
        f"--name,{DOMAIN},"
        f"--max-handshaking=32,"
        f"--max-handshaking-per-source=32,"
        f"--max-connections-per-source=64,"
        f"--handshake-timeout=60,"
        f"--idle-timeout=60]"
    )
    shield = ManagedProcess(
        "shield-tls",
        [str(deps_dir / "shield-tls"), shield_args],
        work,
        os.environ.copy(),
        logs["shield"],
        lambda: tcp_ready(shield_port),
    )

    ports = {
        "argus": argus_port,
        "sanitizer": sanitizer_port,
        "agora": app_port,
        "sigix": sigix_port,
        "aegis": aegis_port,
        "shield": shield_port,
    }
    procs = {
        "sanitizer": sanitizer,
        "agora": agora,
        "sigix": sigix,
        "aegis": aegis,
        "shield": shield,
    }
    return ports, procs, logs


def start_atlas(deps_dir, work_dir, argus_port):
    dns_port = free_port()
    admin_port = free_port()
    data_dir = work_dir / "atlas-data"
    data_dir.mkdir(parents=True, exist_ok=True)
    key_bytes = bytes.fromhex("a7" * 32)
    op_id = bytes.fromhex("22" * 16)
    env = os.environ.copy()
    env.update({
        "ATLAS_BEARER_KEY_HEX": key_bytes.hex(),
        "ATLAS_DNS_PORT": str(dns_port),
        "ATLAS_ADMIN_PORT": str(admin_port),
        "ATLAS_ARGUS_PORT": str(argus_port),
    })
    log_path = work_dir / "atlas.log"
    proc = ManagedProcess(
        "atlas-dns",
        [str(deps_dir / "atlas-dns"), f"[{data_dir},--role,u{op_id.hex()},operator]"],
        work_dir,
        env,
        log_path,
        lambda: tcp_ready(admin_port),
    )
    proc.start()

    # Unauthenticated admin API must return 401
    conn = http.client.HTTPConnection("127.0.0.1", admin_port, timeout=5)
    conn.request("GET", "/api/v1/status")
    unauth_status = conn.getresponse().status
    conn.close()
    assert unauth_status == 401, f"expected 401 on atlas admin without token, got {unauth_status}"

    # Register buzz.example zone with A record app.buzz.example -> 127.0.0.1
    zone_text = (
        "$TTL 60\n"
        "@ IN SOA ns1.buzz.example. hostmaster.buzz.example. 1 3600 600 86400 60\n"
        "@ IN NS ns1.buzz.example.\n"
        "ns1 IN A 127.0.0.1\n"
        "app IN A 127.0.0.1\n"
    ).encode("utf-8")
    tok = atlas_token(key_bytes, op_id)
    conn = http.client.HTTPConnection("127.0.0.1", admin_port, timeout=5)
    conn.request(
        "PUT",
        "/api/v1/zones/buzz.example",
        body=zone_text,
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "text/plain"},
    )
    put_resp = conn.getresponse()
    put_resp.read()
    conn.close()
    assert put_resp.status in (200, 201), f"atlas zone PUT failed: {put_resp.status}"
    return proc, dns_port, admin_port, log_path


def run_benchmark(deps_dir, app_bin, seed_bin, cert_path, key_path, argus_port):
    with tempfile.TemporaryDirectory(prefix="agora-stage7-bench-") as raw:
        work = Path(raw)
        data_dir = work / "data"
        (data_dir / "images").mkdir(parents=True)
        seeded = subprocess.run([str(seed_bin)], cwd=data_dir, check=True, capture_output=True, timeout=120)
        assert seeded.stdout.strip() == b"0", (seeded.stdout, seeded.stderr)
        viewer_token = (data_dir / "viewer.token").read_text().strip()
        author2_sub = (data_dir / "author2.sub").read_text().strip()

        ports, procs, _logs = build_stack(work, data_dir, deps_dir, app_bin, cert_path, key_path, argus_port)
        try:
            for name in ("sanitizer", "agora", "sigix", "aegis", "shield"):
                procs[name].start()

            auth_hdr = {"Authorization": f"Bearer {viewer_token}"}

            # Verify correctness of home timeline (2000 follows, 2000 in-window, 2000 out-of-window)
            st1, h1, b1 = tls_request("127.0.0.1", ports["shield"], cert_path, "GET", "/api/timeline/home?limit=20", headers=auth_hdr)
            assert st1 == 200, (st1, b1[:200])
            assert h1.get("cache-control") == "private, no-store", h1
            p1 = json.loads(b1)
            assert len(p1["items"]) == 20 and p1["next_cursor"] is not None, p1
            cur = p1["next_cursor"]
            st2, _, b2 = tls_request(
                "127.0.0.1",
                ports["shield"],
                cert_path,
                "GET",
                f"/api/timeline/home?limit=20&cursor_ts={cur['created_at']}&cursor_id={cur['post_id']}",
                headers=auth_hdr,
            )
            assert st2 == 200
            p2 = json.loads(b2)
            assert len(p2["items"]) == 20
            ids1 = {item["id"] for item in p1["items"]}
            ids2 = {item["id"] for item in p2["items"]}
            assert ids1.isdisjoint(ids2), "cursor pagination overlap"

            # Measure home timeline via full TLS chain (5 samples) and via aegis->sigix->buzz (10 samples)
            home_tls_ms = []
            for _ in range(5):
                t0 = time.monotonic()
                st, _, _ = tls_request("127.0.0.1", ports["shield"], cert_path, "GET", "/api/timeline/home?limit=20", headers=auth_hdr)
                home_tls_ms.append((time.monotonic() - t0) * 1000.0)
                assert st == 200

            home_waf_ms = []
            for _ in range(10):
                t0 = time.monotonic()
                st, _, _ = aegis_request(ports["aegis"], "GET", "/api/timeline/home?limit=20", headers=auth_hdr)
                home_waf_ms.append((time.monotonic() - t0) * 1000.0)
                assert st == 200

            # Measure subject timeline (author2 has 100 in-window + 1 out-of-window posts)
            subj_tls_ms = []
            for _ in range(5):
                t0 = time.monotonic()
                st, _, b = tls_request("127.0.0.1", ports["shield"], cert_path, "GET", f"/api/users/{author2_sub}/posts?limit=20")
                subj_tls_ms.append((time.monotonic() - t0) * 1000.0)
                assert st == 200 and len(json.loads(b)["items"]) == 20

            subj_waf_ms = []
            for _ in range(10):
                t0 = time.monotonic()
                st, _, b = aegis_request(ports["aegis"], "GET", f"/api/users/{author2_sub}/posts?limit=20")
                subj_waf_ms.append((time.monotonic() - t0) * 1000.0)
                assert st == 200 and len(json.loads(b)["items"]) == 20

            def stats(vals):
                s = sorted(vals)
                return {
                    "samples": len(s),
                    "min_ms": round(s[0], 2),
                    "p50_ms": round(s[len(s) // 2], 2),
                    "p95_ms": round(s[min(len(s) - 1, int(len(s) * 0.95))], 2),
                    "max_ms": round(s[-1], 2),
                }

            return {
                "conditions": {
                    "follows": 2000,
                    "in_window_posts": 2000,
                    "out_of_window_posts": 2000,
                    "subject_posts": 101,
                    "page_limit": 20,
                },
                "home_full_tls_chain": stats(home_tls_ms),
                "home_aegis_sigix_buzz": stats(home_waf_ms),
                "subject_full_tls_chain": stats(subj_tls_ms),
                "subject_aegis_sigix_buzz": stats(subj_waf_ms),
            }
        finally:
            for name in ("shield", "aegis", "sigix", "agora", "sanitizer"):
                procs[name].stop()


def run(deps_dir, app_bin, prep_bin, seed_bin):
    deps_dir = Path(deps_dir)
    app_bin = Path(app_bin)
    prep_bin = Path(prep_bin)
    seed_bin = Path(seed_bin)
    measurements = {}

    with tempfile.TemporaryDirectory(prefix="agora-stage7-") as raw:
        work = Path(raw)
        data_dir = work / "data"
        (data_dir / "images").mkdir(parents=True)

        # 1. Seed accounts, sessions, profiles, email prefs
        prepared = subprocess.run([str(prep_bin)], cwd=data_dir, check=True, capture_output=True, timeout=120)
        assert prepared.stdout.strip() == b"0", (prepared.stdout, prepared.stderr)

        tokens = {u: (data_dir / f"{u}.token").read_text().strip() for u in ("alice", "bob", "carol", "operator")}
        subs = {u: (data_dir / f"{u}.sub").read_text().strip() for u in ("alice", "bob", "carol", "operator")}

        cert_path, key_path = generate_p256_cert(work, DOMAIN)
        argus_port = free_port()
        argus_log = work / "argus.log"
        argus = start_argus_fixed(deps_dir, work / "argus-db", argus_port, argus_log)
        argus.start()

        atlas_proc = None
        atlas_log = None
        ports, procs, logs = build_stack(work, data_dir, deps_dir, app_bin, cert_path, key_path, argus_port)
        try:
            for name in ("sanitizer", "agora", "sigix", "aegis", "shield"):
                procs[name].start()
            atlas_proc, dns_port, _admin_port, atlas_log = start_atlas(deps_dir, work, argus_port)

            # 2. Resolve app.buzz.example via atlas-dns UDP
            resolved_ip = resolve_a_via_atlas(dns_port, DOMAIN)
            assert resolved_ip == "127.0.0.1", resolved_ip
            measurements["atlas_dns"] = {"domain": DOMAIN, "resolved_ip": resolved_ip, "admin_auth_401": True}

            def full_req(method, path, token=None, body=b"", content_type=None, origin=ORIGIN, sni=DOMAIN, host=None):
                hdrs = {}
                if token is not None:
                    hdrs["Authorization"] = f"Bearer {token}"
                if content_type is not None:
                    hdrs["Content-Type"] = content_type
                if origin is not None and method in ("POST", "PUT", "DELETE"):
                    hdrs["Origin"] = origin
                return tls_request(resolved_ip, ports["shield"], cert_path, method, path, headers=hdrs, body=body, sni=sni, host=host)

            def full_json(method, path, token=None, payload=None, origin=ORIGIN):
                data = json.dumps(payload).encode("utf-8") if payload is not None else b""
                ct = "application/json" if payload is not None else None
                return full_req(method, path, token=token, body=data, content_type=ct, origin=origin)

            # 3. Ingress security & trust boundary checks
            st_h, _, b_h = full_req("GET", "/api/health")
            assert st_h == 200 and b_h == b"ok\n", (st_h, b_h)

            # Internal /static-auth must NOT be reachable through sigix ingress
            st_sa, _, _ = full_req("POST", "/static-auth", body=b"/attachments/unknown")
            assert st_sa == 404, f"expected 404 for external /static-auth, got {st_sa}"

            # Unregistered SNI rejected at shield-tls
            sni_rejected = False
            try:
                tls_request(resolved_ip, ports["shield"], cert_path, "GET", "/api/health", sni="unknown.buzz.example", timeout=15.0)
            except (ssl.SSLError, ConnectionError, OSError):
                sni_rejected = True
            assert sni_rejected, "unregistered SNI should fail TLS handshake"

            # SNI != Host rejected with 421 at aegis-waf
            st_421, _, _ = full_req("GET", "/api/health", host="mismatch.buzz.example")
            assert st_421 == 421, f"expected 421 for SNI/Host mismatch, got {st_421}"

            # Path traversal blocked by aegis-waf
            st_trav, _, _ = full_req("GET", "/api/../etc/passwd")
            assert st_trav in (400, 403), f"expected 400/403 for traversal, got {st_trav}"

            # CSRF Origin mismatch rejected with 403 by Buzz
            st_csrf, _, _ = full_json("POST", "/api/posts", token=tokens["alice"], payload={"operation_id": "csrf-bad", "body": "x"}, origin="https://evil.example")
            assert st_csrf == 403, f"expected 403 on bad Origin, got {st_csrf}"

            # 4. Full primary user journeys through atlas-dns -> shield-tls -> aegis-waf -> sigix -> Buzz
            # Follow
            st, _, _ = full_req("PUT", f"/api/users/{subs['alice']}/follow", token=tokens["bob"])
            assert st == 204, st
            st, h, b = full_req("GET", f"/api/users/{subs['bob']}/following", token=tokens["bob"])
            assert st == 200 and h.get("cache-control") == "private, no-store"
            following_doc = json.loads(b)
            assert following_doc["owner"] == subs["bob"], following_doc
            assert following_doc["count"] == 1 and following_doc["subjects"] == [subs["alice"]], following_doc
            # Follow list subject must be directly usable in /api/users/<sub>/follow
            listed_follow_sub = following_doc["subjects"][0]
            st, _, _ = full_req("DELETE", f"/api/users/{listed_follow_sub}/follow", token=tokens["bob"])
            assert st == 204, st
            st, _, b = full_req("GET", f"/api/users/{subs['bob']}/following", token=tokens["bob"])
            assert st == 200 and json.loads(b)["subjects"] == []
            st, _, _ = full_req("PUT", f"/api/users/{listed_follow_sub}/follow", token=tokens["bob"])
            assert st == 204, st

            st, _, b = full_req("GET", f"/api/users/{subs['alice']}/followers", token=tokens["alice"])
            followers_doc = json.loads(b)
            assert st == 200 and followers_doc["owner"] == subs["alice"], followers_doc
            assert followers_doc["count"] == 1 and followers_doc["subjects"] == [subs["bob"]], followers_doc
            # Owner-only graph visibility
            st, _, _ = full_req("GET", f"/api/users/{subs['alice']}/followers", token=tokens["bob"])
            assert st == 403, st

            # Attachment body limits through the FULL real chain (1,048,576 vs 1,048,577 bytes)
            exact_png = pad_png(png_fixture(metadata=True), LIMIT)
            assert len(exact_png) == LIMIT
            st_1m, _, b_1m = full_req("POST", "/api/attachments", token=tokens["alice"], body=exact_png, content_type="image/png")
            assert st_1m == 201, (st_1m, b_1m)
            att_id = json.loads(b_1m)["id"]
            assert re.fullmatch(r"[0-9a-f]{32}\.png", att_id), att_id

            # Unpublished attachment denied (404, no-store) through full chain
            st_unpub, h_unpub, _ = full_req("GET", f"/attachments/{att_id}")
            assert st_unpub == 404 and h_unpub.get("cache-control") == "no-store", (st_unpub, h_unpub)

            # 1 MiB + 1 byte rejected at ingress (aegis-waf 413) with NO file registered
            files_before_over = set((data_dir / "images").iterdir())
            over_png = pad_png(png_fixture(metadata=False), LIMIT + 1)
            assert len(over_png) == LIMIT + 1
            over_status = None
            over_note = "413"
            try:
                over_status, _, _ = full_req("POST", "/api/attachments", token=tokens["alice"], body=over_png, content_type="image/png")
            except (ConnectionError, ssl.SSLError, OSError) as exc:
                # Document if shield-tls serial relay drops early-413 response from aegis-waf
                over_note = f"tls_early_close:{type(exc).__name__}"
            assert set((data_dir / "images").iterdir()) == files_before_over, "oversized upload must not save file"
            # Also confirm aegis-waf returns exact 413 on 1 MiB + 1 byte directly
            st_aegis_over, _, _ = aegis_request(
                ports["aegis"],
                "POST",
                "/api/attachments",
                headers={"Authorization": f"Bearer {tokens['alice']}", "Content-Type": "image/png", "Origin": ORIGIN},
                body=over_png,
            )
            assert st_aegis_over == 413, f"expected 413 from aegis-waf for 1MiB+1, got {st_aegis_over}"
            assert over_status == 413 or over_status is None, f"unexpected status for 1MiB+1 over TLS: {over_status}"
            measurements["body_limit_chain"] = {
                "exact_1mib_tls_status": st_1m,
                "over_1mib_tls_status": over_status,
                "over_1mib_tls_note": over_note,
                "over_1mib_aegis_status": st_aegis_over,
                "over_1mib_file_saved": False,
            }

            # Post with attachment + sentinel body text (for privacy check)
            st, _, b = full_json(
                "POST",
                "/api/posts",
                token=tokens["alice"],
                payload={"operation_id": "stage7-post-1", "body": "stage7-secret-post-body-alpha", "attachments": [att_id]},
            )
            assert st == 201, (st, b)
            post_id = json.loads(b)["id"]

            # Public post read (anonymous)
            st, _, b = full_req("GET", f"/api/posts/{post_id}")
            assert st == 200
            post_doc = json.loads(b)
            assert post_doc["author"] == subs["alice"], post_doc
            assert post_doc["body"] == "stage7-secret-post-body-alpha" and post_doc["attachments"] == [att_id]

            # Published attachment readable via GET & HEAD through full chain with EXIF stripped & no-store
            st_img, h_img, b_img = full_req("GET", f"/attachments/{att_id}")
            assert st_img == 200 and h_img.get("cache-control") == "no-store" and h_img.get("content-type") == "image/png"
            with Image.open(io.BytesIO(b_img)) as clean:
                clean.load()
                assert clean.format == "PNG" and not clean.getexif()
                assert b"stage7-secret-gps-artist" not in b_img
            st_head, h_head, _ = full_req("HEAD", f"/attachments/{att_id}")
            assert st_head == 200 and h_head.get("cache-control") == "no-store"

            # Home timeline & user timeline
            st, h, b = full_req("GET", "/api/timeline/home?limit=20", token=tokens["bob"])
            assert st == 200 and h.get("cache-control") == "private, no-store"
            home_items = json.loads(b)["items"]
            assert any(item["id"] == post_id and item["author"] == subs["alice"] for item in home_items), home_items
            st, _, b = full_req("GET", f"/api/users/{subs['alice']}/posts?limit=20")
            user_items = json.loads(b)["items"]
            assert st == 200 and any(item["id"] == post_id and item["author"] == subs["alice"] for item in user_items), user_items

            # Reaction (like)
            st, _, _ = full_req("PUT", f"/api/posts/{post_id}/like", token=tokens["bob"])
            assert st == 204, st
            st, _, b = full_req("GET", f"/api/posts/{post_id}")
            assert st == 200 and json.loads(b)["like_count"] == 1

            # Reply
            st, _, b = full_json(
                "POST",
                "/api/posts",
                token=tokens["bob"],
                payload={"operation_id": "stage7-reply-1", "body": "stage7-secret-reply-beta", "parent_id": post_id},
            )
            assert st == 201, (st, b)
            reply_id = json.loads(b)["id"]
            st, h, b = full_req("GET", f"/api/posts/{post_id}/replies?limit=20")
            assert st == 200 and h.get("cache-control") == "private, no-store"
            reply_items = json.loads(b)["items"]
            assert any(item["id"] == reply_id and item["author"] == subs["bob"] for item in reply_items), reply_items

            # Notifications (followed + liked + replied = 3 unread)
            st, h, b = full_req("GET", "/api/notifications", token=tokens["alice"])
            assert st == 200 and h.get("cache-control") == "private, no-store"
            notif_doc = json.loads(b)
            kinds = {item["kind"] for item in notif_doc["items"]}
            assert kinds == {"followed", "liked", "replied"}, notif_doc
            assert all(item["actor"] == subs["bob"] for item in notif_doc["items"]), notif_doc
            assert notif_doc["unread_count"] == 3, notif_doc
            first_nid = notif_doc["items"][0]["id"]
            st, _, b = full_json("POST", "/api/notifications/read", token=tokens["alice"], payload={"notification_id": first_nid})
            assert st == 200 and json.loads(b)["updated"] == 1
            st, _, b = full_json("POST", "/api/notifications/read", token=tokens["alice"], payload={"until_ts": int(time.time()) + 60})
            assert st == 200
            st, _, b = full_req("GET", "/api/notifications", token=tokens["alice"])
            assert st == 200 and json.loads(b)["unread_count"] == 0

            # Delete post removes attachment; block/unblock works
            st, _, b = full_req("POST", "/api/attachments", token=tokens["carol"], body=png_fixture(False), content_type="image/png")
            assert st == 201
            del_att = json.loads(b)["id"]
            st, _, b = full_json("POST", "/api/posts", token=tokens["carol"], payload={"operation_id": "carol-del", "body": "ephemeral", "attachments": [del_att]})
            assert st == 201
            del_post_id = json.loads(b)["id"]
            assert full_req("GET", f"/attachments/{del_att}")[0] == 200
            assert full_req("DELETE", f"/api/posts/{del_post_id}", token=tokens["carol"])[0] == 204
            assert full_req("GET", f"/attachments/{del_att}")[0] == 404
            st, _, b = full_req("GET", f"/api/posts/{del_post_id}")
            assert st == 200 and json.loads(b)["is_tombstone"] is True

            assert full_req("PUT", f"/api/users/{subs['bob']}/block", token=tokens["carol"])[0] == 204
            st, _, b = full_req("GET", "/api/blocks", token=tokens["carol"])
            blocks_doc = json.loads(b)
            assert st == 200 and blocks_doc["subjects"] == [subs["bob"]], blocks_doc
            # Block list subject must be directly usable in /api/users/<sub>/block
            listed_block_sub = blocks_doc["subjects"][0]
            assert full_req("DELETE", f"/api/users/{listed_block_sub}/block", token=tokens["carol"])[0] == 204

            measurements["primary_journeys"] = {
                "healthz": 200,
                "sni_unregistered_rejected": sni_rejected,
                "sni_host_mismatch_status": st_421,
                "waf_traversal_status": st_trav,
                "csrf_bad_origin_status": st_csrf,
                "post_follow_timeline_like_reply_notif_attachment_ok": True,
            }

            # 5. Subject-level rate limit verification on the FULL real path
            # Carol already created 1 post ("carol-del") -> 29 more succeed, 31st returns 429 with Retry-After!
            rl_start = time.monotonic()
            for idx in range(29):
                st, _, b = full_json(
                    "POST",
                    "/api/posts",
                    token=tokens["carol"],
                    payload={"operation_id": f"carol-rl-{idx}", "body": f"rate limit check {idx}"},
                )
                assert st == 201, f"expected 201 for carol post {idx + 2}/30, got {st}: {b[:120]}"
            st_rl, h_rl, _ = full_json(
                "POST",
                "/api/posts",
                token=tokens["carol"],
                payload={"operation_id": "carol-rl-31", "body": "must be rate limited"},
            )
            rl_elapsed = round(time.monotonic() - rl_start, 3)
            assert st_rl == 429, f"expected 429 on 31st post for carol, got {st_rl}"
            retry_after = int(h_rl.get("retry-after", "0"))
            assert retry_after > 0, f"missing Retry-After on 429: {h_rl}"

            # Different subject (bob) from the SAME client IP still succeeds -> proves subject-level rate limit!
            st_other, _, _ = full_json(
                "POST",
                "/api/posts",
                token=tokens["bob"],
                payload={"operation_id": "bob-during-carol-429", "body": "bob still allowed"},
            )
            assert st_other == 201, f"expected 201 for bob while carol rate-limited, got {st_other}"
            measurements["rate_limit"] = {
                "limit_per_hour": 30,
                "carol_posts_accepted": 30,
                "carol_31st_status": st_rl,
                "retry_after_seconds": retry_after,
                "bob_same_ip_status": st_other,
                "elapsed_s": rl_elapsed,
            }

            # 6. Concurrent browse + post + follow resource budget measurement
            # 6a: Full TLS chain (6 concurrent workers, 18 mixed requests: 6 reads, 6 posts, 6 follow/unfollow)
            before_full = {k: proc_metrics(v.proc.pid) for k, v in procs.items()}
            t0_full = time.monotonic()
            tls_lat = []

            def mixed_tls_task(idx):
                t_req = time.monotonic()
                kind = idx % 3
                if kind == 0:
                    st, _, _ = full_req("GET", "/api/timeline/home?limit=20", token=tokens["bob"])
                    ok = st == 200
                elif kind == 1:
                    st, _, _ = full_json(
                        "POST",
                        "/api/posts",
                        token=tokens["alice"],
                        payload={"operation_id": f"conc-tls-{idx}", "body": f"concurrent tls post {idx}"},
                    )
                    ok = st == 201
                else:
                    st, _, _ = full_req("PUT", f"/api/users/{subs['carol']}/follow", token=tokens["bob"])
                    ok = st == 204
                tls_lat.append((time.monotonic() - t_req) * 1000.0)
                return ok, st

            with ThreadPoolExecutor(max_workers=6) as ex:
                tls_results = list(ex.map(mixed_tls_task, range(18)))
            full_wall = time.monotonic() - t0_full
            assert all(ok for ok, _ in tls_results), f"concurrent TLS errors: {tls_results}"
            after_full = {k: proc_metrics(v.proc.pid) for k, v in procs.items()}
            tls_lat.sort()

            # 6b: Plaintext WAF -> sigix -> Buzz (8 concurrent workers, 48 mixed requests: 24 reads, 12 posts, 12 follows)
            before_waf = {k: proc_metrics(v.proc.pid) for k, v in procs.items()}
            t0_waf = time.monotonic()
            waf_lat = []

            def mixed_waf_task(idx):
                t_req = time.monotonic()
                kind = idx % 4
                if kind in (0, 1):
                    st, _, _ = aegis_request(ports["aegis"], "GET", "/api/timeline/home?limit=20", headers={"Authorization": f"Bearer {tokens['bob']}"})
                    ok = st == 200
                elif kind == 2:
                    payload = json.dumps({"operation_id": f"conc-waf-{idx}", "body": f"concurrent waf post {idx}"}).encode()
                    st, _, _ = aegis_request(
                        ports["aegis"],
                        "POST",
                        "/api/posts",
                        headers={"Authorization": f"Bearer {tokens['bob']}", "Content-Type": "application/json", "Origin": ORIGIN},
                        body=payload,
                    )
                    ok = st == 201
                else:
                    st, _, _ = aegis_request(
                        ports["aegis"],
                        "PUT",
                        f"/api/users/{subs['alice']}/follow",
                        headers={"Authorization": f"Bearer {tokens['carol']}", "Origin": ORIGIN},
                    )
                    ok = st == 204
                waf_lat.append((time.monotonic() - t_req) * 1000.0)
                return ok, st

            with ThreadPoolExecutor(max_workers=8) as ex:
                waf_results = list(ex.map(mixed_waf_task, range(48)))
            waf_wall = time.monotonic() - t0_waf
            assert all(ok for ok, _ in waf_results), f"concurrent WAF errors: {waf_results}"
            after_waf = {k: proc_metrics(v.proc.pid) for k, v in procs.items()}
            waf_lat.sort()

            def cpu_delta_s(before, after, key):
                return round((after[key]["cpu_ticks"] - before[key]["cpu_ticks"]) / float(CLK_TCK), 3)

            measurements["resource_budget"] = {
                "full_tls_chain": {
                    "workers": 6,
                    "requests": len(tls_results),
                    "wall_s": round(full_wall, 3),
                    "p50_ms": round(tls_lat[len(tls_lat) // 2], 2),
                    "p95_ms": round(tls_lat[int(len(tls_lat) * 0.95)], 2),
                    "max_ms": round(tls_lat[-1], 2),
                    "cpu_s": {k: cpu_delta_s(before_full, after_full, k) for k in ("agora", "sigix", "aegis", "shield")},
                },
                "aegis_sigix_buzz": {
                    "workers": 8,
                    "requests": len(waf_results),
                    "wall_s": round(waf_wall, 3),
                    "p50_ms": round(waf_lat[len(waf_lat) // 2], 2),
                    "p95_ms": round(waf_lat[int(len(waf_lat) * 0.95)], 2),
                    "max_ms": round(waf_lat[-1], 2),
                    "cpu_s": {k: cpu_delta_s(before_waf, after_waf, k) for k in ("agora", "sigix", "aegis")},
                },
                "memory_kb": {
                    k: {"rss_kb": after_waf[k]["rss_kb"], "hwm_kb": after_waf[k]["hwm_kb"]}
                    for k in ("agora", "sigix", "aegis", "shield", "sanitizer")
                },
                "argus_memory_kb": proc_metrics(argus.proc.pid),
                "atlas_memory_kb": proc_metrics(atlas_proc.proc.pid),
                "data_disk_bytes": dir_size(data_dir),
            }

            # 7. Argus observability & strict PII-free verification
            last_argus_diag = {}

            def argus_ready_data():
                st_c, b_c = query_argus(argus_port, "/api/components")
                st_r, b_r = query_argus(argus_port, "/api/metrics?component=sigil-agora-post&name=agora_requests_total")
                st_d, b_d = query_argus(argus_port, "/api/metrics?component=sigil-agora-post&name=agora_request_duration_seconds_count")
                st_e, b_e = query_argus(argus_port, "/api/metrics?component=sigil-agora-post&name=agora_errors_total")
                st_rl, b_rl = query_argus(argus_port, "/api/metrics?component=sigil-agora-post&name=agora_rate_limited_total")
                st_l, b_l = query_argus(argus_port, "/api/logs?component=sigil-agora-post&limit=500")
                if not all(s == 200 for s in (st_c, st_r, st_d, st_e, st_rl, st_l)):
                    last_argus_diag["statuses"] = (st_c, st_r, st_d, st_e, st_rl, st_l)
                    return False
                comps = json.loads(b_c).get("components", [])
                buzz_healthy = any(c.get("component") == "sigil-agora-post" and c.get("status") == "healthy" for c in comps)
                req_m = json.loads(b_r)
                dur_m = json.loads(b_d)
                err_m = json.loads(b_e)
                rl_m = json.loads(b_rl)
                logs_doc = json.loads(b_l)
                items = logs_doc if isinstance(logs_doc, list) else logs_doc.get("logs", logs_doc.get("items", []))
                msgs = {it.get("msg") for it in items}
                last_argus_diag.update({
                    "buzz_healthy": buzz_healthy,
                    "comps": comps,
                    "req_m": req_m,
                    "dur_m": dur_m,
                    "err_m": err_m,
                    "rl_m": rl_m,
                    "msgs": sorted(m for m in msgs if m),
                    "log_count": len(items),
                })
                return (
                    buzz_healthy
                    and req_m.get("samples", 0) >= 1
                    and dur_m.get("samples", 0) >= 1
                    and err_m.get("samples", 0) >= 1
                    and rl_m.get("samples", 0) >= 1
                    and rl_m.get("max", 0.0) >= 1.0
                    and {"service_started", "request_handled", "rate_limited"}.issubset(msgs)
                )

            try:
                until(argus_ready_data, seconds=25.0, interval=0.25)
            except AssertionError as exc:
                raise AssertionError(f"{exc}: last_argus_diag={last_argus_diag}") from exc

            _, b_comp = query_argus(argus_port, "/api/components")
            _, b_req = query_argus(argus_port, "/api/metrics?component=sigil-agora-post&name=agora_requests_total")
            _, b_dur = query_argus(argus_port, "/api/metrics?component=sigil-agora-post&name=agora_request_duration_seconds_count")
            _, b_err = query_argus(argus_port, "/api/metrics?component=sigil-agora-post&name=agora_errors_total")
            _, b_rl = query_argus(argus_port, "/api/metrics?component=sigil-agora-post&name=agora_rate_limited_total")
            _, b_logs_buzz = query_argus(argus_port, "/api/logs?component=sigil-agora-post&limit=500")
            _, b_logs_all = query_argus(argus_port, "/api/logs?limit=500")
            _, b_waf_m = query_argus(argus_port, "/api/metrics?component=sigil-aegis-waf&name=waf_requests_total")
            _, b_dns_m = query_argus(argus_port, "/api/metrics?component=sigil-atlas-dns&name=atlas_dns_queries_total")

            # Strict PII leak check across Argus real data and ALL process logs
            all_observed = (
                b_comp + b_req + b_dur + b_err + b_rl + b_logs_buzz + b_logs_all + b_waf_m + b_dns_m
                + argus_log.read_bytes()
                + atlas_log.read_bytes()
                + b"".join(p.read_bytes() for p in logs.values() if p.exists())
            )
            forbidden_pii = [
                b"stage7-secret-post-body-alpha",
                b"stage7-secret-reply-beta",
                b"stage7_secret_handle_alice",
                b"stage7_secret_handle_bob",
                b"stage7_secret_handle_carol",
                b"stage7_secret_handle_op",
                b"SecretAliceDisplay",
                b"stage7-secret-email@example.invalid",
                b"stage7-secret-gps-artist",
                tokens["alice"].encode(),
                tokens["bob"].encode(),
                tokens["carol"].encode(),
            ]
            for secret in forbidden_pii:
                assert secret not in all_observed, f"PII/secret leaked in logs or Argus: {secret!r}"

            measurements["argus_observe"] = {
                "components": json.loads(b_comp),
                "agora_requests_total": json.loads(b_req),
                "agora_request_duration_seconds_count": json.loads(b_dur),
                "agora_errors_total": json.loads(b_err),
                "agora_rate_limited_total": json.loads(b_rl),
                "aegis_waf_requests_total": json.loads(b_waf_m),
                "atlas_dns_queries_total": json.loads(b_dns_m),
                "pii_leak_check_passed": True,
            }

            # 8. Fault & restart recovery verification across all dependent components
            recovery = {}

            # 8a. Argus stop -> Buzz unaffected -> Argus restart -> telemetry resumes
            argus.stop()
            st_no_argus, _, _ = full_req("GET", f"/api/posts/{post_id}")
            assert st_no_argus == 200, f"Buzz failed while Argus stopped: {st_no_argus}"
            t_argus_restart = time.monotonic()
            argus.start(timeout=90.0)
            argus_restart_s = round(time.monotonic() - t_argus_restart, 3)
            # Trigger a request and verify Argus records healthy heartbeat again
            assert full_req("GET", f"/api/posts/{post_id}")[0] == 200
            until(
                lambda: any(
                    c.get("component") == "sigil-agora-post" and c.get("status") == "healthy"
                    for c in json.loads(query_argus(argus_port, "/api/components")[1]).get("components", [])
                ),
                seconds=20.0,
                interval=0.25,
            )
            recovery["argus_stop_restart"] = {
                "during_outage_get_status": st_no_argus,
                "restart_wal_replay_s": argus_restart_s,
                "recovered_healthy": True,
            }

            # 8b. image_sanitizer stop -> upload 503, text read 200 -> restart -> upload 201
            procs["sanitizer"].stop()
            st_san_down, _, _ = full_req("POST", "/api/attachments", token=tokens["alice"], body=png_fixture(False), content_type="image/png")
            st_text_ok, _, _ = full_req("GET", f"/api/posts/{post_id}")
            assert st_san_down == 503 and st_text_ok == 200, (st_san_down, st_text_ok)
            procs["sanitizer"].start()
            st_san_up, _, _ = full_req("POST", "/api/attachments", token=tokens["alice"], body=png_fixture(False), content_type="image/png")
            assert st_san_up == 201, st_san_up
            recovery["sanitizer_stop_restart"] = {"upload_down": st_san_down, "read_down": st_text_ok, "upload_recovered": st_san_up}

            # 8c. agora-server stop -> API 502, static attachment 404 (fail-closed) -> restart -> persisted state & attachment 200
            procs["agora"].stop()
            st_api_down, _, _ = full_req("GET", f"/api/posts/{post_id}")
            st_att_down, h_att_down, _ = full_req("GET", f"/attachments/{att_id}")
            assert st_api_down == 502, st_api_down
            assert st_att_down == 404 and h_att_down.get("cache-control") == "no-store", (st_att_down, h_att_down)
            procs["agora"].start()
            st_api_up, _, b_up = full_req("GET", f"/api/posts/{post_id}")
            st_att_up, _, _ = full_req("GET", f"/attachments/{att_id}")
            st_tl_up, _, _ = full_req("GET", "/api/timeline/home?limit=20", token=tokens["bob"])
            assert st_api_up == 200 and json.loads(b_up)["like_count"] == 1
            assert st_att_up == 200 and st_tl_up == 200
            recovery["agora_stop_restart"] = {
                "api_down": st_api_down,
                "attachment_down_fail_closed": st_att_down,
                "api_recovered": st_api_up,
                "attachment_recovered": st_att_up,
            }

            # 8d. sigix stop -> 502 from aegis-waf -> restart -> 200
            procs["sigix"].stop()
            st_sigix_down, _, _ = full_req("GET", f"/api/posts/{post_id}")
            assert st_sigix_down == 502, st_sigix_down
            procs["sigix"].start()
            st_sigix_up, _, _ = full_req("GET", f"/api/posts/{post_id}")
            assert st_sigix_up == 200, st_sigix_up
            recovery["sigix_stop_restart"] = {"down": st_sigix_down, "recovered": st_sigix_up}

            # 8e. aegis-waf stop -> fixed 502 Bad Gateway from shield-tls -> restart -> 200
            procs["aegis"].stop()
            st_aegis_down, _, b_aegis_down = full_req("GET", f"/api/posts/{post_id}")
            assert st_aegis_down == 502 and b"502 Bad Gateway" in b_aegis_down, (st_aegis_down, b_aegis_down[:120])
            procs["aegis"].start()
            st_aegis_up, _, _ = full_req("GET", f"/api/posts/{post_id}")
            assert st_aegis_up == 200, st_aegis_up
            recovery["aegis_stop_restart"] = {"down": st_aegis_down, "recovered": st_aegis_up}

            measurements["fault_recovery"] = recovery

            # 9. Timeline response-time benchmark (2,000 follows, 2,000 in-window, 2,000 out-of-window)
            measurements["timeline_benchmark"] = run_benchmark(
                deps_dir, app_bin, seed_bin, cert_path, key_path, argus_port
            )

        finally:
            if atlas_proc is not None:
                atlas_proc.stop()
            for name in ("shield", "aegis", "sigix", "agora", "sanitizer"):
                procs[name].stop()
            argus.stop()

    print("STAGE7_MEASUREMENTS_JSON=" + json.dumps(measurements, ensure_ascii=False))
    print("stage7 ok: atlas-dns -> shield-tls -> aegis-waf -> sigix -> sigil-agora-post + argus-observe")


if __name__ == "__main__":
    run(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4])

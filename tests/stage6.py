"""Run the attachment contract through the pinned sigix HTTP routes."""

import contextlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
import zlib

from PIL import Image

LIMIT = 1_048_576
ROOT = Path(__file__).resolve().parents[1]
FORMATS = {"JPEG": "jpeg", "PNG": "png", "WEBP": "webp"}


def fixture(fmt, metadata=True):
    image = Image.new("RGB", (16, 16), (41, 102, 203))
    exif = Image.Exif()
    exif[315] = "stage6-private-artist"
    exif[34853] = {1: "N", 2: (35, 41, 0), 3: "E", 4: (139, 41, 0)}
    out = io.BytesIO()
    image.save(out, format=fmt, **({"exif": exif} if metadata else {}))
    return out.getvalue()


def pad_png(data, size):
    # The ancillary text is valid PNG data and must disappear upon re-encoding.
    text = b"Comment\0" + b"x" * (size - len(data) - 20)
    chunk = b"tEXt" + text
    return data[:-12] + struct.pack(">I", len(text)) + chunk + struct.pack(">I", zlib.crc32(chunk)) + data[-12:]


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextlib.contextmanager
def running(command, port, folder, env, log):
    with log.open("ab") as output:
        with subprocess.Popen(command, cwd=folder, env=env, stdout=output, stderr=output) as process:
            try:
                deadline = time.monotonic() + 120
                while True:
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                            break
                    except OSError:
                        if process.poll() is not None or time.monotonic() >= deadline:
                            raise AssertionError(f"server failed to start: {log.read_text()}")
                        time.sleep(0.05)
                yield
            finally:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def request(port, path, method="GET", data=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=75)
    try:
        try:
            connection.request(method, path, data, headers=headers or {})
        except BrokenPipeError:
            # The ingress can reject an oversized Content-Length before reading the body.
            pass
        response = connection.getresponse()
        return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
    finally:
        connection.close()


def expect(result, status):
    actual, headers, body = result
    assert actual == status, (status, actual, headers, body[:160])
    return headers, body


def run(mode, sigil, source, sigix, compiled):
    def app(entry):
        if mode == "native":
            return [str(compiled / entry)]
        return [sigil, "run", "--root", str(source), str(source / "tests/stage6.sigil"), entry]

    with tempfile.TemporaryDirectory(prefix="agora-stage6-") as temp:
        folder = Path(temp)
        images = folder / "images"
        images.mkdir()
        (folder / "clean.png").write_bytes(fixture("PNG", False))
        env = os.environ.copy()
        for name in ("SIGIX_LISTEN", "SIGIX_ROOT", "SIGIX_CONFIG", "SIGIX_MAX_RESPONSE_BODY"):
            env.pop(name, None)
        sanitizer_port, app_port, sigix_port = (free_port() for _ in range(3))
        assert len({sanitizer_port, app_port, sigix_port}) == 3
        env.update(AGORA_TEST_PORT=str(app_port), AGORA_SANITIZER_PORT=str(sanitizer_port))
        prepared = subprocess.run(app("prepare"), cwd=folder, env=env, check=True,
                                  timeout=240, capture_output=True)
        assert prepared.stdout == b"0\n", (prepared.stdout, prepared.stderr)

        expired = (folder / "expired").read_text()
        assert (images / expired).is_file()
        orphan = images / ("a" * 32 + ".png")
        orphan.write_bytes(fixture("PNG", False))
        config = folder / "sigix.json"
        config.write_text(json.dumps({
            "listen": f"127.0.0.1:{sigix_port}",
            "connect_timeout_ms": 1000,
            "read_timeout_ms": 30000,
            "routes": [
                {"prefix": "/attachments/", "type": "static", "root": str(images),
                 "static_auth": f"127.0.0.1:{app_port}"},
                {"prefix": "/api/", "type": "proxy", "backends": [f"127.0.0.1:{app_port}"]},
            ],
        }))
        edge = [str(compiled / "sigix")] if mode == "native" else [
            sigil, "run", "--root", str(sigix), str(sigix / "main.sigil"), "main",
        ]
        edge.append(f"[--config={config}]")
        owner_token = (folder / "owner").read_text()
        other_token = (folder / "other").read_text()

        def upload(data, media, token=owner_token):
            return request(sigix_port, "/api/attachments", "POST", data,
                           {"Authorization": f"Bearer {token}", "Content-Type": media})

        def publish(op, attachments, token=owner_token, body=""):
            data = json.dumps({"operation_id": op, "body": body, "attachments": attachments}).encode()
            return request(sigix_port, "/api/posts", "POST", data,
                           {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})

        def static(name, method="GET", headers=None):
            return request(sigix_port, f"/attachments/{name}", method, headers=headers)

        def denied(name):
            for method in ("GET", "HEAD"):
                headers, _ = expect(static(name, method), 404)
                assert headers["cache-control"] == "no-store"
                assert "etag" not in headers and "last-modified" not in headers

        def register(data, media, extension):
            _, identifier = expect(upload(data, media), 201)
            name = identifier.decode("ascii")
            assert re.fullmatch(r"[0-9a-f]{32}\." + extension, name)
            assert (images / name).is_file()
            denied(name)
            expect(request(sigix_port, f"/images/{name}"), 404)
            return name

        app_log = folder / "app.log"
        edge_log = folder / "sigix.log"
        sanitizer_log = folder / "sanitizer.log"
        with running([sys.executable, str(ROOT / "image_sanitizer.py"), str(sanitizer_port)],
                     sanitizer_port, folder, env, sanitizer_log), \
             running(edge, sigix_port, folder, env, edge_log):
            with running(app("main"), app_port, folder, env, app_log):
                assert not orphan.exists() and not (images / expired).exists()
                denied(expired)
                expect(request(sigix_port, "/static-auth", "POST", b"/attachments/unknown"), 404)
                expect(upload(fixture("PNG"), "image/png", "x" * 64), 401)
                expect(upload(fixture("PNG"), "image/jpeg"), 400)
                expect(upload(fixture("JPEG")[:250] + b"\xff\xd9", "image/jpeg"), 400)
                expect(upload(fixture("PNG")[:-20], "image/png"), 400)
                expect(upload(b"RIFF\0\0\0\0WEBP", "image/webp"), 400)
                expect(upload(b"\0\0\0\x18ftypmp42" + b"\0" * 16, "image/png"), 400)
                expect(upload(b"video", "video/mp4"), 415)
                expect(upload(pad_png(fixture("PNG", False), LIMIT + 1), "image/png"), 413)
                assert not list(images.iterdir())
                expect(publish("empty", []), 400)

                names = {}
                for fmt, ext in FORMATS.items():
                    raw = fixture(fmt)
                    with Image.open(io.BytesIO(raw)) as original:
                        assert original.getexif().get_ifd(34853)
                    name = register(raw, f"image/{ext}", "jpg" if fmt == "JPEG" else ext)
                    names[name] = fmt
                exact = pad_png(fixture("PNG", False), LIMIT)
                assert len(exact) == LIMIT
                names[register(exact, "image/png", "png")] = "PNG"
                ids = list(names)
                expect(publish("too-many", ids + ids[:1]), 400)
                expect(publish("duplicate", ids[:1] * 2), 400)
                expect(publish("foreign", ids[:1], other_token), 403)
                for name in ids:
                    denied(name)
                _, post = expect(publish("with-four", ids), 201)
                assert expect(publish("with-four", ids), 201)[1] == post
                post_path = f"/api/posts/{post.decode()}"
                _, entry = expect(request(sigix_port, post_path), 200)
                assert json.loads(entry) == {"id": int(post), "body": "",
                                             "is_tombstone": False, "attachments": ids}
                expect(publish("with-four", list(reversed(ids))), 409)
                expect(publish("used", ids[:1]), 403)

                for name, fmt in names.items():
                    headers, data = expect(static(name), 200)
                    assert headers["cache-control"] == "no-store"
                    assert headers["content-type"] == f"image/{FORMATS[fmt]}"
                    with Image.open(io.BytesIO(data)) as clean:
                        clean.load()
                        assert clean.format == fmt
                        assert not clean.getexif()
                        assert not {"exif", "xmp", "icc_profile", "Comment"}.intersection(clean.info)
                    expect(static(name, "HEAD"), 200)
                    headers304, _ = expect(static(name, headers={"If-None-Match": headers["etag"]}), 304)
                    assert headers304["cache-control"] == "no-store"

                auth_header = {"Authorization": f"Bearer {owner_token}"}
                expect(request(sigix_port, post_path, "DELETE", headers=auth_header), 204)
                _, tombstone = expect(request(sigix_port, post_path), 200)
                assert json.loads(tombstone) == {"id": int(post), "body": "",
                                                 "is_tombstone": True, "attachments": []}
                for name in ids:
                    denied(name)
                    assert not (images / name).exists()
                assert expect(publish("with-four", ids), 201)[1] == post

                force_name = register(fixture("PNG"), "image/png", "png")
                _, force_id = expect(publish("force", [force_name], body="stage6-private-body"), 201)
                expect(static(force_name), 200)

            # A stopped authorization service fails closed, even when the image is still present.
            denied(force_name)
            assert (images / force_name).is_file()
            env["AGORA_TEST_POST"] = force_id.decode()
            forced = subprocess.run(app("force_remove"), cwd=folder, env=env, check=True,
                                    timeout=120, capture_output=True)
            assert forced.stdout == b"0\n", (forced.stdout, forced.stderr)
            assert not (images / force_name).exists()
            with running(app("main"), app_port, folder, env, app_log):
                denied(force_name)

        combined = app_log.read_bytes() + edge_log.read_bytes() + sanitizer_log.read_bytes()
        for private in (owner_token.encode(), other_token.encode(), b"stage6-private-body", b"stage6-private-artist"):
            assert private not in combined
        print(f"stage6 {mode} ok: sigix ingress {LIMIT} bytes → 201, {LIMIT + 1} bytes → 413")


if __name__ == "__main__":
    mode_arg, sigil_arg, source_arg, sigix_arg, compiled_arg = sys.argv[1:]
    run(mode_arg, sigil_arg, Path(source_arg), Path(sigix_arg), Path(compiled_arg))

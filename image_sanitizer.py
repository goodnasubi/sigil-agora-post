"""Loopback-only image decoder used by the attachment registration endpoint."""

import argparse
import io
import warnings
from http.server import BaseHTTPRequestHandler, HTTPServer

from PIL import Image, ImageOps

LIMIT = 1_048_576
Image.MAX_IMAGE_PIXELS = 12_000_000
FORMATS = {"JPEG": ("image/jpeg", b"J"), "PNG": ("image/png", b"P"),
           "WEBP": ("image/webp", b"W")}


def sanitize(data, media_type):
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data), formats=list(FORMATS)) as source:
            fmt = source.format
            expected, marker = FORMATS[fmt]
            if media_type != expected or getattr(source, "is_animated", False):
                raise ValueError("unsupported image")
            if fmt == "JPEG" and not data.endswith(b"\xff\xd9"):
                raise ValueError("incomplete JPEG")
            if fmt == "PNG" and not data.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82"):
                raise ValueError("incomplete PNG")
            if fmt == "WEBP" and int.from_bytes(data[4:8], "little") + 8 != len(data):
                raise ValueError("invalid WebP length")
            source.verify()
        with Image.open(io.BytesIO(data), formats=[fmt]) as source:
            source.load()
            oriented = ImageOps.exif_transpose(source)
            pixels = oriented.convert("RGB" if fmt == "JPEG" else "RGBA")
            # Fresh pixels carry no EXIF, XMP, text chunks, ICC profile or other source metadata.
            clean = Image.frombytes(pixels.mode, pixels.size, pixels.tobytes())
            result = io.BytesIO()
            clean.save(result, format=fmt)
            encoded = result.getvalue()
            if len(encoded) > LIMIT:
                raise ValueError("encoded image exceeds limit")
            return marker + encoded


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.close_connection = True
        status = 400
        encoded = b""
        if self.path == "/sanitize" and len(self.headers.get_all("Content-Length", [])) == 1:
            try:
                length = int(self.headers["Content-Length"])
                if length > LIMIT:
                    status = 413
                elif length > 0:
                    data = self.rfile.read(length)
                    if len(data) == length:
                        encoded = sanitize(data, self.headers.get("Content-Type"))
                        status = 200
            except (ValueError, OSError, SyntaxError,
                    Image.DecompressionBombError, Image.DecompressionBombWarning):
                pass
        self.send_response(status)
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


class SanitizerServer(HTTPServer):
    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(5)
        return connection, address

    def handle_error(self, request, client_address):
        # Decoder errors and disconnects must not record request contents or headers.
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("port", type=int)
    with SanitizerServer(("127.0.0.1", parser.parse_args().port), Handler) as server:
        server.serve_forever()

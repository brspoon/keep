"""Verify the reviewed CPython cookiejar backport in the built image."""
from email.message import Message
import hashlib
import http.cookiejar
import json
from pathlib import Path
import sysconfig
from urllib.request import Request


EXPECTED_SHA256 = "7c1c4579f3479674a2617495f8a2cbaf251827e5d71b05752641a7152c5435ce"
UPSTREAM_COMMIT = "5df0979d383175a3fdf0d17167e87937a6d29f70"


def check_expiry():
    """A server can clear its own host cookie with a matching domain."""
    class Response:
        def __init__(self, header):
            self.headers = Message()
            self.headers["Set-Cookie"] = header

        def info(self):
            return self.headers

    for prefix in ("", "."):
        jar = http.cookiejar.CookieJar()
        origin = Request("https://media.example.test/")
        jar.extract_cookies(Response("item=one; Path=/"), origin)
        if len(jar) != 1:
            raise ValueError("Cookie control was not stored")
        expired = Response(f"item=; Domain={prefix}media.example.test; Path=/; Max-Age=0")
        jar.extract_cookies(expired, Request("https://other.example.test/"))
        if len(jar) != 1:
            raise ValueError("An unrelated host cleared a cookie")
        jar.extract_cookies(expired, origin)
        if len(jar):
            raise ValueError("Matching expired cookie was retained")


def main():
    expected_path = Path(sysconfig.get_path("stdlib")) / "http/cookiejar.py"
    origin = Path(http.cookiejar.__spec__.origin)
    if origin != expected_path or origin.is_symlink():
        raise ValueError("Python imported cookiejar from an unexpected path")
    digest = hashlib.sha256(origin.read_bytes()).hexdigest()
    if digest != EXPECTED_SHA256:
        raise ValueError("Imported cookiejar does not match the reviewed backport")
    check_expiry()
    print(json.dumps({"path": str(origin), "sha256": digest, "commit": UPSTREAM_COMMIT}))


if __name__ == "__main__":
    main()

"""Verify the public QA routes for Django admin and Mailpit."""
import argparse
from base64 import b64encode
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


CHECKS = (
    ("/admin/login/", {"text/html"}),
    ("/static/admin/css/base.css", {"text/css"}),
    ("/static/admin/js/core.js", {"text/javascript", "application/javascript"}),
)


def check(base_url):
    for path, expected_types in CHECKS:
        with urlopen(base_url.rstrip("/") + path, timeout=10) as response:
            content_type = response.headers.get_content_type()
            if response.status != 200 or content_type not in expected_types:
                raise ValueError(f"{path}: HTTP {response.status}, Content-Type {content_type}")
            if not response.read(1):
                raise ValueError(f"{path}: empty response")
        print(f"OK {path} ({content_type})", flush=True)


def check_mailpit(base_url, credentials):
    url = base_url.rstrip("/") + "/mailpit/"
    try:
        with urlopen(url, timeout=10):
            raise ValueError("Mailpit accepted an unauthenticated request")
    except HTTPError as exc:
        if exc.code != 401:
            raise

    token = b64encode(credentials.split()[0].encode()).decode("ascii")
    request = Request(url, headers={"Authorization": f"Basic {token}"})
    with urlopen(request, timeout=10) as response:
        if response.status != 200 or b"Mailpit" not in response.read(4096):
            raise ValueError("Mailpit did not return its inbox")
    print("OK /mailpit/ (requires authentication)", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url")
    parser.add_argument("--attempts", type=int, default=60)
    args = parser.parse_args()
    parts = urlsplit(args.base_url)
    if parts.scheme not in {"http", "https"} or not parts.netloc or parts.username or parts.password or parts.path not in {"", "/"} or parts.query or parts.fragment:
        parser.error("base_url must be an HTTP(S) origin without credentials or path")
    if args.attempts < 1:
        parser.error("attempts must be positive")
    credentials = os.getenv("MAILPIT_AUTH")
    for attempt in range(1, args.attempts + 1):
        try:
            check(args.base_url)
            if credentials:
                check_mailpit(args.base_url, credentials)
            return
        except (URLError, ValueError, TimeoutError, OSError) as exc:
            print(f"Attempt {attempt}/{args.attempts}: {exc}", flush=True)
            if attempt == args.attempts:
                raise SystemExit("QA HTTP check failed") from exc
            time.sleep(2)


if __name__ == "__main__":
    main()

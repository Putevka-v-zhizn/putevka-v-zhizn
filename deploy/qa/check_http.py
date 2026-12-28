"""Verify the public QA routes for Django admin and Mailpit."""
import argparse
import time
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen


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


def check_mailpit(base_url, admin_url):
    admin_host = urlsplit(admin_url).netloc
    for origin, path in (
        (base_url, "/mailpit/"),
        (admin_url, "/mailpit/"),
        (admin_url, "/mailpit/api/v1/messages"),
    ):
        with urlopen(origin.rstrip("/") + path, timeout=10) as response:
            target = urlsplit(response.geturl())
            if (
                target.scheme != "https"
                or target.netloc != admin_host
                or target.path != "/admin/login/"
                or parse_qs(target.query).get("next") != ["/mailpit/"]
            ):
                raise ValueError(f"{path}: Mailpit did not redirect to the QA admin login")
        print(f"OK {path} (QA admin login required)", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url")
    parser.add_argument("--admin-url")
    parser.add_argument("--attempts", type=int, default=60)
    args = parser.parse_args()
    parts = urlsplit(args.base_url)
    if parts.scheme not in {"http", "https"} or not parts.netloc or parts.username or parts.password or parts.path not in {"", "/"} or parts.query or parts.fragment:
        parser.error("base_url must be an HTTP(S) origin without credentials or path")
    if args.attempts < 1:
        parser.error("attempts must be positive")
    for attempt in range(1, args.attempts + 1):
        try:
            check(args.base_url)
            if args.admin_url:
                check(args.admin_url)
                check_mailpit(args.base_url, args.admin_url)
            return
        except (URLError, ValueError, TimeoutError, OSError) as exc:
            print(f"Attempt {attempt}/{args.attempts}: {exc}", flush=True)
            if attempt == args.attempts:
                raise SystemExit("QA HTTP check failed") from exc
            time.sleep(2)


if __name__ == "__main__":
    main()

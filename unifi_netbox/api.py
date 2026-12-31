"""HTTPS transport and local credentials."""

import http.client
import json
import os
import ssl
import stat
from pathlib import Path
from urllib.parse import urlencode, urlsplit


class SyncError(RuntimeError):
    """An actionable message without credentials or raw response bodies."""


class APIError(SyncError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def secret(path):
    path = Path(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            meta = os.fstat(fd)
            if (
                not stat.S_ISREG(meta.st_mode)
                or meta.st_uid != os.geteuid()
                or stat.S_IMODE(meta.st_mode) not in (0o400, 0o600)
                or meta.st_size > 8192
            ):
                raise SyncError(
                    f"{path}: use a regular file owned by the current user with mode 600 or 400."
                )
            value = stream.read(8193).decode().removesuffix("\n").removesuffix("\r")
    except (OSError, UnicodeError):
        raise SyncError(
            f"{path}: cannot read credential. Check the file, permissions and UTF-8 encoding."
        ) from None
    if not value.strip() or any(c in value for c in "\x00\r\n"):
        raise SyncError(f"{path}: provide one non-empty line.")
    return value


def endpoint(label, url):
    try:
        target = urlsplit(url)
        if (
            target.scheme != "https"
            or not target.hostname
            or target.port == 0
            or target.username is not None
            or target.query
            or target.fragment
            or not url.isprintable()
            or any(c.isspace() for c in url)
        ):
            raise ValueError
    except ValueError:
        raise SyncError(
            f"{label}: use an HTTPS base URL without credentials or query parameters."
        ) from None
    if target.path.rstrip("/").endswith("/api"):
        raise SyncError(f"{label}: remove /api from the base URL.")
    return target


class API:
    def __init__(self, label, url, ca_file=None):
        self.label = label
        target = endpoint(label, url)
        self.port = target.port
        self.host = target.hostname
        self.prefix = target.path.rstrip("/")
        # Verify both chain and hostname without reading TLS key logging settings.
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        if ca_file:
            try:
                self.context.load_verify_locations(cafile=str(ca_file))
            except OSError:
                raise SyncError(
                    f"{label}: missing or invalid CA file. Provide a trusted PEM certificate."
                ) from None
        else:
            self.context.load_default_certs()
        self.headers = {"Accept": "application/json", "Content-Type": "application/json"}

    def request(self, method, path, body=None, params=None):
        # http.client never resends credentials to a redirect target.
        endpoint = self.prefix + path
        if params:
            endpoint += "?" + urlencode({k: v for k, v in params.items() if v is not None})
        data = json.dumps(body).encode() if body is not None else None
        conn = http.client.HTTPSConnection(self.host, self.port, context=self.context, timeout=30)
        try:
            conn.request(method, endpoint, data, self.headers)
            with conn.getresponse() as response:
                if not 200 <= response.status < 300:
                    hint = {
                        400: "Check field values and required fields.",
                        401: "Check the local account or API token.",
                        403: "Check account permissions.",
                        404: "Check the base URL, API version and site.",
                        409: "Check for a conflicting object on the target.",
                        429: "Rate limit reached. Wait before retrying.",
                    }.get(response.status, "Check the base URL and server logs.")
                    raise APIError(
                        response.status, f"{self.label} {method} {path}: HTTP {response.status}. {hint}"
                    )
                version = response.headers.get("API-Version")
                if self.label == "NetBox" and version:
                    parts = version.split(".")
                    if len(parts) < 2 or parts[0] != "4" or int(parts[1]) < 7:
                        raise SyncError("Unsupported NetBox API. Use NetBox 4.7 or a newer 4.x release.")
                if self.label == "UniFi" and path in ("/api/auth/login", "/api/login"):
                    cookies = response.headers.get_all("Set-Cookie", [])
                    if not cookies:
                        raise SyncError(
                            "UniFi: no session cookie. Check the local Network account and controller type."
                        )
                    self.headers["Cookie"] = "; ".join(c.split(";", 1)[0] for c in cookies)
                raw = response.read()
                return json.loads(raw) if raw else None
        except ssl.SSLCertVerificationError:
            raise SyncError(
                f"{self.label}: TLS verification failed. Check hostname, CA file and certificate expiry."
            ) from None
        except (OSError, http.client.HTTPException):
            raise SyncError(
                f"{self.label}: HTTPS connection failed. Check the address and connectivity."
            ) from None
        except (ValueError, UnicodeError):
            raise SyncError(
                f"{self.label}: invalid request or response. Check the API URL and credentials."
            ) from None
        finally:
            conn.close()


class NetBox(API):
    def __init__(self, url, token, ca_file=None, *, write=False):
        super().__init__("NetBox", url, ca_file)
        self.prefix += "/api"
        if any(c.isspace() for c in token) or not token.isascii():
            raise SyncError("NetBox: use the API token alone, without 'Bearer' or spaces.")
        self.headers["Authorization"] = f"Bearer {token}"
        self.write = write

    def request(self, method, path, body=None, params=None):
        if not self.write and method != "GET":
            raise SyncError("Dry run blocks NetBox writes.")
        return super().request(method, path, body, params)

    def rows(self, path, **params):
        rows = []
        seen = set()
        while True:
            # Keep pagination on the configured host, even with a server-side page limit.
            page = self.request("GET", path, params={**params, "limit": 200, "offset": len(rows)})
            if not isinstance(page, dict) or not isinstance(page.get("results"), list):
                raise SyncError(f"NetBox {path}: invalid list. Check the API URL.")
            batch = page["results"]
            if any(
                not isinstance(obj, dict) or type(obj.get("id")) is not int or obj["id"] <= 0
                for obj in batch
            ):
                raise SyncError(f"NetBox {path}: missing object ID.")
            for obj in batch:
                if obj["id"] in seen:
                    raise SyncError(f"NetBox {path}: repeated object ID. Check pagination and retry.")
                seen.add(obj["id"])
            rows.extend(batch)
            if not page.get("next"):
                if len(rows) != page.get("count", len(rows)):
                    raise SyncError(
                        f"NetBox {path}: inventory changed while reading. Run the preview again."
                    )
                return rows
            if not batch or len(rows) >= page.get("count", float("inf")):
                raise SyncError(f"NetBox {path}: invalid pagination.")

"""The only module that opens network connections: authenticated JSON POSTs to the relay's admin API at
MOTHER_RELAY_URL (https only; a redirect is refused, so a key never follows one). `/admin/body` and `/admin/ack`
(intake) use MOTHER_RELAY_INTAKE_KEY, the bot's key; everything else (publish, invites, revocation) uses
MOTHER_RELAY_ADMIN_KEY, which only a steward's terminal holds. `hlt` talks to the HLT server at HLT_URL with
HLT_STEWARD_TOKEN, the steward token its operator issues (a steward's bot only); `public` reads the open paper and
registry APIs with no key. No key is ever printed. Callers use `net.post`, `net.call`, `net.hlt` and `net.public` as
module attributes so tests can fake them."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit

from mother import __version__
from mother.errors import EnvironmentProblem, NetworkError

TIMEOUT_S = 60
DETAILS = ("candidates", "missing", "wrong", "rows", "compound", "ambiguous", "mismatch", "item_id", "edition")  # what an HLT refusal names to recover
PUBLIC_MAX = 20_000_000  # bytes of one public reply (a full-text XML)
PUBLIC_TRIES = 4  # a busy public API (429, 5xx) is asked again after 1, 2, then 4 s, or its Retry-After
BUSY = frozenset({429, 500, 502, 503, 504})
INTAKE_PATHS = frozenset({"/admin/body", "/admin/ack"})


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # the 3xx becomes an HTTPError
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _env(name: str, where: str = "set it in the Grok secret store") -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise EnvironmentProblem(f"{name} is not set: {where}", code="KEY_MISSING", hint=where)
    return value


def _key(path: str) -> str:
    if path in INTAKE_PATHS:
        return _env("MOTHER_RELAY_INTAKE_KEY")
    return _env("MOTHER_RELAY_ADMIN_KEY", "run this from a steward's terminal (the bot never holds the admin key)")


def relay() -> str:
    """The relay base the Mother reads, named in a message so a wrong one cannot hide; no key is ever shown."""
    return os.environ.get("MOTHER_RELAY_URL", "").strip().rstrip("/") or "the relay (MOTHER_RELAY_URL is not set)"


def post(path: str, body: dict[str, Any]) -> dict[str, Any]:
    """POST `body` to `<MOTHER_RELAY_URL><path>` with the path's key; the reply, a JSON object."""
    base = _env("MOTHER_RELAY_URL").rstrip("/")
    if not base.lower().startswith("https://"):
        raise EnvironmentProblem("MOTHER_RELAY_URL is not an https:// URL", code="RELAY_URL_NOT_HTTPS",
                                 hint="the relay's https:// address, in the Grok secret store")
    request = urllib.request.Request(base + path, data=json.dumps(body).encode("utf-8"), method="POST", headers={
        "authorization": f"Bearer {_key(path)}", "content-type": "application/json",
        "user-agent": f"plsi-mother/{__version__}"})
    return _open(request, "the relay", path)


def _open(request: urllib.request.Request, who: str, path: str, code: str | None = None) -> dict[str, Any]:
    """Send `request`; the reply, a JSON object. A refusal raises NetworkError with the status and the reply's `error`."""
    try:
        with _OPENER.open(request, timeout=TIMEOUT_S) as reply:
            doc = json.loads(reply.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            doc = json.loads(exc.read().decode("utf-8"))
        except ValueError:
            doc = None
        doc = doc if isinstance(doc, dict) else {}
        reason = str(doc.get("error") or "")
        details = {k: doc[k] for k in DETAILS if k in doc} or None
        raise NetworkError(f"{who} refused {path}: HTTP {exc.code} {reason}".rstrip(), status=exc.code, code=code,
                           details=details) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise NetworkError(f"{who} is unreachable for {path}: {type(exc).__name__}") from None
    except ValueError:  # not JSON, or not UTF-8
        raise NetworkError(f"{who}'s reply to {path} is not JSON") from None
    if not isinstance(doc, dict):
        raise NetworkError(f"{who}'s reply to {path} is not a JSON object")
    return doc


def public(url: str) -> bytes | None:
    """GET an open https API with no key: the reply body, or None when the record does not exist (404/410)."""
    if not url.startswith("https://"):
        raise NetworkError(f"not an https URL: {url}")
    host = url.split("/")[2]
    for attempt in range(PUBLIC_TRIES):
        request = urllib.request.Request(url, headers={"user-agent": f"plsi-mother/{__version__}"})
        try:
            with _OPENER.open(request, timeout=TIMEOUT_S) as reply:
                return reply.read(PUBLIC_MAX + 1)[:PUBLIC_MAX]
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                return None
            if exc.code not in BUSY or attempt == PUBLIC_TRIES - 1:
                raise NetworkError(f"{host} refused {url.split('?')[0]}: HTTP {exc.code}", status=exc.code) from None
            wait = exc.headers.get("retry-after") if exc.headers else None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt == PUBLIC_TRIES - 1:
                raise NetworkError(f"{host} is unreachable: {type(exc).__name__}") from None
            wait = None
        time.sleep(min(float(wait), 30.0) if wait and str(wait).isdigit() else 2 ** attempt)
    raise NetworkError(f"{host} is unreachable")


def _loopback(base: str) -> bool:
    try:
        parts = urlsplit(base)
    except ValueError:
        return False
    return parts.scheme.lower() == "http" and parts.hostname in ("localhost", "127.0.0.1") and not parts.username


def hlt(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """One call to the HLT server's steward API: GET, or POST `body`; the reply, a JSON object. A refusal raises
    NetworkError with the server's status and its `error` (HLT_REFUSED)."""
    base = _env("HLT_URL").rstrip("/")
    if not (base.lower().startswith("https://") or _loopback(base)):
        raise EnvironmentProblem("HLT_URL is not an https:// URL", code="HLT_URL_NOT_HTTPS",
                                 hint="the HLT server's https:// address, in the Grok secret store")
    token = _env("HLT_STEWARD_TOKEN", "the steward token the HLT operator issued, in the Grok secret store")
    data = None if method == "GET" else json.dumps(body or {}).encode("utf-8")
    request = urllib.request.Request(base + path, data=data, method=method, headers={
        "authorization": f"Bearer {token}", "content-type": "application/json", "user-agent": f"plsi-mother/{__version__}"})
    try:
        return _open(request, "the HLT server", path.split("?")[0], "HLT_REFUSED")
    except NetworkError as e:
        if e.status != 401:
            raise
        raise NetworkError(e.message, status=401, code="HLT_TOKEN_REFUSED", details=e.details,
                           hint="the steward token was revoked or mistyped: the HLT operator mints a new one") from None


def call(path: str, body: dict[str, Any], what: str, *required: str) -> dict[str, Any]:
    """`post`, refused (`RELAY_REFUSED`: the relay did not `what`) unless the reply is ok and holds `required`."""
    reply = post(path, body)
    if not reply.get("ok") or not all(reply.get(k) for k in required):
        raise NetworkError(f"the relay did not {what}", code="RELAY_REFUSED")
    return reply

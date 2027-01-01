"""Upstream-compatible HTTP REST client for Omnigent v0.24.0.

Uses Python's standard library only (no third-party runtime dependencies) and supports
an injectable request transport so automated tests exercise exact wire contracts
without touching a live Omnigent server.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import mimetypes
import os
from pathlib import Path
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request
import uuid

from .redaction import verify_private_regular_file

OMNIGENT_TOKEN_ENV = "OMNIGENT_REMOTE_AUTH_TOKEN"

# Exact Omnigent v0.24.0 server-enforced API and storage constraints.
MAX_SESSION_TITLE_CHARS = 200
MAX_LABEL_KEY_LEN = 128
MAX_LABEL_VALUE_LEN = 256
MAX_MEMORY_PAGE_SIZE = 100
MAX_MEMORY_PATH_LENGTH = 512
MAX_MEMORY_DESCRIPTION_LENGTH = 512
MAX_MEMORY_CONTENT_BYTES = 16_000


class OmnigentAPIError(RuntimeError):
    """Raised when an Omnigent HTTP API request fails."""

    def __init__(self, status_code: int, message: str, body: Any = None) -> None:
        super().__init__(f"Omnigent API HTTP {status_code}: {message}")
        self.status_code = status_code
        self.message = message
        self.body = body


@dataclass(frozen=True)
class HttpResponse:
    """Normalized HTTP response returned by the transport layer."""

    status_code: int
    body: bytes
    headers: dict[str, str]

    def json(self) -> Any:
        if not self.body:
            return None
        return json.loads(self.body.decode("utf-8"))


TransportFunc = Callable[[str, str, dict[str, str], bytes | None, float], HttpResponse]


def validate_server_url(server_url: str, *, allow_insecure_loopback: bool = True) -> str:
    """Validate and normalize an Omnigent server base URL."""
    parsed = urllib.parse.urlsplit(server_url.strip())
    if parsed.scheme not in ("https", "http"):
        raise ValueError(f"Omnigent server URL must use https:// (got {server_url!r})")
    if not parsed.hostname:
        raise ValueError(f"Omnigent server URL is missing a hostname: {server_url!r}")
    if parsed.username or parsed.password:
        raise ValueError("Omnigent server URL must not embed credentials")
    if parsed.scheme == "http":
        if not allow_insecure_loopback or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(
                f"Plaintext http:// is allowed only for loopback test servers (got {server_url!r})"
            )
    normalized = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
    return normalized


def resolve_bearer_token(
    server_url: str,
    *,
    token_file: Path | None = None,
    auth_tokens_path: Path | None = None,
) -> str | None:
    """Resolve an Omnigent bearer token safely without accepting CLI secret flags.

    Resolution order matches upstream `omnigent`:
      1. `OMNIGENT_REMOTE_AUTH_TOKEN` environment variable
      2. Explicit `--token-file` (regular file, non-symlink, mode 0600)
      3. Stored OIDC JWT in `~/.omnigent/auth_tokens.json` (written by `omnigent login`)
    """
    env_token = os.environ.get(OMNIGENT_TOKEN_ENV, "").strip()
    if env_token:
        return env_token

    if token_file is not None:
        verify_private_regular_file(token_file, require_mode_0600=True)
        token = token_file.read_text(encoding="utf-8").strip()
        if not token:
            raise ValueError(f"Token file is empty: {token_file}")
        return token

    if auth_tokens_path is None:
        data_dir = Path(os.environ.get("OMNIGENT_DATA_DIR") or (Path.home() / ".omnigent"))
        auth_tokens_path = data_dir / "auth_tokens.json"

    if not auth_tokens_path.exists():
        return None
    verify_private_regular_file(auth_tokens_path, require_mode_0600=False)
    try:
        store = json.loads(auth_tokens_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(store, dict):
        return None
    normalized = server_url.rstrip("/")
    record = store.get(normalized)
    if not isinstance(record, dict):
        return None
    token = record.get("token")
    if not isinstance(token, str) or not token.strip():
        return None
    expires_at = record.get("expires_at")
    if isinstance(expires_at, (int, float)) and expires_at <= time.time() + 30:
        return None
    return token.strip()


def _urllib_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
) -> HttpResponse:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return HttpResponse(status_code=resp.status, body=resp.read(), headers=resp_headers)
    except urllib.error.HTTPError as exc:
        err_body = exc.read()
        resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return HttpResponse(status_code=exc.code, body=err_body, headers=resp_headers)
    except urllib.error.URLError as exc:
        raise OmnigentAPIError(0, f"Connection error: {exc.reason}") from exc


def _encode_multipart_file(
    field_name: str,
    filename: str,
    content: bytes,
    content_type: str | None = None,
) -> tuple[bytes, str]:
    boundary = f"----RootedOpsOmnigentBoundary{uuid.uuid4().hex}"
    ctype = content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    safe_name = filename.replace('"', "_").replace("\r", "").replace("\n", "")
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_name}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    return head + content + tail, f"multipart/form-data; boundary={boundary}"


class OmnigentClient:
    """Minimal REST client targeting Omnigent v0.24.0 supported API routes."""

    def __init__(
        self,
        server_url: str,
        *,
        bearer_token: str | None = None,
        timeout: float = 30.0,
        transport: TransportFunc | None = None,
        allow_insecure_loopback: bool = True,
    ) -> None:
        self.base_url = validate_server_url(
            server_url, allow_insecure_loopback=allow_insecure_loopback
        )
        self._bearer_token = bearer_token.strip() if bearer_token else None
        self.timeout = timeout
        self._transport = transport or _urllib_transport

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": "rootedops-omnigent-migration/1",
        }
        if self._bearer_token:
            headers["Authorization"] = f"Bearer {self._bearer_token}"
        if extra:
            headers.update(extra)
        return headers

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
        expected_statuses: tuple[int, ...] = (200,),
    ) -> Any:
        url = f"{self.base_url}{path}"
        if query:
            clean_q = {k: v for k, v in query.items() if v is not None}
            if clean_q:
                url = f"{url}?{urllib.parse.urlencode(clean_q)}"
        body: bytes | None = None
        extra_headers: dict[str, str] = {}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            extra_headers["Content-Type"] = "application/json"
        resp = self._transport(method, url, self._headers(extra_headers), body, self.timeout)
        if resp.status_code not in expected_statuses:
            detail: Any = None
            msg = resp.body.decode("utf-8", errors="replace")[:400]
            try:
                detail = resp.json()
                if isinstance(detail, dict):
                    err = detail.get("error")
                    if isinstance(err, dict) and err.get("message"):
                        msg = str(err["message"])
                    elif detail.get("detail"):
                        msg = str(detail["detail"])
            except Exception:
                pass
            raise OmnigentAPIError(resp.status_code, msg, body=detail)
        return resp.json()

    # ── Health, agents, hosts ────────────────────────────────────────

    def health(self) -> dict[str, Any]:
        return self._request_json("GET", "/health")

    def list_agents(self, *, limit: int = 200) -> list[dict[str, Any]]:
        res = self._request_json("GET", "/v1/agents", query={"limit": limit})
        if isinstance(res, dict) and isinstance(res.get("data"), list):
            return res["data"]
        return []

    def list_hosts(self) -> list[dict[str, Any]]:
        res = self._request_json("GET", "/v1/hosts")
        if isinstance(res, dict) and isinstance(res.get("data"), list):
            return res["data"]
        if isinstance(res, dict) and isinstance(res.get("hosts"), list):
            return res["hosts"]
        return []

    # ── Projects (/v1/projects) ──────────────────────────────────────

    def list_projects(self) -> list[dict[str, Any]]:
        res = self._request_json("GET", "/v1/projects")
        if isinstance(res, dict) and isinstance(res.get("data"), list):
            return res["data"]
        return []

    def create_project(self, name: str, *, config: dict[str, Any] | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"name": name}
        if config:
            body["config"] = config
        return self._request_json(
            "POST", "/v1/projects", payload=body, expected_statuses=(200, 201)
        )

    def update_project(
        self,
        project_id: str,
        *,
        name: str | None = None,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if config is not None:
            body["config"] = config
        return self._request_json("PATCH", f"/v1/projects/{project_id}", payload=body)

    # ── Sessions (/v1/sessions) ──────────────────────────────────────

    def list_sessions(
        self,
        *,
        include_archived: bool = True,
        search_query: str | None = None,
        search_scope: str = "all",
        project: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Walk cursor-paginated `GET /v1/sessions` and return all matching sessions."""
        results: list[dict[str, Any]] = []
        after: str | None = None
        seen_cursors: set[str] = set()
        while True:
            query: dict[str, Any] = {
                "limit": limit,
                "include_archived": "true" if include_archived else "false",
            }
            if after:
                query["after"] = after
            if search_query:
                query["search_query"] = search_query
                query["search_scope"] = search_scope
            if project is not None:
                query["project"] = project
            page = self._request_json("GET", "/v1/sessions", query=query)
            if not isinstance(page, dict):
                break
            rows = page.get("data") or []
            if isinstance(rows, list):
                results.extend(rows)
            has_more = bool(page.get("has_more"))
            last_id = page.get("last_id")
            if not has_more or not isinstance(last_id, str) or last_id in seen_cursors:
                break
            seen_cursors.add(last_id)
            after = last_id
        return results

    def get_session(self, session_id: str) -> dict[str, Any]:
        return self._request_json("GET", f"/v1/sessions/{session_id}")

    def list_session_items(self, session_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
        res = self._request_json(
            "GET", f"/v1/sessions/{session_id}/items", query={"limit": limit}
        )
        if isinstance(res, dict) and isinstance(res.get("data"), list):
            return res["data"]
        return []

    def create_session(
        self,
        *,
        agent_id: str,
        title: str | None = None,
        project_id: str | None = None,
        labels: dict[str, str] | None = None,
        initial_items: list[dict[str, Any]] | None = None,
        host_type: str = "external",
        host_id: str | None = None,
        workspace: str | None = None,
    ) -> dict[str, Any]:
        """Create a session via `POST /v1/sessions`.

        When `host_type="external"` and `host_id=None`, Omnigent v0.24.0 persists
        `initial_items` as history-only without launching any runner or executing
        any turn.
        """
        body: dict[str, Any] = {
            "agent_id": agent_id,
            "host_type": host_type,
        }
        if title is not None:
            body["title"] = title
        if project_id is not None:
            body["project_id"] = project_id
        if labels:
            body["labels"] = labels
        if initial_items:
            body["initial_items"] = initial_items
        if host_id is not None:
            body["host_id"] = host_id
        if workspace is not None:
            body["workspace"] = workspace
        return self._request_json(
            "POST", "/v1/sessions", payload=body, expected_statuses=(200, 201)
        )

    def update_session(
        self,
        session_id: str,
        *,
        title: str | None = None,
        archived: bool | None = None,
        project_id: str | None = None,
        labels: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if title is not None:
            body["title"] = title
        if archived is not None:
            body["archived"] = archived
        if project_id is not None:
            body["project_id"] = project_id
        if labels is not None:
            body["labels"] = labels
        return self._request_json("PATCH", f"/v1/sessions/{session_id}", payload=body)

    def delete_session(self, session_id: str) -> None:
        """Delete a session, its sub-sessions and their files. Already gone counts as done."""
        try:
            self._request_json("DELETE", f"/v1/sessions/{urllib.parse.quote(session_id, safe='')}")
        except OmnigentAPIError as exc:
            if exc.status_code != 404:
                raise

    def upload_session_file(
        self,
        session_id: str,
        *,
        filename: str,
        content: bytes,
        content_type: str | None = None,
    ) -> dict[str, Any]:
        body, header_ctype = _encode_multipart_file("file", filename, content, content_type)
        url = f"{self.base_url}/v1/sessions/{session_id}/resources/files"
        resp = self._transport(
            "POST",
            url,
            self._headers({"Content-Type": header_ctype}),
            body,
            self.timeout,
        )
        if resp.status_code not in (200, 201):
            raise OmnigentAPIError(
                resp.status_code, resp.body.decode("utf-8", errors="replace")[:400]
            )
        return resp.json()

    # ── Long-term memory (/v1/memory, gated by Feature.MEMORY) ───────

    def memory_enabled(self) -> bool:
        """Probe whether `Feature.MEMORY` (`/v1/memory/entries`) is enabled on the server."""
        try:
            self._request_json("GET", "/v1/memory/entries", query={"page_size": 1})
            return True
        except OmnigentAPIError as exc:
            if exc.status_code == 404:
                return False
            raise

    def list_memory_entries(self, *, prefix: str | None = None) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            query: dict[str, Any] = {"page_size": MAX_MEMORY_PAGE_SIZE}
            if prefix:
                query["prefix"] = prefix
            if page_token:
                query["page_token"] = page_token
            page = self._request_json("GET", "/v1/memory/entries", query=query)
            if not isinstance(page, dict):
                break
            batch = page.get("entries") or []
            if isinstance(batch, list):
                entries.extend(batch)
            nxt = page.get("next_page_token")
            if not isinstance(nxt, str) or not nxt:
                break
            page_token = nxt
        return entries

    def get_memory_entry(self, path: str) -> dict[str, Any] | None:
        try:
            return self._request_json("GET", "/v1/memory/entry", query={"path": path})
        except OmnigentAPIError as exc:
            if exc.status_code == 404:
                return None
            raise

    def write_memory_entry(
        self,
        *,
        path: str,
        content: str,
        description: str,
    ) -> dict[str, Any]:
        return self._request_json(
            "PUT",
            "/v1/memory/entry",
            payload={"path": path, "content": content, "description": description},
            expected_statuses=(200, 201),
        )

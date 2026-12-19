"""OAuth2 Client Credentials 토큰 관리.

토스증권 규칙:
- client 당 유효한 access token 은 1개. 재발급하면 이전 토큰은 즉시 무효화된다.
- refresh token 없음. 만료되면 /oauth2/token 으로 다시 발급한다.

그래서 프로세스마다 토큰을 따로 받으면 서로를 끊어버린다. 이 모듈은 토큰을 파일에
캐시해 같은 PC의 여러 프로세스(국내/해외 봇 등)가 같은 토큰을 공유하게 한다.
캐시 파일은 기본적으로 secrets/ 아래에 두며 .gitignore 로 커밋에서 제외된다.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable, Optional, Union

import requests

from .errors import TossAuthError

logger = logging.getLogger(__name__)

TOKEN_PATH = "/oauth2/token"
# 만료 직전 토큰으로 요청이 실패하지 않도록 여유를 두고 갱신한다.
EXPIRY_MARGIN_SECONDS = 300


class TokenManager:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        base_url: str,
        session: requests.Session,
        cache_path: Optional[Union[str, Path]] = None,
        timeout: float = 10.0,
        clock: Callable[[], float] = time.time,
    ):
        if not client_id or not client_secret:
            raise ValueError("client_id / client_secret 이 비어 있습니다 (.env 의 TOSS_CLIENT_ID / TOSS_CLIENT_SECRET 확인).")
        self._client_id = client_id
        self._client_secret = client_secret
        self._base_url = base_url.rstrip("/")
        self._session = session
        self._cache_path = Path(cache_path) if cache_path else None
        self._timeout = timeout
        self._clock = clock
        self._lock = threading.Lock()
        self._token: Optional[str] = None
        self._expires_at: float = 0.0

    # ------------------------------------------------------------------ public
    def get_token(self) -> str:
        """유효한 토큰을 돌려준다. 메모리 → 캐시 파일 → 신규 발급 순으로 찾는다."""
        with self._lock:
            if self._is_valid(self._token, self._expires_at):
                return self._token  # type: ignore[return-value]
            cached = self._read_cache()
            if cached is not None:
                self._token, self._expires_at = cached
                return self._token
            return self._issue()

    def handle_unauthorized(self, rejected_token: str) -> str:
        """401 을 받은 뒤 호출한다.

        다른 프로세스가 이미 새 토큰을 받아 캐시에 써 두었다면 그것을 쓰고,
        아니면 새로 발급한다. (무조건 재발급하면 다른 프로세스의 토큰을 끊는다.)
        """
        with self._lock:
            if self._token and self._token != rejected_token and self._is_valid(self._token, self._expires_at):
                return self._token
            cached = self._read_cache()
            if cached is not None and cached[0] != rejected_token:
                self._token, self._expires_at = cached
                return self._token
            return self._issue()

    def invalidate(self) -> None:
        with self._lock:
            self._token = None
            self._expires_at = 0.0

    # ----------------------------------------------------------------- private
    def _is_valid(self, token: Optional[str], expires_at: float) -> bool:
        return bool(token) and self._clock() < expires_at - EXPIRY_MARGIN_SECONDS

    def _issue(self) -> str:
        logger.info("토스증권 access token 발급 요청")
        resp = self._session.post(
            self._base_url + TOKEN_PATH,
            data={
                "grant_type": "client_credentials",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            },
            headers={"Accept": "application/json"},
            timeout=self._timeout,
        )
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code != 200 or "access_token" not in body:
            raise TossAuthError(
                resp.status_code,
                body.get("error", "unknown_error"),
                body.get("error_description") or (resp.text[:200] if not body else None),
            )
        self._token = body["access_token"]
        self._expires_at = self._clock() + int(body.get("expires_in", 0))
        self._write_cache()
        return self._token

    def _read_cache(self):
        if not self._cache_path or not self._cache_path.is_file():
            return None
        try:
            data = json.loads(self._cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if data.get("client_id") != self._client_id:
            return None
        token, expires_at = data.get("access_token"), float(data.get("expires_at", 0))
        if not self._is_valid(token, expires_at):
            return None
        return token, expires_at

    def _write_cache(self) -> None:
        if not self._cache_path:
            return
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "client_id": self._client_id,
            "access_token": self._token,
            "expires_at": self._expires_at,
        }
        tmp = self._cache_path.with_suffix(self._cache_path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, self._cache_path)

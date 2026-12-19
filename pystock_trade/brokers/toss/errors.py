"""토스증권 Open API 예외."""
from __future__ import annotations

from typing import Any, Optional


class TossError(Exception):
    """토스증권 클라이언트 예외의 기본 클래스."""


class TossAuthError(TossError):
    """토큰 발급 실패 (OAuth2 표준 에러: invalid_client, access_denied 등)."""

    def __init__(self, status: int, error: str, description: Optional[str] = None):
        self.status = status
        self.error = error
        self.description = description
        msg = f"[{status}] {error}"
        if description:
            msg += f": {description}"
        super().__init__(msg)


class TossApiError(TossError):
    """API 에러 응답 (`{"error": {"requestId", "code", "message", "data"}}`).

    `code` 예: invalid-request, ip-not-allowed, token-revoked, order-hours-closed,
    insufficient-buying-power, opposite-pending-order-exists ...
    토스증권 CS 문의 시 `request_id` 를 첨부하면 된다.
    """

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        request_id: Optional[str] = None,
        data: Any = None,
    ):
        self.status = status
        self.code = code
        self.message = message
        self.request_id = request_id
        self.data = data
        text = f"[{status} {code}] {message}"
        if request_id:
            text += f" (requestId={request_id})"
        super().__init__(text)


class TossRateLimitError(TossApiError):
    """429 Too Many Requests 가 재시도 후에도 계속될 때."""


class TossOrderValidationError(TossError, ValueError):
    """서버로 보내기 전 클라이언트에서 걸러낸 잘못된 주문 파라미터."""


class TossProtectedSymbolError(TossError):
    """보호 종목(TOSS_PROTECTED_SYMBOLS)에 대한 주문이라 보내지 않고 막았다."""

    def __init__(self, symbol: str, action: str):
        self.symbol = symbol
        self.action = action
        super().__init__(f"보호 종목 {symbol}: API {action} 차단 (TOSS_PROTECTED_SYMBOLS)")

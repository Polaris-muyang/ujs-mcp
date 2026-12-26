"""Structured error types for ujs-mcp."""

from typing import Any, Dict, Optional


class UjsError(Exception):
    """Base error with stable machine-readable code."""

    default_code: str = "UJS_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: Optional[str] = None,
        hint: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code or self.default_code
        self.message = message
        self.hint = hint
        self.details = details or {}

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "error": self.code,
            "message": self.message,
        }
        if self.hint:
            payload["hint"] = self.hint
        if self.details:
            payload["details"] = self.details
        return payload


class AuthRequiredError(UjsError):
    """Raised when CASTGC is missing or has expired."""

    default_code = "AUTH_REQUIRED"


class CircuitBreakerOpenError(UjsError):
    """Raised when anti-lockout circuit breaker is cooling down."""

    default_code = "CIRCUIT_BREAKER_OPEN"


class UpstreamError(UjsError):
    """Raised on upstream HTTP, network, or parsing failures."""

    default_code = "UPSTREAM_ERROR"


class EndpointPendingCaptureError(UjsError):
    """Raised when a Phase 2 module awaits sanitized browser captures."""

    default_code = "ENDPOINT_PENDING_CAPTURE"


class ValidationError(UjsError):
    """Raised on invalid tool arguments or configuration values."""

    default_code = "VALIDATION_ERROR"


class QrLoginError(UjsError):
    """Raised when the CAS QR login flow fails or times out."""

    default_code = "QR_LOGIN_ERROR"

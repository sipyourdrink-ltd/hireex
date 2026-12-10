"""
Centralized error definitions for the HireEx application.
"""

from enum import StrEnum


class ErrorCategory(StrEnum):
    """Categories of errors that can occur in the application."""

    NETWORK = "network"
    RATE_LIMIT = "rate_limit"
    PARSE = "parse"
    DATABASE = "database"
    AUTHENTICATION = "authentication"
    PERMISSION = "permission"
    NOT_FOUND = "not_found"
    VALIDATION = "validation"
    UNKNOWN = "unknown"


class AppError(Exception):
    """Base application error class."""

    def __init__(
        self,
        message: str,
        category: ErrorCategory = ErrorCategory.UNKNOWN,
        original_error: Exception | None = None,
    ) -> None:
        self.message = message
        self.category = category
        self.original_error = original_error
        super().__init__(message)


class NetworkError(AppError):
    """Error for network-related issues."""

    def __init__(self, message: str, original_error: Exception | None = None) -> None:
        super().__init__(message, ErrorCategory.NETWORK, original_error)


class RateLimitError(AppError):
    """Error for rate limiting issues."""

    def __init__(self, message: str, original_error: Exception | None = None) -> None:
        super().__init__(message, ErrorCategory.RATE_LIMIT, original_error)


class ParseError(AppError):
    """Error for parsing issues."""

    def __init__(self, message: str, original_error: Exception | None = None) -> None:
        super().__init__(message, ErrorCategory.PARSE, original_error)


class DatabaseError(AppError):
    """Error for database-related issues."""

    def __init__(self, message: str, original_error: Exception | None = None) -> None:
        super().__init__(message, ErrorCategory.DATABASE, original_error)

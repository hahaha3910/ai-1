"""Shared exception types for the lab package."""


class LabError(RuntimeError):
    """Base class for all lab errors."""


class ValidationError(LabError):
    """Raised when user-supplied input fails validation."""


class ConflictError(LabError):
    """Raised when a uniqueness constraint (id, alias, dedup key) is violated."""


class NotFoundError(LabError):
    """Raised when a requested record does not exist."""


class ConfigError(LabError):
    """Raised for invalid or unsafe configuration."""


class AtomicWriteError(LabError):
    """Raised when a multi-row registration failed and was rolled back."""

    def __init__(
        self,
        message: str,
        *,
        rolled_back: bool = False,
        rollback_error: str | None = None,
        task_id: str | None = None,
        updated_range: str | None = None,
    ) -> None:
        super().__init__(message)
        self.rolled_back = rolled_back
        self.rollback_error = rollback_error
        self.task_id = task_id
        self.updated_range = updated_range

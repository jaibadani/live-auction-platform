"""Typed domain errors. The API layer maps each one to an HTTP status."""


class DomainError(Exception):
    """Base class. `code` is a stable, machine-readable identifier."""

    code = "domain_error"


class IllegalTransition(DomainError):
    code = "illegal_transition"

    def __init__(self, current: str, target: str) -> None:
        self.current = current
        self.target = target
        super().__init__(f"cannot move auction from {current} to {target}")

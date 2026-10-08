"""One exception for every "no" the gate says. app.py turns it into an ErrorBody response."""

from __future__ import annotations

from contract.models import ErrorCode


class GateError(Exception):
    def __init__(self, status: int, code: ErrorCode, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message

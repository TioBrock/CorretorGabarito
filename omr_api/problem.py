"""Erros de aplicação expostos como JSON padronizado pela API."""

from __future__ import annotations

from typing import Any


class ApiProblem(Exception):
    def __init__(self, status_code: int, code: str, message: str, details: Any = None) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details

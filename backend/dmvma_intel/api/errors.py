"""One error format for every failure. Messages never contain submitted values or internals."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.exc import DBAPIError, OperationalError
from starlette.exceptions import HTTPException

log = logging.getLogger("dmvma_intel.api")


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[str] = []


class ErrorResponse(BaseModel):
    error: ErrorBody
    request_id: str | None = None


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str,
                 details: list[str] | None = None) -> None:
        super().__init__(code)
        self.status, self.code, self.message, self.details = status, code, message, details or []


def not_found(what: str) -> ApiError:
    """Also used for things the caller may not see, so their existence is not revealed."""
    return ApiError(404, "not_found", f"{what} not found")


def error_response(request: Request, status: int, code: str, message: str,
                   details: list[str] | None = None,
                   headers: dict[str, str] | None = None) -> JSONResponse:
    body: dict[str, Any] = ErrorResponse(
        error=ErrorBody(code=code, message=message, details=details or []),
        request_id=getattr(request.state, "request_id", None)).model_dump()
    return JSONResponse(body, status_code=status, headers=headers)


def sqlstate(exc: DBAPIError) -> str | None:
    details = exc.orig.args[0] if exc.orig is not None and exc.orig.args else None
    return details.get("C") if isinstance(details, dict) else None


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    def _api(request: Request, exc: ApiError) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else None
        return error_response(request, exc.status, exc.code, exc.message, exc.details, headers)

    @app.exception_handler(HTTPException)
    def _http(request: Request, exc: HTTPException) -> JSONResponse:
        codes = {404: "not_found", 405: "method_not_allowed"}
        return error_response(request, exc.status_code,
                              codes.get(exc.status_code, "http_error"), str(exc.detail))

    @app.exception_handler(RequestValidationError)
    def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]
        return error_response(request, 422, "invalid_request", "The request is not valid",
                              details)

    @app.exception_handler(DBAPIError)
    def _database(request: Request, exc: DBAPIError) -> JSONResponse:
        state = sqlstate(exc)
        log.error("database error", extra={"data": {
            "sqlstate": state, "request_id": getattr(request.state, "request_id", None)}})
        if state == "42501":  # refused by a grant or an RLS policy
            return error_response(request, 403, "forbidden", "Not allowed")
        if isinstance(exc, OperationalError) or exc.connection_invalidated:
            return error_response(request, 503, "unavailable", "The database is not available")
        return error_response(request, 500, "internal_error", "Something went wrong")

"""One shape for every error: `{"error": {"code", "message", "request_id"}}`."""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException

from rowbridge.readers import MESSAGES, ReadError
from rowbridge.telemetry import log

STATUS_CODES = {
    "file_too_large": 413,
    "too_many_rows": 422,
    "too_many_columns": 422,
    "unsupported_file": 415,
    "unreadable_file": 422,
    "empty_file": 422,
    "not_found": 404,
    "wrong_state": 409,
    "invalid_answer": 422,
    "rate_limited": 429,
    "owner_only": 403,
    "internal": 500,
}
DEFAULT_MESSAGES = {
    **MESSAGES,
    "not_found": "There is nothing here. It may have expired.",
    "wrong_state": "That is not possible at this point of the import.",
    "invalid_answer": "Part of the request is missing or not valid.",
    "rate_limited": "Too many imports for now. Please try again later.",
    "owner_only": "Only the owner can do this.",
    "internal": "Something went wrong on our side.",
}


class ErrorDetail(BaseModel):
    code: str
    message: str
    request_id: str


class ErrorBody(BaseModel):
    error: ErrorDetail


class ApiError(Exception):
    def __init__(
        self, code: str, message: str | None = None, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(code)
        self.code = code
        self.message = message or DEFAULT_MESSAGES[code]
        self.headers = headers


def error_response(
    request: Request, code: str, message: str | None = None, headers: dict[str, str] | None = None
) -> JSONResponse:
    body = ErrorBody(
        error=ErrorDetail(
            code=code,
            message=message or DEFAULT_MESSAGES[code],
            request_id=getattr(request.state, "request_id", ""),
        )
    )
    return JSONResponse(body.model_dump(), STATUS_CODES[code], headers)


def add_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, error: ApiError) -> JSONResponse:
        return error_response(request, error.code, error.message, error.headers)

    @app.exception_handler(ReadError)
    async def _read_error(request: Request, error: ReadError) -> JSONResponse:
        return error_response(request, error.code)

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, error: RequestValidationError) -> JSONResponse:
        # An id that is not a UUID cannot belong to anything
        in_path = any(problem["loc"][:1] == ("path",) for problem in error.errors())
        return error_response(request, "not_found" if in_path else "invalid_answer")

    @app.exception_handler(HTTPException)
    async def _http_error(request: Request, error: HTTPException) -> JSONResponse:
        code = "file_too_large" if error.status_code == 413 else "not_found"
        response = error_response(request, code)
        if error.status_code not in {404, 413}:
            response.status_code = error.status_code
        return response

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, error: Exception) -> JSONResponse:
        log.error("request_failed", exc_info=error)
        return error_response(request, "internal")

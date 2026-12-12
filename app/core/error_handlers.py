"""Stable, redacted HTTP error contracts for the synthetic platform."""
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import DBAPIError, TimeoutError as PoolTimeoutError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from app.utils import exceptions as domain

# Messages deliberately omit identifiers, request bodies, SQL and driver details.
RULES = (
    ((domain.InvalidActivationError,), 400, "invalid_activation", "Invalid activation"),
    ((domain.ActivationConflictError,), 409, "activation_conflict", "Activation approval unavailable"),
    ((domain.AuthenticationError,), 401, "unauthenticated", "Authentication required"),
    ((domain.RefreshTokenInvalidError,), 401, "invalid_refresh", "Invalid refresh token"),
    ((domain.AuthorizationError,), 403, "forbidden", "Operation not permitted"),
    ((domain.VoterNotEligibleError,), 403, "voter_not_eligible", "Voter is not eligible"),
    ((domain.CandidateNotFoundError, domain.VoterNotFoundError, domain.UserNotFoundError,
      domain.BoothNotFoundError, domain.ConstituencyNotFoundError, domain.ElectionNotFoundError,
      domain.ResourceNotFoundError), 404, "not_found", "Resource not found"),
    ((domain.ElectionNotActiveError,), 409, "election_not_open", "Election is not open"),
    ((domain.BoothClosedError, domain.BoothAlreadyOpenError, domain.BoothAlreadyClosedError), 409, "booth_state", "Polling booth state does not permit operation"),
    ((domain.DuplicateVoteError,), 409, "duplicate_vote", "Vote or retry conflicts with an existing record"),
    ((domain.DuplicateVoterError, domain.DuplicateCandidateError, domain.DuplicateUserError,
      domain.DuplicateConstituencyError, domain.DuplicateBoothError), 409, "conflict", "Resource conflicts with an existing record"),
    ((domain.MaxCandidatesReachedError, domain.BoothCapacityExceededError), 409, "limit_reached", "Configured limit reached"),
    ((domain.InvalidTransitionError,), 409, "invalid_transition", "Status transition is not permitted"),
    ((domain.CandidateNotInConstituencyError,), 422, "candidate_not_eligible", "Candidate is not eligible in this constituency"),
    ((domain.InvalidConstituencyError,), 422, "constituency_mismatch", "Constituency mismatch"),
    ((domain.ValidationError, domain.InvalidNationalIdError, domain.InvalidDateError, domain.InvalidPasswordError), 422, "validation_failed", "Invalid request"),
    ((domain.DatabaseError, domain.QueueError), 500, "internal_error", "Internal service failure"),
)


def domain_contract(exc):
    for classes, status, code, message in RULES:
        if isinstance(exc, classes):
            return status, code, message
    return 400, "domain_error", "Operation rejected"


def sqlstate(exc):
    seen = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        value = getattr(current, "sqlstate", None) or getattr(current, "pgcode", None)
        if value:
            return value
        current = getattr(current, "orig", None) or current.__cause__ or current.__context__
    return None


def database_contract(exc):
    from sqlalchemy.exc import DataError, IntegrityError

    if isinstance(exc, PoolTimeoutError) or sqlstate(exc) in {"55P03", "40001", "40P01"}:
        return 503, "busy_retry", "Database temporarily busy"
    if isinstance(exc, IntegrityError):
        return 409, "conflict", "Resource conflicts with a database constraint"
    if isinstance(exc, DataError):
        return 422, "invalid_value", "Invalid value"
    return 500, "internal_error", "Internal database failure"


def response(request, status, code, detail, headers=None):
    rid = getattr(request.state, "error_request_id", None) or str(uuid4())
    request.state.error_request_id = rid
    hdr = dict(headers or {})
    hdr["X-Request-ID"] = rid
    if status == 503:
        hdr["Retry-After"] = "1"
    if status == 429:
        hdr.setdefault("Retry-After", "60")
    if status == 401:
        hdr.setdefault("WWW-Authenticate", "Bearer")
    return JSONResponse({"error_code": code, "detail": detail, "request_id": rid}, status_code=status, headers=hdr)


def register_error_handlers(app: FastAPI):
    @app.exception_handler(domain.ElectionException)
    async def domain_error(request: Request, exc: domain.ElectionException):
        return response(request, *domain_contract(exc))

    @app.exception_handler(DBAPIError)
    @app.exception_handler(PoolTimeoutError)
    async def db_error(request: Request, exc):
        return response(request, *database_contract(exc))

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        return response(request, 422, "validation_failed", "Invalid request")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        codes = {400: "bad_request", 401: "unauthenticated", 403: "forbidden", 404: "not_found",
                 405: "method_not_allowed", 409: "conflict", 410: "retired_endpoint", 422: "validation_failed", 429: "rate_limited"}
        # The registered routes supply fixed strings; do not expose arbitrary exception detail.
        messages = {400: "Invalid request", 401: "Authentication required", 403: "Operation not permitted",
                    404: "Resource not found", 405: "Method not allowed", 409: "Operation conflicts with existing state",
                    410: "Use election-scoped results", 422: "Invalid request", 429: "Too many requests"}
        return response(request, exc.status_code, codes.get(exc.status_code, "http_error"),
                        messages.get(exc.status_code, "Request failed"), exc.headers)

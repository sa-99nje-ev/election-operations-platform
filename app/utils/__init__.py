"""
Utility modules for common application functionality.
"""



from .enums import (
    UserRole,
    VoterStatus,
    BoothStatus,
    AuditOutcome,
    AuditEventType,
    ElectionConfig,
    CONFIG,
    PasswordPolicy,
)

from .exceptions import (
    ElectionException,
    AuthenticationError,
    AuthorizationError,
    DuplicateVoteError,
    DuplicateVoterError,
    DuplicateCandidateError,
    DuplicateUserError,
    DuplicateConstituencyError,
    DuplicateBoothError,
    CandidateNotFoundError,
    VoterNotFoundError,
    UserNotFoundError,
    BoothNotFoundError,
    BoothClosedError,
    BoothAlreadyOpenError,
    BoothAlreadyClosedError,
    BoothCapacityExceededError,
    ConstituencyNotFoundError,
    InvalidConstituencyError,
    CandidateNotInConstituencyError,
    MaxCandidatesReachedError,
    RefreshTokenInvalidError,
    AuditLogError,
    InvalidPasswordError,
    DatabaseError,
    QueueError,
    ValidationError,
    ResourceNotFoundError,
    BusinessRuleViolationError,
    InvalidNationalIdError,
    InvalidDateError,
    ElectionNotActiveError,
)

from .logging_config import configure_logging, get_request_id, get_logger

__all__ = ['UserRole', 'VoterStatus', 'BoothStatus', 'AuditOutcome', 'AuditEventType', 'ElectionConfig', 'CONFIG', 'PasswordPolicy', 'ElectionException', 'AuthenticationError', 'AuthorizationError', 'DuplicateVoteError', 'DuplicateVoterError', 'DuplicateCandidateError', 'DuplicateUserError', 'DuplicateConstituencyError', 'DuplicateBoothError', 'CandidateNotFoundError', 'VoterNotFoundError', 'UserNotFoundError', 'BoothNotFoundError', 'BoothClosedError', 'BoothAlreadyOpenError', 'BoothAlreadyClosedError', 'BoothCapacityExceededError', 'ConstituencyNotFoundError', 'InvalidConstituencyError', 'CandidateNotInConstituencyError', 'MaxCandidatesReachedError', 'RefreshTokenInvalidError', 'AuditLogError', 'InvalidPasswordError', 'DatabaseError', 'QueueError', 'ValidationError', 'ResourceNotFoundError', 'BusinessRuleViolationError', 'InvalidNationalIdError', 'InvalidDateError', 'ElectionNotActiveError', 'configure_logging', 'get_request_id', 'get_logger']

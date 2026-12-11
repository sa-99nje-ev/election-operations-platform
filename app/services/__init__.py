"""Lazy service exports; importing the dispatcher never initializes API authentication."""
from importlib import import_module

_EXPORTS = {'ServiceFactory': 'app.services.factories', 'AuthService': 'app.services.auth_service', 'VoterService': 'app.services.voter_service', 'CandidateService': 'app.services.candidate_service', 'PollingBoothService': 'app.services.polling_booth_service', 'VotingService': 'app.services.voting_service'}
__all__ = list(_EXPORTS)


def __getattr__(name):
    if name in _EXPORTS:
        return getattr(import_module(_EXPORTS[name]), name)
    raise AttributeError(name)

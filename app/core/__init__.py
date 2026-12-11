"""Lazy compatibility exports: importing worker utilities does not initialize JWT helpers."""
from importlib import import_module

__all__ = ["settings", "get_password_hash", "verify_password", "create_access_token", "decode_access_token"]


def __getattr__(name):
    if name == "settings":
        return import_module("app.config.settings").settings
    if name in __all__:
        return getattr(import_module("app.core.security"), name)
    raise AttributeError(name)

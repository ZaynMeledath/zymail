from __future__ import annotations

import hashlib
import sys
import uuid
from typing import Any

from .config import Problem, Settings


def account(s: Settings) -> str:
    identity = (
        s.provider,
        s.sender,
        s.host,
        s.port,
        s.security,
        s.username,
        s.client_id,
        s.tenant,
    )
    return hashlib.sha256(repr(identity).encode()).hexdigest()


def vault() -> Any:
    import keyring

    backend = keyring.get_keyring()
    for candidate in getattr(backend, "backends", [backend]):
        if (
            type(candidate).__module__
            in {
                "keyring.backends.macOS",
                "keyring.backends.Windows",
                "keyring.backends.SecretService",
                "keyring.backends.kwallet",
                "keyring.backends.libsecret",
            }
            and candidate.priority > 0
        ):
            return candidate
    raise Problem(
        "No supported system keychain. Unlock or install a native keyring backend."
    )


def windows_secret(backend: Any, key: str, value: str | None) -> str | None:
    """Store a large MSAL cache across Credential Manager entries."""
    service = "zymail/" + key
    previous = backend.get_password(service, key)
    if value is None and not previous:
        return None
    old = []
    if previous:
        generation, count = previous.split(":")
        old = [f"{service}/{generation}/{i}" for i in range(int(count))]
    if value is None:
        return "".join(backend.get_password(item, key) for item in old)
    if value:
        generation = uuid.uuid4().hex
        chunks = [value[i : i + 600] for i in range(0, len(value), 600)]
        for i, chunk in enumerate(chunks):
            backend.set_password(f"{service}/{generation}/{i}", key, chunk)
        backend.set_password(service, key, f"{generation}:{len(chunks)}")
    elif previous:
        backend.delete_password(service, key)
    for item in old:
        backend.delete_password(item, key)
    return value


def secret(key: str, value: str | None = None, *, required: bool = True) -> str:
    try:
        backend = vault()
        if sys.platform == "win32":
            result = windows_secret(backend, key, value)
            if value is not None:
                return value
        elif value is not None:
            if value:
                backend.set_password("zymail", key, value)
            elif backend.get_password("zymail", key) is not None:
                backend.delete_password("zymail", key)
            return value
        else:
            result = backend.get_password("zymail", key)
    except Problem:
        raise
    except Exception:  # noqa: BLE001 - provider exceptions can contain credentials
        raise Problem(
            "Cannot access system keychain. Check keyring and unlock your account."
        ) from None
    if not result and required:
        raise Problem("Missing credential. Run zymail setup.")
    return result or ""

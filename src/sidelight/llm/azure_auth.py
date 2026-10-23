"""Microsoft Entra ID tokens for Azure OpenAI / Foundry (reuses `az login`, VS Code, etc.)."""

from __future__ import annotations

import threading
import time
from typing import Any

from sidelight.llm.types import ProviderError

SCOPE = "https://cognitiveservices.azure.com/.default"

_lock = threading.Lock()
_credential: Any = None
_token: Any = None


def get_entra_token() -> str:
    global _credential, _token
    with _lock:
        if _token is not None and _token.expires_on - 300 > time.time():
            return _token.token
        try:
            from azure.identity import DefaultAzureCredential
        except ImportError as exc:  # pragma: no cover - dependency is declared, but stay graceful
            raise ProviderError("Install 'azure-identity' to sign in to Azure OpenAI without an API key.") from exc
        if _credential is None:
            _credential = DefaultAzureCredential(
                exclude_managed_identity_credential=True,
                exclude_workload_identity_credential=True,
            )
        try:
            _token = _credential.get_token(SCOPE)
        except Exception as exc:  # noqa: BLE001
            first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__
            raise ProviderError(
                "Microsoft Entra ID sign-in failed. Run 'az login' or add an API key in Settings. "
                f"({first_line[:200]})"
            ) from exc
        return _token.token

"""Secret storage backends for the Purrcy Host Node.

Provides:
- ``KeyringSecretStore``: System keyring (Linux Secret Service / macOS Keychain) default backend.
- ``EncryptedVaultSecretStore``: Explicit ``0600`` Fernet-encrypted local vault file
  unlocked via ``PURRCY_VAULT_KEY_FILE`` or systemd ``LoadCredential=`` (``CREDENTIALS_DIRECTORY``).
- ``InMemorySecretStore``: Ephemeral in-memory fake for tests.

Locked or unavailable keyrings always fail loudly with ``SecretStoreError`` instead
of silently falling back to plaintext storage.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol, cast

import keyring
import keyring.backends.fail
import keyring.backends.null
import keyring.errors
from cryptography.fernet import Fernet, InvalidToken

SERVICE_NAME = "purrcy"


class SecretStoreError(RuntimeError):
    """Structured error raised when secret storage is locked, unavailable, or misconfigured."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _KeyringLike(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...

    def set_password(self, service: str, username: str, password: str) -> None: ...

    def delete_password(self, service: str, username: str) -> None: ...


class InMemorySecretStore:
    """In-memory SecretStore fake for deterministic offline tests."""

    def __init__(self, initial: Mapping[str, str] | None = None) -> None:
        self._data: dict[str, str] = dict(initial) if initial else {}

    def get(self, key: str) -> str | None:
        return self._data.get(key)

    def set(self, key: str, value: str) -> None:
        self._data[key] = value

    def delete(self, key: str) -> None:
        self._data.pop(key, None)


class KeyringSecretStore:
    """System keyring (Linux Secret Service / macOS Keychain) SecretStore backend."""

    def __init__(
        self,
        service_name: str = SERVICE_NAME,
        backend: Any = None,
        platform_name: str | None = None,
    ) -> None:
        self._service_name = service_name
        self._backend = backend
        self._platform_name = platform_name or sys.platform

    def _keyring_label(self) -> str:
        if self._platform_name == "darwin":
            return "macOS Keychain"
        return "system keyring (Linux Secret Service)"

    def _vault_hint(self) -> str:
        if self._platform_name == "darwin":
            return (
                "Unlock your macOS login keychain, or configure "
                "security.secret_store = 'vault' with PURRCY_VAULT_KEY_FILE "
                "for headless/SSH sessions."
            )
        return (
            "Unlock or install a Secret Service provider, or (recommended for WSL2 and "
            "headless servers) configure security.secret_store = 'vault' with "
            "PURRCY_VAULT_KEY_FILE or systemd LoadCredential=."
        )

    def _resolve_backend(self) -> _KeyringLike:
        backend: Any = self._backend if self._backend is not None else keyring.get_keyring()
        if isinstance(backend, (keyring.backends.fail.Keyring, keyring.backends.null.Keyring)):
            raise SecretStoreError(
                code="keyring_unavailable",
                message=f"No usable {self._keyring_label()} is available. {self._vault_hint()}",
            )
        return backend  # type: ignore[return-value]

    def _translate_error(self, exc: Exception) -> SecretStoreError:
        if isinstance(exc, SecretStoreError):
            return exc
        if isinstance(exc, keyring.errors.KeyringLocked):
            return SecretStoreError(
                code="keyring_locked",
                message=f"{self._keyring_label()} is locked. {self._vault_hint()}",
            )
        if isinstance(exc, (keyring.errors.NoKeyringError, keyring.errors.InitError)):
            return SecretStoreError(
                code="keyring_unavailable",
                message=f"{self._keyring_label()} is unavailable ({exc}). {self._vault_hint()}",
            )
        return SecretStoreError(
            code="keyring_error",
            message=f"{self._keyring_label()} operation failed: {exc}",
        )

    def get(self, key: str) -> str | None:
        try:
            backend = self._resolve_backend()
            return backend.get_password(self._service_name, key)
        except Exception as exc:
            raise self._translate_error(exc) from exc

    def set(self, key: str, value: str) -> None:
        try:
            backend = self._resolve_backend()
            backend.set_password(self._service_name, key, value)
        except Exception as exc:
            raise self._translate_error(exc) from exc

    def delete(self, key: str) -> None:
        try:
            backend = self._resolve_backend()
            backend.delete_password(self._service_name, key)
        except keyring.errors.PasswordDeleteError:
            return
        except Exception as exc:
            raise self._translate_error(exc) from exc


class EncryptedVaultSecretStore:
    """Explicit 0600 Fernet-encrypted local vault SecretStore backend."""

    def __init__(
        self,
        vault_path: Path,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._vault_path = vault_path
        self._env = os.environ if env is None else env

    def _resolve_key_file(self) -> Path:
        explicit = self._env.get("PURRCY_VAULT_KEY_FILE")
        if explicit:
            key_path = Path(explicit).expanduser()
            if not key_path.is_file():
                raise SecretStoreError(
                    code="vault_key_missing",
                    message=f"Configured PURRCY_VAULT_KEY_FILE does not exist: {key_path}",
                )
            return key_path

        cred_dir_raw = self._env.get("CREDENTIALS_DIRECTORY")
        if cred_dir_raw:
            cred_dir = Path(cred_dir_raw)
            for candidate_name in ("purrcy_vault_key", "vault_key"):
                candidate = cred_dir / candidate_name
                if candidate.is_file():
                    return candidate

        raise SecretStoreError(
            code="vault_key_missing",
            message=(
                "Encrypted vault backend requires PURRCY_VAULT_KEY_FILE or a systemd "
                "LoadCredential= file (purrcy_vault_key / vault_key) in CREDENTIALS_DIRECTORY."
            ),
        )

    def _fernet(self) -> Fernet:
        key_file = self._resolve_key_file()
        try:
            material = key_file.read_bytes().strip()
        except OSError as exc:
            raise SecretStoreError(
                code="vault_key_unreadable",
                message=f"Unable to read vault key file {key_file}: {exc}",
            ) from exc
        if not material:
            raise SecretStoreError(
                code="vault_key_missing",
                message=f"Vault key file is empty: {key_file}",
            )
        digest = hashlib.sha256(material).digest()
        fernet_key = base64.urlsafe_b64encode(digest)
        return Fernet(fernet_key)

    def _load(self) -> dict[str, str]:
        fernet = self._fernet()
        if not self._vault_path.exists():
            return {}
        try:
            ciphertext = self._vault_path.read_bytes()
            plaintext = fernet.decrypt(ciphertext)
            parsed = json.loads(plaintext.decode("utf-8"))
        except InvalidToken as exc:
            raise SecretStoreError(
                code="vault_decrypt_failed",
                message=(
                    f"Failed to decrypt vault at {self._vault_path}. "
                    "Verify that the vault key matches the file."
                ),
            ) from exc
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            raise SecretStoreError(
                code="vault_corrupt",
                message=f"Unable to load encrypted vault {self._vault_path}: {exc}",
            ) from exc

        if not isinstance(parsed, dict):
            raise SecretStoreError(
                code="vault_corrupt",
                message=f"Encrypted vault {self._vault_path} has invalid structure.",
            )
        typed_parsed = cast(dict[Any, Any], parsed)
        return {str(k): str(v) for k, v in typed_parsed.items()}

    def _save(self, data: dict[str, str]) -> None:
        fernet = self._fernet()
        payload = json.dumps(data, sort_keys=True).encode("utf-8")
        token = fernet.encrypt(payload)

        self._vault_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".vault.",
            suffix=".tmp",
            dir=str(self._vault_path.parent),
        )
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(token)
            os.replace(tmp_name, self._vault_path)
            os.chmod(self._vault_path, 0o600)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def get(self, key: str) -> str | None:
        return self._load().get(key)

    def set(self, key: str, value: str) -> None:
        data = self._load()
        data[key] = value
        self._save(data)

    def delete(self, key: str) -> None:
        data = self._load()
        if key in data:
            del data[key]
            self._save(data)

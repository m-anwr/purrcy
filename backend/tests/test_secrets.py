"""Tests for SecretStore backends: keyring, encrypted 0600 vault, and in-memory fake."""

from __future__ import annotations

import stat
from pathlib import Path

import keyring.backends.fail
import keyring.errors
import pytest

from purrcy.secrets import (
    EncryptedVaultSecretStore,
    InMemorySecretStore,
    KeyringSecretStore,
    SecretStoreError,
)


class _LockedKeyringBackend:
    """Fake keyring backend that simulates a locked Linux Secret Service."""

    def get_password(self, service: str, username: str) -> str | None:
        raise keyring.errors.KeyringLocked("Secret Service collection is locked")

    def set_password(self, service: str, username: str, password: str) -> None:
        raise keyring.errors.KeyringLocked("Secret Service collection is locked")

    def delete_password(self, service: str, username: str) -> None:
        raise keyring.errors.KeyringLocked("Secret Service collection is locked")


class _WorkingKeyringBackend:
    """Fake keyring backend that simulates an unlocked Linux Secret Service."""

    def __init__(self) -> None:
        self._store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self._store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self._store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self._store:
            raise keyring.errors.PasswordDeleteError("missing")
        del self._store[(service, username)]


class TestInMemorySecretStore:
    def test_set_get_delete_roundtrip(self) -> None:
        store = InMemorySecretStore()
        assert store.get("jwt_signing_key") is None

        store.set("jwt_signing_key", "super-secret")
        assert store.get("jwt_signing_key") == "super-secret"

        store.delete("jwt_signing_key")
        assert store.get("jwt_signing_key") is None
        # Deleting a non-existent key is a safe no-op
        store.delete("jwt_signing_key")


class TestKeyringSecretStore:
    def test_roundtrip_against_unlocked_backend(self) -> None:
        store = KeyringSecretStore(backend=_WorkingKeyringBackend())
        assert store.get("jwt_signing_key") is None

        store.set("jwt_signing_key", "secret-123")
        assert store.get("jwt_signing_key") == "secret-123"

        store.delete("jwt_signing_key")
        assert store.get("jwt_signing_key") is None

    def test_locked_keyring_fails_loudly_with_structured_error(self) -> None:
        store = KeyringSecretStore(backend=_LockedKeyringBackend())

        with pytest.raises(SecretStoreError) as exc_info:
            store.get("jwt_signing_key")

        assert exc_info.value.code == "keyring_locked"
        assert "vault" in exc_info.value.message.lower()

    def test_unavailable_fail_keyring_fails_loudly_without_plaintext_fallback(self) -> None:
        store = KeyringSecretStore(backend=keyring.backends.fail.Keyring(), platform_name="linux")

        with pytest.raises(SecretStoreError) as exc_info:
            store.set("jwt_signing_key", "secret-123")

        assert exc_info.value.code == "keyring_unavailable"
        assert "wsl2" in exc_info.value.message.lower()
        assert "vault" in exc_info.value.message.lower()

    def test_darwin_keyring_error_mentions_macos_keychain(self) -> None:
        store = KeyringSecretStore(backend=_LockedKeyringBackend(), platform_name="darwin")

        with pytest.raises(SecretStoreError) as exc_info:
            store.get("jwt_signing_key")

        assert exc_info.value.code == "keyring_locked"
        assert "macos keychain" in exc_info.value.message.lower()
        assert "linux" not in exc_info.value.message.lower()


class TestEncryptedVaultSecretStore:
    def test_encrypts_secrets_with_0600_permissions_and_env_key_file(self, tmp_path: Path) -> None:
        key_file = tmp_path / "vault.key"
        key_file.write_text("my-passphrase-material-for-vault", encoding="utf-8")
        vault_path = tmp_path / "vault.enc"

        store = EncryptedVaultSecretStore(
            vault_path=vault_path,
            env={"PURRCY_VAULT_KEY_FILE": str(key_file)},
        )
        store.set("jwt_signing_key", "top-secret-value")

        assert vault_path.exists()
        mode = stat.S_IMODE(vault_path.stat().st_mode)
        assert mode == 0o600
        raw_bytes = vault_path.read_bytes()
        assert b"top-secret-value" not in raw_bytes

        # Fresh instance reads back the decrypted secret
        reloaded = EncryptedVaultSecretStore(
            vault_path=vault_path,
            env={"PURRCY_VAULT_KEY_FILE": str(key_file)},
        )
        assert reloaded.get("jwt_signing_key") == "top-secret-value"

        reloaded.delete("jwt_signing_key")
        assert reloaded.get("jwt_signing_key") is None

    def test_unlocks_via_systemd_credentials_directory(self, tmp_path: Path) -> None:
        cred_dir = tmp_path / "creds"
        cred_dir.mkdir()
        (cred_dir / "purrcy_vault_key").write_text("systemd-credential-key", encoding="utf-8")
        vault_path = tmp_path / "vault.enc"

        store = EncryptedVaultSecretStore(
            vault_path=vault_path,
            env={"CREDENTIALS_DIRECTORY": str(cred_dir)},
        )
        store.set("provider:openai", "sk-test-123")
        assert store.get("provider:openai") == "sk-test-123"

    def test_missing_vault_key_fails_loudly(self, tmp_path: Path) -> None:
        store = EncryptedVaultSecretStore(vault_path=tmp_path / "vault.enc", env={})

        with pytest.raises(SecretStoreError) as exc_info:
            store.get("jwt_signing_key")

        assert exc_info.value.code == "vault_key_missing"

    def test_wrong_vault_key_fails_with_decrypt_error(self, tmp_path: Path) -> None:
        key_a = tmp_path / "key_a"
        key_b = tmp_path / "key_b"
        key_a.write_text("key-material-a", encoding="utf-8")
        key_b.write_text("key-material-b", encoding="utf-8")
        vault_path = tmp_path / "vault.enc"

        writer = EncryptedVaultSecretStore(
            vault_path=vault_path,
            env={"PURRCY_VAULT_KEY_FILE": str(key_a)},
        )
        writer.set("jwt_signing_key", "secret")

        wrong_reader = EncryptedVaultSecretStore(
            vault_path=vault_path,
            env={"PURRCY_VAULT_KEY_FILE": str(key_b)},
        )
        with pytest.raises(SecretStoreError) as exc_info:
            wrong_reader.get("jwt_signing_key")

        assert exc_info.value.code == "vault_decrypt_failed"

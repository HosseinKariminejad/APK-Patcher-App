"""Keystore management, zipalign, apksigner signing and verification.

Passwords are passed to tools via environment variables (`env:` / `-storepass:env`)
so they never appear on the command line or in the process list.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .tools import ToolRunner

DEBUG_KEYSTORE = Path.home() / ".android" / "debug.keystore"
_STORE_ENV = "APKPATCH_STORE_PW"
_KEY_ENV = "APKPATCH_KEY_PW"


@dataclass
class KeystoreConfig:
    path: Path
    alias: str
    store_password: str
    key_password: str

    def validate(self) -> None:
        if not self.path.is_file():
            raise ValueError(f"Keystore not found: {self.path}. Generate one or choose an existing file.")
        if not self.alias:
            raise ValueError("Key alias is required.")
        if not self.store_password or not self.key_password:
            raise ValueError("Keystore and key passwords are required.")

    @classmethod
    def android_debug(cls) -> "KeystoreConfig":
        """The standard Android debug keystore. Test builds only."""
        return cls(DEBUG_KEYSTORE, "androiddebugkey", "android", "android")


def generate_keystore(runner: ToolRunner, cfg: KeystoreConfig,
                      validity_days: int = 10000,
                      dname: str = "CN=APK Patch Test, O=Local Testing, C=US") -> Path:
    """Create a self-signed RSA-2048 keystore for testing."""
    if cfg.path.exists():
        raise ValueError(f"{cfg.path} already exists; choose another path.")
    if cfg.store_password != cfg.key_password:
        # PKCS12 (the JDK default) does not support distinct key passwords.
        raise ValueError("Generated keystores need identical store and key passwords.")
    cfg.path.parent.mkdir(parents=True, exist_ok=True)
    runner.run("keytool", [
        "-genkeypair", "-v",
        "-keystore", cfg.path,
        "-storetype", "PKCS12",
        "-alias", cfg.alias,
        "-keyalg", "RSA", "-keysize", "2048",
        "-validity", validity_days,
        "-dname", dname,
        "-storepass:env", _STORE_ENV,
    ], env={_STORE_ENV: cfg.store_password})
    return cfg.path


def zipalign(runner: ToolRunner, src: Path, dst: Path, page_kb: int = 4) -> None:
    """Align an APK. page_kb=16 is needed for 16 KB page-size compatibility."""
    if page_kb == 16:
        args = ["-f", "-P", "16", "-v", "4", src, dst]
    else:
        args = ["-f", "-p", "4", src, dst]
    runner.run("zipalign", args)


def sign_apk(runner: ToolRunner, unsigned: Path, out: Path, cfg: KeystoreConfig) -> None:
    """Sign with apksigner. apksigner strips the debug signature apktool added."""
    runner.run("apksigner", [
        "sign",
        "--ks", cfg.path,
        "--ks-key-alias", cfg.alias,
        "--ks-pass", f"env:{_STORE_ENV}",
        "--key-pass", f"env:{_KEY_ENV}",
        "--out", out,
        unsigned,
    ], env={_STORE_ENV: cfg.store_password, _KEY_ENV: cfg.key_password})


def verify_apk(runner: ToolRunner, apk: Path) -> None:
    runner.run("apksigner", ["verify", "--print-certs", apk])
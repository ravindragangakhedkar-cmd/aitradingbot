"""Encrypted local persistence for the current daily FYERS access token."""
import base64
import hashlib
import os
from pathlib import Path
from cryptography.fernet import Fernet, InvalidToken
from app.config import get_settings

def _fernet():
    secret = get_settings().app_secret_key
    if not secret or secret == "change-me":
        raise RuntimeError("Set a unique APP_SECRET_KEY before storing broker tokens.")
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
    return Fernet(key)

def _path() -> Path:
    path = Path(get_settings().database_path).parent / "fyers_access_token.enc"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path

def save_token(token: str) -> None:
    path = _path()
    path.write_bytes(_fernet().encrypt(token.encode("utf-8")))
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass

def delete_token() -> None:
    """Remove the encrypted locally persisted FYERS access token."""
    path = _path()
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        raise RuntimeError(f"Could not remove stored FYERS token: {exc}") from exc

def load_token() -> str | None:
    path = _path()
    if not path.exists():
        return None
    try:
        return _fernet().decrypt(path.read_bytes()).decode("utf-8")
    except (InvalidToken, OSError, ValueError):
        return None

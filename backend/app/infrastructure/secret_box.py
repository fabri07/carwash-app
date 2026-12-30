"""Cifrado simétrico de credenciales guardadas en la base (FASE-7C-CONTRATO §5).

`CREDENTIALS_ENCRYPTION_KEY` admite varias claves separadas por coma: se cifra con la primera y
se descifra con cualquiera, así una clave se rota sin reconectar a nadie.
"""

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.config.settings import get_settings


class SecretBoxError(RuntimeError):
    """No hay clave utilizable o lo guardado no se puede descifrar. Sin datos en el mensaje."""


def _box() -> MultiFernet:
    keys = get_settings().credential_keys
    try:
        return MultiFernet([Fernet(key) for key in keys])
    except ValueError:
        raise SecretBoxError("CREDENTIALS_ENCRYPTION_KEY is missing or malformed") from None


def seal(value: str) -> str:
    return _box().encrypt(value.encode()).decode()


def unseal(sealed: str) -> str:
    try:
        return _box().decrypt(sealed.encode()).decode()
    except InvalidToken:
        raise SecretBoxError("stored credential cannot be decrypted") from None

"""Cifrado de las credenciales de WhatsApp y configuración de Meta (7C.4)."""

import pytest
from cryptography.fernet import Fernet

from app.config.settings import Settings, get_settings
from app.infrastructure.secret_box import SecretBoxError, seal, unseal

META = {
    "META_APP_ID": "111",
    "META_APP_SECRET": "app-secret-de-prueba",
    "META_CONFIG_ID": "222",
    "META_VERIFY_TOKEN": "verificacion-de-prueba",
}


@pytest.fixture
def clave(monkeypatch):
    def poner(valor: str) -> None:
        monkeypatch.setattr(get_settings(), "CREDENTIALS_ENCRYPTION_KEY", valor)

    return poner


def test_lo_cifrado_vuelve_igual_y_no_se_lee(clave):
    clave(Fernet.generate_key().decode())
    cifrado = seal("token-inventado")
    assert "token-inventado" not in cifrado
    assert unseal(cifrado) == "token-inventado"


def test_al_rotar_la_clave_lo_viejo_se_sigue_leyendo(clave):
    vieja, nueva = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    clave(vieja)
    antes = seal("token-inventado")
    clave(f"{nueva}, {vieja}")
    assert unseal(antes) == "token-inventado"
    despues = seal("otro")
    clave(nueva)
    assert unseal(despues) == "otro"


@pytest.mark.parametrize("valor", ["", "no-es-una-clave"])
def test_sin_clave_valida_el_error_es_tipado(clave, valor):
    clave(valor)
    with pytest.raises(SecretBoxError):
        seal("token-inventado")


def test_con_otra_clave_no_se_descifra(clave):
    clave(Fernet.generate_key().decode())
    cifrado = seal("token-inventado")
    clave(Fernet.generate_key().decode())
    with pytest.raises(SecretBoxError):
        unseal(cifrado)


def _settings(**cambios: str) -> Settings:
    valores = {**META, "CREDENTIALS_ENCRYPTION_KEY": Fernet.generate_key().decode(), **cambios}
    return Settings.model_validate(valores)


def test_whatsapp_configurado_solo_con_todo():
    assert _settings().whatsapp_configured is True


@pytest.mark.parametrize("vacia", [*META, "CREDENTIALS_ENCRYPTION_KEY"])
def test_una_variable_vacia_lo_apaga(vacia):
    assert _settings(**{vacia: ""}).whatsapp_configured is False


def test_una_clave_mal_formada_lo_apaga():
    assert _settings(CREDENTIALS_ENCRYPTION_KEY="abc").whatsapp_configured is False

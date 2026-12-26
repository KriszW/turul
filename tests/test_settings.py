import pytest

from turul.errors import Invalid
from turul.settings import Settings, origin

BASE = {
    "TURUL_POSTGRES": "postgresql://u:p@db/turul",
    "TURUL_MONGO": "mongodb://db",
    "TURUL_CONTEXT": "context",
    "TURUL_GRANTS": "grants.yaml",
}
PRODUCTION = BASE | {
    "TURUL_MODE": "production",
    "TURUL_OIDC_ISSUER": "https://login.example",
    "TURUL_OIDC_AUDIENCE": "turul",
    "TURUL_VAULT_KEY_FILE": "vault.key",
    "TURUL_ALLOWED_ORIGINS": "https://login.example, https://api.github.com/",
}


def test_production_settings_accept_only_listed_https_origins():
    settings = Settings.from_env(PRODUCTION)
    assert settings.check_origin("https://API.github.com:443/repos/x") == "https://api.github.com"
    for url in ("https://api.github.com:8443", "http://api.github.com", "https://evil.example"):
        with pytest.raises(Invalid):
            settings.check_origin(url)


@pytest.mark.parametrize(
    "missing",
    [
        "TURUL_OIDC_ISSUER",
        "TURUL_OIDC_AUDIENCE",
        "TURUL_VAULT_KEY_FILE",
        "TURUL_ALLOWED_ORIGINS",
    ],
)
def test_production_refuses_to_start_without_each_guard(missing):
    with pytest.raises(Invalid):
        Settings.from_env({k: v for k, v in PRODUCTION.items() if k != missing})


def test_production_refuses_a_plain_http_issuer():
    with pytest.raises(Invalid):
        Settings.from_env(PRODUCTION | {"TURUL_OIDC_ISSUER": "http://login.example"})


def test_development_limits_plain_http_to_loopback():
    settings = Settings.from_env(BASE)
    assert settings.check_origin("http://127.0.0.1:9000/x") == "http://127.0.0.1:9000"
    with pytest.raises(Invalid):
        settings.check_origin("http://intranet.example")


@pytest.mark.parametrize(
    "url", ["file:///etc/passwd", "https://user:pw@host", "https://", "ftp://host"]
)
def test_ambiguous_origins_are_rejected(url):
    with pytest.raises(Invalid):
        origin(url)


def test_connection_strings_can_come_from_mounted_files(tmp_path):
    file = tmp_path / "postgres"
    file.write_text("postgresql://from-file\n", "utf-8")
    env = {k: v for k, v in BASE.items() if k != "TURUL_POSTGRES"}
    found = Settings.from_env(env | {"TURUL_POSTGRES_FILE": str(file)})
    assert found.postgres.get_secret_value() == "postgresql://from-file"
    with pytest.raises(Invalid, match="either"):
        Settings.from_env(BASE | {"TURUL_POSTGRES_FILE": str(file)})
    with pytest.raises(Invalid, match="TURUL_POSTGRES is not set"):
        Settings.from_env(env)
    for content in (b"", b"\xff"):
        file.write_bytes(content)
        with pytest.raises(Invalid, match="TURUL_POSTGRES_FILE"):
            Settings.from_env(env | {"TURUL_POSTGRES_FILE": str(file)})


def test_mistakes_name_the_variable_and_never_the_value():
    with pytest.raises(Invalid) as error:
        Settings.from_env(BASE | {"TURUL_LEASE_SECONDS": "hunter2"})
    assert "TURUL_LEASE_SECONDS" in error.value.message and "hunter2" not in error.value.message
    with pytest.raises(Invalid, match="TURUL_CONTEXT is not set"):
        Settings.from_env({k: v for k, v in BASE.items() if k != "TURUL_CONTEXT"})


def test_the_number_of_jobs_at_once_is_limited():
    assert Settings.from_env(BASE | {"TURUL_WORKER_JOBS": ""}).worker_jobs == 4
    assert Settings.from_env(BASE | {"TURUL_WORKER_JOBS": "1"}).worker_jobs == 1
    for wrong in ("0", "33", "many"):
        with pytest.raises(Invalid, match="TURUL_WORKER_JOBS"):
            Settings.from_env(BASE | {"TURUL_WORKER_JOBS": wrong})


def test_connection_strings_are_not_shown_in_representations():
    assert "u:p@db" not in repr(Settings.from_env(BASE))

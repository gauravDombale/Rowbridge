import re

import pytest
from pydantic import ValidationError

from rowbridge.settings import ENV_FILE, SECRET_FIELDS, Settings
from tests.conftest import MakeSettings


def test_example_file_lists_every_setting(make_settings: MakeSettings) -> None:
    example = (ENV_FILE.parent / ".env.example").read_text()
    names = set(re.findall(r"^([A-Z_]+)=", example, flags=re.MULTILINE))
    assert names == {name.upper() for name in Settings.model_fields}


def test_example_file_works_for_development(make_settings: MakeSettings) -> None:
    settings = Settings(_env_file=ENV_FILE.parent / ".env.example")
    assert settings.app_env == "development"
    assert settings.llm_mode == "fake"


def test_sqlalchemy_url_names_the_psycopg_driver(make_settings: MakeSettings) -> None:
    settings = make_settings(database_url="postgresql://a:b@host:5432/db")
    assert settings.sqlalchemy_url == "postgresql+psycopg://a:b@host:5432/db"


def test_other_databases_are_refused(make_settings: MakeSettings) -> None:
    with pytest.raises(ValidationError, match="DATABASE_URL must start with postgresql://"):
        make_settings(database_url="sqlite:///rowbridge.db")


@pytest.mark.parametrize("field", SECRET_FIELDS)
@pytest.mark.parametrize("value", ["", "change-me"])
def test_production_refuses_unset_secrets(
    make_settings: MakeSettings, field: str, value: str
) -> None:
    with pytest.raises(ValidationError, match=field.upper()):
        make_settings(app_env="production", **{field: value})


def test_production_accepts_real_secrets(make_settings: MakeSettings) -> None:
    assert make_settings(app_env="production").app_env == "production"


def test_secrets_are_hidden_when_printed(make_settings: MakeSettings) -> None:
    assert "test-admin" not in repr(make_settings())


def test_a_failed_check_does_not_print_secrets(make_settings: MakeSettings) -> None:
    with pytest.raises(ValidationError) as failure:
        make_settings(app_env="production", session_secret="change-me")
    assert "test-admin" not in str(failure.value)

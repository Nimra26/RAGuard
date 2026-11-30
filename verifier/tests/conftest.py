import verifier.appenv  # noqa: F401  - before any src import: dummy app secrets, never read the app's .env


import pytest as _pytest


@_pytest.fixture(autouse=True)
def _ignore_machine_settings_file(monkeypatch):
    """Tests use the built-in defaults, not this machine's verifier.env."""
    from verifier.config import VerifierSettings

    monkeypatch.setitem(VerifierSettings.model_config, "env_file", None)

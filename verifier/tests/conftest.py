import verifier.appenv  # noqa: F401  - before any src import: dummy app secrets, never read the app's .env


import pytest as _pytest


@_pytest.fixture(autouse=True)
def _ignore_machine_settings_file(monkeypatch):
    """Tests use the built-in defaults, not this machine's verifier.env."""
    from verifier.config import VerifierSettings

    monkeypatch.setitem(VerifierSettings.model_config, "env_file", None)


@_pytest.fixture(autouse=True)
def _private_library(tmp_path, monkeypatch):
    """Never read or write the real ~/.claim-verifier/library from a test."""
    monkeypatch.setenv("VERIFIER_LIBRARY_DIR", str(tmp_path / "test-library"))

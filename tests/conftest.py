import pytest


@pytest.fixture(autouse=True)
def isolate_web_preload(monkeypatch):
    """Unit-test HTTP clients should not preload the workstation's real corpus."""
    monkeypatch.setenv("KG_NATIVE_PRELOAD", "0")

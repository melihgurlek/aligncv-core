import pytest

from aligncv import tailor as T


@pytest.fixture(autouse=True)
def _fresh_llm_clients():
    """The provider clients are cached for the process; a test that fakes the SDK needs its own."""
    T._CLIENTS.clear()
    yield
    T._CLIENTS.clear()

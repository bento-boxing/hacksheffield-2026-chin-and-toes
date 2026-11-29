import pytest
from fastapi.testclient import TestClient

from margin import config
from margin.supervisor import Supervisor

from tests.fakes import FakeParts


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    """Session data always goes to a temp folder, never into the repo."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    return tmp_path / "data"


@pytest.fixture(autouse=True)
def lean_not_yet_answered(monkeypatch):
    """Every test starts as a fresh process does: Lean has not answered yet (lean_runner.ANSWERED), whatever an
    earlier test with real Lean did. A test that needs a warm Lean sets it itself."""
    from margin import lean_runner

    monkeypatch.setattr(lean_runner, "ANSWERED", False)


@pytest.fixture
def fixtures_dir(tmp_path, monkeypatch):
    """An empty fixtures folder (no golden store), for a test that writes its own. Ask for it by name: the real
    fixtures stay in place for every other test."""
    monkeypatch.setattr(config, "FIXTURES_DIR", tmp_path / "fixtures")
    return tmp_path / "fixtures"


@pytest.fixture
def parts():
    return FakeParts()


def make_supervisor(parts, **kw):
    kw.setdefault("heartbeat", 0.05)
    return Supervisor(parts.agents(), **kw)


@pytest.fixture
def sup(parts):
    return make_supervisor(parts)


def make_client(sup):
    import main

    return TestClient(main.create_app(supervisor=sup))


@pytest.fixture
def client(sup):
    return make_client(sup)

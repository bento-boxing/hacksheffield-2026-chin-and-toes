import pytest
from fastapi.testclient import TestClient

from margin import config
from margin.supervisor import Supervisor

from tests.fakes import FakeParts


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    """Session data always goes to a temp folder, never into the repo."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "FIXTURES_DIR", tmp_path / "fixtures")
    return tmp_path / "data"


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

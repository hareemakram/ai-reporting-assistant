import os
from pathlib import Path

import pytest

from app.db import Warehouse
from app.seed import generate


@pytest.fixture(scope="session")
def db_path(tmp_path_factory) -> Path:
    return generate(tmp_path_factory.mktemp("data") / "kpis.db")


@pytest.fixture(scope="session")
def warehouse(db_path) -> Warehouse:
    return Warehouse(db_path)


@pytest.fixture()
def client(db_path, tmp_path, monkeypatch):
    """FastAPI test client running in offline mode against the session database."""
    from fastapi.testclient import TestClient

    from app import main

    monkeypatch.setenv("KPI_DB_PATH", str(db_path))
    monkeypatch.setenv("STATE_DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.setenv("AGENT_MODE", "mock")
    monkeypatch.setenv("MOCK_DELAY", "0")
    main.services.cache_clear()
    with TestClient(main.app) as c:
        yield c
    main.services.cache_clear()


class Conv:
    def __init__(self):
        self.id = "test"
        self.llm_messages = []
        self.turns = []


@pytest.fixture()
def conv():
    return Conv()

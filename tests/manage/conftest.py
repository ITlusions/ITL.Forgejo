import pytest

from base.app import create_app
from manage.support import World


@pytest.fixture
def world(monkeypatch):
    fake = World()
    fake.install(monkeypatch)
    return fake


@pytest.fixture
def client(world):
    return create_app(validate=False).test_client()

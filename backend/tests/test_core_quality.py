import pytest

from app.core import db


@pytest.fixture
def uninitialized_db():
    engine, factory = db._state.engine, db._state.session_factory
    db._state.engine = None
    db._state.session_factory = None
    yield
    db._state.engine, db._state.session_factory = engine, factory


def test_get_engine_requires_init(uninitialized_db) -> None:
    with pytest.raises(RuntimeError, match="init_engine"):
        db.get_engine()


def test_new_session_requires_init(uninitialized_db) -> None:
    with pytest.raises(RuntimeError, match="init_engine"):
        db.new_session()


async def test_get_session_requires_init(uninitialized_db) -> None:
    with pytest.raises(RuntimeError, match="init_engine"):
        await anext(db.get_session())

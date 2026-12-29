"""Database engine, session factory, and initialization."""
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .models import Base
from .paths import database_path

_engine: Engine | None = None
_SessionFactory: sessionmaker | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_engine(f"sqlite:///{database_path()}", future=True)

        @event.listens_for(_engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record):  # pragma: no cover
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return _engine


def get_session_factory() -> sessionmaker:
    global _SessionFactory
    if _SessionFactory is None:
        # expire_on_commit=False keeps attributes usable after the session closes,
        # so repository functions can hand detached objects to the Qt UI.
        _SessionFactory = sessionmaker(bind=get_engine(), expire_on_commit=False, future=True)
    return _SessionFactory


def init_db() -> None:
    """Create all tables if they don't exist, then apply small in-place column
    migrations. Safe to call on every startup."""
    engine = get_engine()
    Base.metadata.create_all(engine)
    _migrate(engine)


def _migrate(engine: Engine) -> None:
    """Add the columns that create_all can't add to a table from an older version."""
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            existing = {row[1] for row in conn.execute(text(f'PRAGMA table_info("{table.name}")'))}
            for column in table.columns:
                if column.name in existing:
                    continue
                sql = (f'ALTER TABLE "{table.name}" ADD COLUMN {column.name} '
                       f"{column.type.compile(engine.dialect)}")
                default = column.default.arg if column.default is not None else None
                if isinstance(default, (bool, int, float)):
                    sql += f" NOT NULL DEFAULT {int(default) if isinstance(default, bool) else default}"
                elif isinstance(default, str):
                    sql += " NOT NULL DEFAULT '" + default.replace("'", "''") + "'"
                conn.execute(text(sql))


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional session: commit on success, roll back on error, always close."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()

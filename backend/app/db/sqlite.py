"""SQLite engine settings shared by every database the app opens."""

from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine

# How long a connection waits for another connection's write lock before
# failing with "database is locked".
BUSY_TIMEOUT_SECONDS = 15


def create_sqlite_engine(path: str | Path) -> Engine:
    """Create an engine with write-ahead logging and a busy timeout.

    A generation thread writes its progress to the metadata database, and
    its results to a workspace database, while API requests read them. With
    write-ahead logging those readers no longer wait on the writer. WAL keeps
    -wal and -shm files beside the database; code that deletes a database
    removes them too.
    """
    engine = create_engine(
        f"sqlite:///{path}", echo=False, connect_args={"timeout": BUSY_TIMEOUT_SECONDS},
    )

    @event.listens_for(engine, "connect")
    def _configure(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        # Safe with WAL: a crash can lose the last commit, never corrupt.
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()

    return engine

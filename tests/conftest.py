import tempfile

import pgserver
import psycopg
import pytest

from tests.harness import Harness


@pytest.fixture(scope="session")
def pg_dsn():
    pgdir = tempfile.mkdtemp(prefix="lunapg-session-")
    server = pgserver.get_server(pgdir, cleanup_mode="delete")
    dsn = server.get_uri()
    yield dsn
    try:
        server.cleanup()
    except Exception:
        pass


@pytest.fixture
async def h(pg_dsn):
    harness = Harness()
    await harness.start(dsn=pg_dsn, reset=True)
    try:
        yield harness
    finally:
        await harness.stop()

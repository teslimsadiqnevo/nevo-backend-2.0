import asyncio
import time
from typing import Any
from uuid import uuid4

import asyncpg  # type: ignore[import-untyped]
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from nevo.core.config import get_settings

TRANSACTION_POOLER_PORT = 6543
"""Supabase serves transaction-mode pooling here and session mode on 5432.

A direct Postgres - Render's, or a local one - is neither: it listens on
5432, every connection is ours for its lifetime, and the prepared-statement
cache is worth having. Both helpers below return False for it, which is why
moving the database needs no change here beyond the connection string.
"""
SESSION_POOLER_PORT = 5432

#: How long to wait for a connection to be established.
CONNECT_TIMEOUT_SECONDS = 10

#: How long to wait for a statement, and for a pooler that accepts a
#: connection and then stalls before giving it a backend.
COMMAND_TIMEOUT_SECONDS = 30

#: How long a new connection waits out a database that is starting up. Its
#: restart on 29 December 2026 took under three seconds.
RESTART_WAIT_SECONDS = 6
RESTART_RETRY_SECONDS = 0.5


async def connect_through_a_restart(*args: Any, **kwargs: Any) -> asyncpg.Connection:
    """Connect, waiting a moment for a Postgres that says it is starting up.

    Only that answer is waited on. A wrong password or an unknown host fails
    at once.
    """

    give_up_at = time.monotonic() + RESTART_WAIT_SECONDS
    while True:
        try:
            return await asyncpg.connect(*args, **kwargs)
        except asyncpg.CannotConnectNowError:
            if time.monotonic() >= give_up_at:
                raise
            await asyncio.sleep(RESTART_RETRY_SECONDS)


def statement_cache_size(database_url: str) -> int:
    """How many prepared statements asyncpg may cache on a connection.

    Zero through a transaction-mode pooler, where each query may land on a
    different backend and a cached statement collides with one another
    logical connection already prepared. Otherwise the connection is ours for
    its lifetime and caching is worth having: without it every query is parsed
    and planned again, which measured at roughly 40% of query time against a
    remote database.
    """
    return 0 if _is_transaction_pooler(database_url) else 256


def _is_transaction_pooler(database_url: str) -> bool:
    """Whether each query may land on a different backend connection.

    Only true for the transaction-mode pooler. Getting this wrong in one
    direction breaks prepared statements; in the other it throws away the
    statement cache for nothing.
    """
    return make_url(database_url).port == TRANSACTION_POOLER_PORT


def _is_supabase_session_pooler(database_url: str) -> bool:
    """Supabase's session pooler, which has a project-wide client limit.

    Only Supabase. A direct Postgres - Render's, or a local one - is not a
    shared pooler and does not need the pool clamped to two, so this returns
    False there and the configured pool size applies. That is the behaviour
    wanted on both sides of the move, and the reason this checks the host
    rather than only the port: 5432 is the ordinary Postgres port everywhere
    else.
    """
    url = make_url(database_url)
    return bool(
        url.host and url.host.endswith(".pooler.supabase.com") and url.port == SESSION_POOLER_PORT
    )


def create_engine(database_url: str) -> AsyncEngine:
    """Engine tuned for a database that is a network hop away.

    Against a remote database every avoidable round trip is real latency on
    every request, so the defaults here trade a little safety margin for not
    paying that repeatedly.
    """
    settings = get_settings()
    session_pooler = _is_supabase_session_pooler(database_url)
    connect_args = {
        "statement_cache_size": statement_cache_size(database_url),
        # Two different waits, and only the second one bounds the failure
        # seen on 8 November.
        #
        # The pooler answered ECHECKOUTTIMEOUT after its own 60-second wait
        # for a backend, so every database request hung for 61 seconds
        # before failing, held a worker for a full minute to learn nothing,
        # and enough piled up that routes touching no database went slow
        # too. A connect timeout does not help: Supavisor accepts the
        # connection and authenticates it, then stalls waiting for a
        # backend, so the driver considers itself connected. Measured - a
        # 20-second connect timeout still took 62 seconds to fail, while an
        # 8-second command timeout failed in 12.
        #
        # So the connect timeout is here for an unreachable host, and the
        # command timeout is what bounds a pooler that accepts and stalls.
        # Thirty seconds rather than ten because the background sweeps share
        # this engine and a retention or billing pass over a large table is
        # legitimately slow; it halves the worst case without inventing a
        # deadline for honest work.
        #
        # Neither makes a struggling pooler work. They are the difference
        # between requests that fail and a service that stops answering.
        "timeout": CONNECT_TIMEOUT_SECONDS,
        "command_timeout": COMMAND_TIMEOUT_SECONDS,
        "async_creator_fn": connect_through_a_restart,
    }
    if _is_transaction_pooler(database_url):
        # Reuse client connections without reusing another transaction's prepared statements.
        connect_args.update(
            prepared_statement_cache_size=0,
            prepared_statement_name_func=lambda: f"__nevo_{uuid4().hex}__",
        )
    return create_async_engine(
        database_url,
        # Every checkout is checked, whichever Postgres it is. Render's own was
        # left out from 20 November, when a round trip was ~185ms from the US
        # and nothing had been seen to close a connection. From Dublin it is
        # ~21ms, and on 29 December 2026 the database ran out of memory: a
        # process was killed, Postgres restarted, and every pooled connection
        # died with it. The next requests, sign-ins among them, were each
        # handed a dead one and failed with a 500 (S210).
        pool_pre_ping=True,
        # Under Supabase's idle window for a pooler. For a direct Postgres it
        # returns the memory a long-lived session has gathered to a database
        # that has little of it.
        pool_recycle=280 if session_pooler or _is_transaction_pooler(database_url) else 600,
        # Connections are expensive to establish here - the handshake costs
        # far more than a query - so hold a few open rather than reopening.
        # The Supabase session pooler has a 15-client project limit. Multiple
        # services share it, so never let one process reserve most of it.
        #
        # Against a direct Postgres there is no shared pooler and the clamp
        # does not apply, so the configured size is used. Mind the server's
        # own max_connections instead: this process can hold pool_size +
        # max_overflow, and the web service runs more than one worker.
        pool_size=min(settings.database_pool_size, 2)
        if session_pooler
        else settings.database_pool_size,
        max_overflow=min(settings.database_max_overflow, 1)
        if session_pooler
        else settings.database_max_overflow,
        pool_timeout=10,
        connect_args=connect_args,
    )


def create_session_factory(
    engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(
        bind=engine,
        expire_on_commit=False,
        autoflush=False,
    )

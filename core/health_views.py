import asyncio

import psycopg
from django.db import DatabaseError, connection
from django.http import HttpResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe


POSTGRES_PROBE_TIMEOUT = 3


async def _check_postgresql(params):
    async with asyncio.timeout(POSTGRES_PROBE_TIMEOUT):
        async with await psycopg.AsyncConnection.connect(autocommit=True, **params) as database:
            query = asyncio.create_task(database.execute("SELECT 1"))
            try:
                await asyncio.shield(query)
            finally:
                if not query.done():
                    # Close this disposable connection before cancelling the query task.
                    # Otherwise Psycopg waits for PostgreSQL to acknowledge cancellation.
                    await database.close()
                    query.cancel()
                    await asyncio.gather(query, return_exceptions=True)


@require_safe
@never_cache
def healthz(request):
    return HttpResponse("ok", content_type="text/plain")


@require_safe
@never_cache
def readyz(request):
    try:
        if connection.vendor == "postgresql":
            # Reuse Django's connection parameters, including the database used in tests.
            params = connection.get_connection_params()
            params.pop("cursor_factory", None)
            params["options"] = f"{params.get('options', '')} -c statement_timeout=2000".strip()
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                runner.run(_check_postgresql(params))
        else:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
    except (DatabaseError, psycopg.Error, TimeoutError):
        return HttpResponse("unavailable", status=503, content_type="text/plain")

    return HttpResponse("ready", content_type="text/plain")

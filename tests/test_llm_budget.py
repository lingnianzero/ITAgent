import asyncio

import pytest

from it_helpdesk.contracts import DomainError
from it_helpdesk.llm import CallBudget, smoke


async def test_missing_credentials_stay_pending(settings):
    assert (await smoke(settings))["status"] == "pending"


async def test_parallel_reservations_never_exceed_budget():
    class Model:
        async def ainvoke(self, messages):
            await asyncio.sleep(0)
            return "ok"

    budget = CallBudget(limit=2)
    result = await asyncio.gather(*(budget.call(Model(), []) for _ in range(5)), return_exceptions=True)
    assert result.count("ok") == 2
    assert sum(isinstance(r, DomainError) for r in result) == 3
    assert budget.used == 2


async def test_model_backoff_releases_inflight_slot():
    class RateLimited(Exception):
        status_code = 429

    class Model:
        async def ainvoke(self, messages):
            raise RateLimited()

    budget = CallBudget(limit=3, concurrency=1)
    task = asyncio.create_task(budget.call(Model(), [], retries=1))
    # Yield until the first attempt has completed, with a bounded wait.
    async with asyncio.timeout(2):
        while not budget.events:
            await asyncio.sleep(0)
    assert not budget.semaphore.locked()
    with pytest.raises(RateLimited):
        await task
    assert budget.used == 2


async def test_auth_error_is_not_retried():
    class Unauthorized(Exception):
        status_code = 401

    class Model:
        async def ainvoke(self, messages):
            raise Unauthorized()

    budget = CallBudget(limit=5)
    with pytest.raises(Unauthorized):
        await budget.call(Model(), [], retries=2)
    assert budget.used == 1


async def test_cancellation_propagates_and_releases_capacity():
    entered = asyncio.Event()

    class Model:
        async def ainvoke(self, messages):
            entered.set()
            await asyncio.Event().wait()

    budget = CallBudget(concurrency=1)
    task = asyncio.create_task(budget.call(Model(), []))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not budget.semaphore.locked()

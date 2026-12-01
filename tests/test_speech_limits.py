"""在 Redis 协议/Lua 实现上验证跨实例票据及限额，不接真实业务 Redis。"""
from __future__ import annotations

import asyncio
import uuid

import fakeredis.aioredis
import pytest

from app.infrastructure.speech_limits import RedisSpeechLimits, SpeechError, new_ticket


ORIGIN = "http://127.0.0.1:5178"


@pytest.fixture
async def redis_client():
    client = fakeredis.aioredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    yield client
    await client.aclose()


def limits(client, **kwargs):
    return RedisSpeechLimits(client, prefix="test:{speech}:" + uuid.uuid4().hex + ":", **kwargs)


def ticket(buyer="test-buyer"):
    return new_ticket(buyer, ORIGIN, session_id=None, draft_id="test-draft")


async def test_ticket_can_be_consumed_once_across_two_instances(redis_client):
    first = limits(redis_client)
    second = RedisSpeechLimits(redis_client, prefix=first.prefix)
    expected = ticket()
    raw = await first.issue(expected)
    results = await asyncio.gather(first.consume(raw), second.consume(raw), return_exceptions=True)
    assert sum(item == expected for item in results) == 1
    assert sum(isinstance(item, SpeechError) and item.code == "AUTH_REQUIRED" for item in results) == 1
    keys = await redis_client.keys(first.prefix + "*")
    assert all(raw not in key for key in keys)
    for key in keys:
        if await redis_client.type(key) == "string":
            assert raw not in str(await redis_client.get(key))


async def test_ticket_expiry_and_new_ticket_revocation(redis_client):
    store = limits(redis_client, ticket_ttl=.05)
    old = await store.issue(ticket())
    fresh_ticket = ticket()
    fresh = await store.issue(fresh_ticket)
    with pytest.raises(SpeechError):
        await store.consume(old)
    assert await store.consume(fresh) == fresh_ticket
    expired = await store.issue(ticket())
    await asyncio.sleep(.06)
    with pytest.raises(SpeechError):
        await store.consume(expired)


async def test_global_and_buyer_concurrency_are_atomic(redis_client):
    first = limits(redis_client, max_concurrent=1)
    second = RedisSpeechLimits(redis_client, prefix=first.prefix, max_concurrent=1)
    results = await asyncio.gather(first.acquire(ticket("first"), 120, 150),
        second.acquire(ticket("second"), 120, 150), return_exceptions=True)
    leases = [item for item in results if not isinstance(item, Exception)]
    assert len(leases) == 1
    assert any(isinstance(item, SpeechError) and item.code == "ASR_BUSY" for item in results)
    await first.release(leases[0], 0)
    first.max_concurrent = second.max_concurrent = 4
    same_buyer = await asyncio.gather(first.acquire(ticket("same"), 120, 150),
        second.acquire(ticket("same"), 120, 150), return_exceptions=True)
    assert sum(not isinstance(item, Exception) for item in same_buyer) == 1


async def test_reservation_refund_is_idempotent_and_remaining_budget_can_be_partial(redis_client):
    store = limits(redis_client, daily_seconds=5)
    first = await store.acquire(ticket(), 5, 150)
    await asyncio.gather(store.release(first, 64001), store.release(first, 64001))
    second = await store.acquire(ticket(), 5, 150)
    assert second.seconds == 2
    await store.release(second, 64000)
    with pytest.raises(SpeechError) as info:
        await store.acquire(ticket(), 5, 150)
    assert info.value.code == "QUOTA_EXCEEDED"


async def test_midnight_release_does_not_refund_todays_usage(redis_client):
    clock = [1793980799.0]  # 固定测试时钟；显式向下一天推进，不修改 Redis 系统时钟。
    store = limits(redis_client, daily_seconds=10, clock=lambda: clock[0])
    old = await store.acquire(ticket(), 5, 150)
    # 模拟旧连接已结束，延迟结算；跨日期不能影响新的当天额度。
    await redis_client.delete(store._keys(old)[1])
    await redis_client.zrem(store._keys(old)[0], old.recording_id)
    clock[0] += 86400
    fresh = await store.acquire(ticket(), 10, 150)
    assert fresh.day != old.day
    await store.release(old, 32000)
    assert int(await redis_client.get(store._keys(fresh)[2])) == 10
    assert await redis_client.get(store._keys(fresh)[1]) == fresh.recording_id


async def test_lost_lease_cannot_renew_or_delete_a_new_buyer_lease(redis_client):
    store = limits(redis_client, daily_seconds=600)
    old = await store.acquire(ticket(), 120, 150)
    keys = store._keys(old)
    await redis_client.delete(keys[1])
    await redis_client.zrem(keys[0], old.recording_id)
    fresh = await store.acquire(ticket(), 120, 150)
    with pytest.raises(SpeechError):
        await store.renew(old)
    await store.release(old, 32000)
    assert await redis_client.get(keys[1]) == fresh.recording_id
    await store.renew(fresh)
    assert await redis_client.pttl(keys[1]) > 0


async def test_hard_deadline_prevents_indefinite_heartbeat(redis_client):
    clock = [1000000.0]
    store = limits(redis_client, clock=lambda: clock[0])
    lease = await store.acquire(ticket(), 120, 150)
    clock[0] += 151
    with pytest.raises(SpeechError):
        await store.renew(lease)


async def test_unavailable_redis_never_grants_tickets_or_resources(redis_client):
    store = limits(redis_client)
    redis_client.connection_pool.connection_kwargs["server"].connected = False
    assert not await store.ready()
    with pytest.raises(SpeechError) as info:
        await store.issue(ticket())
    assert info.value.code == "QUOTA_UNAVAILABLE"

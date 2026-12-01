"""语音短票据与资源租约：严格模式使用 Redis 原子操作，不静默放行。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import secrets
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo


MESSAGES = {
    "ASR_DISABLED": "语音输入尚未启用",
    "ASR_NOT_READY": "本地语音服务尚未就绪，请稍后重试",
    "ASR_BUSY": "语音服务正在使用中，请稍后重试",
    "AUTH_REQUIRED": "语音授权已失效，请重新开始",
    "ORIGIN_DENIED": "当前页面不能使用语音服务",
    "QUOTA_EXCEEDED": "今日语音使用时长已达上限",
    "QUOTA_UNAVAILABLE": "语音额度服务暂不可用，请稍后重试",
    "AUDIO_INVALID": "音频格式或数据大小不符合要求",
    "AUDIO_LIMIT": "本次录音已达到时长上限，请保留文字后继续",
    "AUDIO_IDLE": "录音连接已暂停，请重新开始",
    "PROTOCOL_INVALID": "语音连接异常，请重新开始",
    "FINALIZE_TIMEOUT": "最后一句整理超时，可保留已识别的文字",
    "ASR_UNAVAILABLE": "本地语音服务连接中断，可保留已识别的文字",
}


class SpeechError(Exception):
    def __init__(self, code: str, status: int = 503):
        self.code = code if code in MESSAGES else "ASR_UNAVAILABLE"
        self.status = status
        super().__init__(MESSAGES[self.code])


@dataclass(frozen=True)
class SpeechTicket:
    recording_id: str
    buyer_id: str
    origin: str
    session_id: str | None = None
    draft_id: str | None = None


@dataclass(frozen=True)
class SpeechLease:
    recording_id: str
    buyer_id: str
    day: str
    seconds: int
    deadline: float


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _day(now: float) -> str:
    return datetime.fromtimestamp(now, ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")


class MemorySpeechLimits:
    """仅供 loopback demo 的单进程限额；不能用于严格身份模式。"""

    scope = "process-local-demo"

    def __init__(self, *, daily_seconds: int = 600, max_concurrent: int = 1,
                 ticket_ttl: float = 30, clock=time.time):
        self.daily_seconds, self.max_concurrent = daily_seconds, max_concurrent
        self.ticket_ttl, self.clock = ticket_ttl, clock
        self._tickets: dict[str, tuple[float, SpeechTicket]] = {}
        self._leases: dict[str, SpeechLease] = {}
        self._usage: dict[tuple[str, str], int] = {}
        self._lock = asyncio.Lock()

    def _prune(self, now: float) -> None:
        self._tickets = {key: item for key, item in self._tickets.items() if item[0] > now}
        # 崩溃的会话按完整预占计时，宁可少发额度，不漏计资源使用。
        self._leases = {key: lease for key, lease in self._leases.items() if lease.deadline > now}
        today = _day(now)
        self._usage = {key: used for key, used in self._usage.items() if key[1] == today}

    async def ready(self) -> bool:
        return True

    async def issue(self, ticket: SpeechTicket) -> str:
        async with self._lock:
            now = self.clock()
            self._prune(now)
            # 每个买家只保留最新票据，避免连续点击造成积累。
            self._tickets = {key: item for key, item in self._tickets.items()
                             if item[1].buyer_id != ticket.buyer_id}
            if len(self._tickets) >= 512 or len(self._usage) >= 2048:
                raise SpeechError("ASR_BUSY", 429)
            token = secrets.token_urlsafe(32)
            self._tickets[_hash(token)] = (now + self.ticket_ttl, ticket)
            return token

    async def consume(self, token: str) -> SpeechTicket:
        async with self._lock:
            self._prune(self.clock())
            item = self._tickets.pop(_hash(token), None)
            if item is None:
                raise SpeechError("AUTH_REQUIRED", 401)
            return item[1]

    async def acquire(self, ticket: SpeechTicket, max_seconds: int, lifetime: float) -> SpeechLease:
        async with self._lock:
            now = self.clock()
            self._prune(now)
            if len(self._leases) >= self.max_concurrent or any(
                item.buyer_id == ticket.buyer_id for item in self._leases.values()
            ):
                raise SpeechError("ASR_BUSY", 429)
            day = _day(now)
            key = (ticket.buyer_id, day)
            seconds = min(max_seconds, self.daily_seconds - self._usage.get(key, 0))
            if seconds <= 0:
                raise SpeechError("QUOTA_EXCEEDED", 429)
            self._usage[key] = self._usage.get(key, 0) + seconds
            lease = SpeechLease(ticket.recording_id, ticket.buyer_id, day, seconds, now + lifetime)
            self._leases[lease.recording_id] = lease
            return lease

    async def renew(self, lease: SpeechLease) -> None:
        if self._leases.get(lease.recording_id) != lease or self.clock() >= lease.deadline:
            raise SpeechError("ASR_UNAVAILABLE")

    async def release(self, lease: SpeechLease, audio_bytes: int) -> None:
        async with self._lock:
            if self._leases.pop(lease.recording_id, None) is None:
                return
            key = (lease.buyer_id, lease.day)
            refund = max(0, lease.seconds - math.ceil(audio_bytes / 32000))
            self._usage[key] = max(0, self._usage.get(key, lease.seconds) - refund)


_ISSUE = """
redis.call('ZREMRANGEBYSCORE', KEYS[3], '-inf', ARGV[1])
local old = redis.call('GET', KEYS[2])
if old then
  redis.call('DEL', ARGV[5] .. old)
  redis.call('ZREM', KEYS[3], old)
end
if redis.call('ZCARD', KEYS[3]) >= 512 then return 0 end
redis.call('SET', KEYS[1], ARGV[3], 'PX', ARGV[2])
redis.call('SET', KEYS[2], ARGV[4], 'PX', ARGV[2])
redis.call('ZADD', KEYS[3], tonumber(ARGV[1]) + tonumber(ARGV[2]), ARGV[4])
redis.call('PEXPIRE', KEYS[3], tonumber(ARGV[2]) * 2)
return 1
"""

_CONSUME = """
local data = redis.call('GET', KEYS[1])
redis.call('DEL', KEYS[1])
redis.call('ZREM', KEYS[2], ARGV[1])
return data
"""

_ACQUIRE = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1])
if redis.call('EXISTS', KEYS[2]) == 1 or redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[5]) then
  return -1
end
local used = tonumber(redis.call('GET', KEYS[3]) or '0')
local granted = math.min(tonumber(ARGV[3]), tonumber(ARGV[4]) - used)
if granted <= 0 then return -2 end
redis.call('SET', KEYS[3], used + granted, 'EX', 172800)
redis.call('SET', KEYS[2], ARGV[2], 'PX', ARGV[6])
redis.call('ZADD', KEYS[1], tonumber(ARGV[1]) + tonumber(ARGV[6]), ARGV[2])
redis.call('PEXPIRE', KEYS[1], ARGV[7])
redis.call('SET', KEYS[4], granted, 'PX', ARGV[7])
return granted
"""

_RENEW = """
if redis.call('GET', KEYS[2]) ~= ARGV[1] or redis.call('EXISTS', KEYS[3]) == 0 then return 0 end
redis.call('PEXPIRE', KEYS[2], ARGV[3])
redis.call('ZADD', KEYS[1], tonumber(ARGV[2]) + tonumber(ARGV[3]), ARGV[1])
return 1
"""

_RELEASE = """
local reserved = redis.call('GET', KEYS[4])
if not reserved then return 0 end
redis.call('DEL', KEYS[4])
redis.call('ZREM', KEYS[1], ARGV[1])
if redis.call('GET', KEYS[2]) == ARGV[1] then redis.call('DEL', KEYS[2]) end
local used = tonumber(redis.call('GET', KEYS[3]) or reserved)
local refund = math.max(0, tonumber(reserved) - tonumber(ARGV[2]))
redis.call('SET', KEYS[3], math.max(0, used - refund), 'EX', 172800)
return 1
"""


class RedisSpeechLimits:
    scope = "redis-shared"

    def __init__(self, client: Any, *, daily_seconds: int = 600, max_concurrent: int = 1,
                 ticket_ttl: float = 30, prefix: str = "globex:{speech}:", clock=time.time):
        self.client, self.prefix, self.clock = client, prefix, clock
        self.daily_seconds, self.max_concurrent, self.ticket_ttl = daily_seconds, max_concurrent, ticket_ttl

    async def _eval(self, script: str, keys: list[str], *args: Any) -> Any:
        try:
            return await asyncio.wait_for(self.client.eval(script, len(keys), *keys, *args), 2)
        except Exception as error:
            raise SpeechError("QUOTA_UNAVAILABLE") from error

    async def ready(self) -> bool:
        try:
            return bool(await asyncio.wait_for(self.client.ping(), 1))
        except Exception:
            return False

    async def issue(self, ticket: SpeechTicket) -> str:
        token = secrets.token_urlsafe(32)
        digest = _hash(token)
        ok = await self._eval(_ISSUE, [self.prefix + "ticket:" + digest,
            self.prefix + "pending:" + _hash(ticket.buyer_id), self.prefix + "tickets"],
            int(self.clock() * 1000), int(self.ticket_ttl * 1000), json.dumps(asdict(ticket)),
            digest, self.prefix + "ticket:")
        if not ok:
            raise SpeechError("ASR_BUSY", 429)
        return token

    async def consume(self, token: str) -> SpeechTicket:
        digest = _hash(token)
        raw = await self._eval(_CONSUME, [self.prefix + "ticket:" + digest, self.prefix + "tickets"], digest)
        if not raw:
            raise SpeechError("AUTH_REQUIRED", 401)
        try:
            return SpeechTicket(**json.loads(raw))
        except (ValueError, TypeError) as error:
            raise SpeechError("AUTH_REQUIRED", 401) from error

    def _keys(self, lease: SpeechLease) -> list[str]:
        return [self.prefix + "active", self.prefix + "buyer:" + _hash(lease.buyer_id),
                self.prefix + "daily:" + lease.day + ":" + _hash(lease.buyer_id),
                self.prefix + "lease:" + lease.recording_id]

    async def acquire(self, ticket: SpeechTicket, max_seconds: int, lifetime: float) -> SpeechLease:
        now = self.clock()
        lease = SpeechLease(ticket.recording_id, ticket.buyer_id, _day(now), max_seconds, now + lifetime)
        result = int(await self._eval(_ACQUIRE, self._keys(lease), int(now * 1000), lease.recording_id,
            max_seconds, self.daily_seconds, self.max_concurrent, 30000, int((lifetime + 60) * 1000)))
        if result < 0:
            raise SpeechError("ASR_BUSY" if result == -1 else "QUOTA_EXCEEDED", 429)
        return SpeechLease(lease.recording_id, lease.buyer_id, lease.day, result, lease.deadline)

    async def renew(self, lease: SpeechLease) -> None:
        now = self.clock()
        remaining = int(min(30, lease.deadline - now) * 1000)
        keys = self._keys(lease)
        if remaining <= 0 or not await self._eval(_RENEW, [keys[0], keys[1], keys[3]],
                lease.recording_id, int(now * 1000), remaining):
            raise SpeechError("ASR_UNAVAILABLE")

    async def release(self, lease: SpeechLease, audio_bytes: int) -> None:
        await self._eval(_RELEASE, self._keys(lease), lease.recording_id, math.ceil(audio_bytes / 32000))


def new_ticket(buyer_id: str, origin: str, *, session_id: str | None, draft_id: str | None) -> SpeechTicket:
    return SpeechTicket("speech-" + uuid.uuid4().hex, buyer_id, origin, session_id, draft_id)

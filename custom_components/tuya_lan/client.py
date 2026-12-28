"""Asyncio TCP client for a single Tuya device on the local network."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import protocol as p
from .discovery import Backoff

_LOGGER = logging.getLogger(__name__)

DEFAULT_PORT = 6668
RETRY_FIRST_WAIT = 5.0  # after a failed attempt, leave the device alone this long; doubles up to the cap
RETRY_MAX_WAIT = 300.0
_RESPONSE_FOR = {
    p.HEART_BEAT: p.HEART_BEAT,
    p.CONTROL: p.CONTROL,
    p.CONTROL_NEW: p.CONTROL_NEW,
    p.DP_QUERY: p.DP_QUERY,
    p.DP_QUERY_NEW: p.DP_QUERY_NEW,
}


async def read_raw_frame(reader: asyncio.StreamReader) -> tuple[bytes, bytes]:
    """Read one frame (v3.3/3.4 or v3.5) from a stream as (header, everything after it)."""
    first = await reader.readexactly(4)
    header = first + await reader.readexactly(p.header_len(first) - 4)
    _, _, length = p.parse_header(header)
    return header, await reader.readexactly(length)


class TuyaBackingOff(p.TuyaConnectionError):
    """A recent attempt failed; the device is being left alone for a while. Nothing was sent."""


class TuyaCommandRefused(p.TuyaProtocolError):
    """The device answered, but with a non-zero return code (1 is common). The connection is fine."""

    def __init__(self, cmd: int, retcode: int) -> None:
        super().__init__(f"device returned error code {retcode} for command {cmd}")
        self.cmd, self.retcode = cmd, retcode


@dataclass
class Stats:
    """What this client has done since it was created: to see whether an unused device is still polled."""

    connects: int = 0
    disconnects: int = 0
    commands: dict[int, int] = field(default_factory=dict)

    def count(self, cmd: int) -> None:
        self.commands[cmd] = self.commands.get(cmd, 0) + 1


def _negotiation_error(err: BaseException) -> BaseException:
    """Translate a failure during the v3.4 handshake into a TuyaError (others pass through)."""
    if isinstance(err, TimeoutError):
        return p.TuyaConnectionError("session key negotiation timed out")
    if isinstance(err, p.ChecksumError):
        return p.TuyaAuthError("session key negotiation failed (wrong local key?)")
    if isinstance(err, asyncio.IncompleteReadError):
        # Devices hang up on a handshake signed with the wrong key.
        return p.TuyaAuthError("device closed the connection during negotiation (wrong local key or protocol version?)")
    if isinstance(err, OSError):
        return p.TuyaConnectionError(f"connection lost during negotiation: {err}")
    return err


@dataclass
class _Session:
    """One TCP connection. Everything that belongs to it lives here, so a late failure of an old
    connection can only ever tear down that connection, never a newer one."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    last_rx: float
    tasks: list[asyncio.Task] = field(default_factory=list)
    pending: dict[int, asyncio.Future] = field(default_factory=dict)
    closed: bool = False


class TuyaLocalClient:
    """One device. Connect, request and close are serialized by one lock, retries back off, and the
    connection is either kept (``persistent``, with heartbeat and push updates) or opened per request."""

    def __init__(
        self,
        host: str,
        device_id: str,
        local_key: str,
        version: str = "3.3",
        port: int = DEFAULT_PORT,
        timeout: float = 5.0,
        heartbeat_interval: float = 10.0,
        on_status: Callable[[dict[str, Any]], None] | None = None,
        on_disconnect: Callable[[], None] | None = None,
        persistent: bool = True,
        retry_first: float = RETRY_FIRST_WAIT,
        retry_cap: float = RETRY_MAX_WAIT,
        clock: Callable[[], float] = time.monotonic,
        log_level: int = logging.DEBUG,
    ) -> None:
        self.host, self.port, self.device_id = host, port, device_id
        self.version = version
        self.timeout = timeout
        self.heartbeat_interval = heartbeat_interval
        self.persistent = persistent
        self.on_status = on_status
        self.on_disconnect = on_disconnect
        self.log_level = log_level
        self.stats = Stats()
        self._codec = p.Codec(local_key, version)
        self._clock = clock
        self._retry = Backoff(retry_first, 2.0, retry_cap)
        self._session: _Session | None = None
        self._lock = asyncio.Lock()  # serializes connect, request and close
        self._waiting = 0  # operations queued or running; the connection is kept while others wait
        self._seq = 0

    @property
    def connected(self) -> bool:
        return self._session is not None

    def _trace(self, arrow: str, cmd: int, seq: int, retcode: int | None = None) -> None:
        """Command, sequence and return code only: never a payload, a key or a datapoint."""
        _LOGGER.log(self.log_level, "%s %s %s cmd=%s seq=%s ret=%s", self.device_id, arrow, self.host, cmd, seq, retcode)

    # -- lifecycle -------------------------------------------------------

    async def connect(self) -> None:
        async with self._lock:
            await self._connect_locked()

    async def _connect_locked(self) -> None:
        if self._session is not None:
            return
        now = self._clock()
        if not self._retry.due(now):
            raise TuyaBackingOff(f"{self.device_id}: waiting before the next connection attempt")
        self._retry.failed(now)  # cleared by the first answer; a failed attempt keeps the wait
        self._codec.reset()
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout)
        except (OSError, TimeoutError) as err:
            raise p.TuyaUnreachable(f"cannot connect to {self.host}:{self.port}: {err}") from err
        session = _Session(reader, writer, self._clock())
        try:
            if self.version in p.SESSION_KEY_VERSIONS:
                await asyncio.wait_for(self._negotiate_session_key(session), self.timeout)
        except BaseException as err:
            await self._teardown(session, notify=False)
            raise _negotiation_error(err) from err
        self.stats.connects += 1
        self._session = session
        session.tasks.append(asyncio.create_task(self._read_loop(session)))
        if self.persistent:
            session.tasks.append(asyncio.create_task(self._heartbeat_loop(session)))

    async def close(self) -> None:
        """Drop the connection now (an in-flight request fails), then wait for any connect in progress."""
        if (session := self._session) is not None:
            await self._teardown(session, notify=False)
        async with self._lock:
            if (session := self._session) is not None:
                await self._teardown(session, notify=False)

    async def _teardown(self, session: _Session, notify: bool, err: Exception | None = None) -> None:
        """Close one connection. Safe to call twice, and a no-op for a connection already replaced."""
        if session.closed:
            return
        session.closed = True
        was_current = session is self._session
        if was_current:
            self._session = None
        await self._close_transport(session)
        failure = err or p.TuyaConnectionError("connection closed")
        for fut in session.pending.values():
            if not fut.done():
                fut.set_exception(failure)
        session.pending.clear()
        if notify and was_current:
            self._retry.failed(self._clock())
            self.stats.disconnects += 1
            if self.on_disconnect:
                self.on_disconnect()

    @staticmethod
    async def _close_transport(session: _Session) -> None:
        current = asyncio.current_task()
        for task in session.tasks:
            if task is not current:
                task.cancel()
        session.writer.close()
        try:
            await session.writer.wait_closed()
        except (OSError, asyncio.CancelledError):
            pass

    # -- wire ------------------------------------------------------------

    def _next_seq(self) -> int:
        self._seq = (self._seq + 1) & 0xFFFFFFFF
        return self._seq

    async def _read_frame(self, session: _Session) -> tuple[p.Frame, bytes]:
        header, rest = await read_raw_frame(session.reader)
        frame = self._codec.parse(header, rest)
        session.last_rx = self._clock()
        return frame, self._codec.decode(frame.payload, frame.cmd)

    def _write(self, session: _Session, cmd: int, data: bytes = b"") -> None:
        seq = self._next_seq()
        self._trace("->", cmd, seq)
        session.writer.write(self._codec.encode(cmd, seq, data))

    async def _negotiate_session_key(self, session: _Session) -> None:
        local_nonce = os.urandom(16)
        self._write(session, p.SESS_KEY_NEG_START, self._codec.negotiation_start(local_nonce))
        frame, plain = await self._read_frame(session)
        self._trace("<-", frame.cmd, frame.seq, frame.retcode)
        if frame.cmd != p.SESS_KEY_NEG_RESP:
            raise p.TuyaProtocolError(f"unexpected command {frame.cmd} during negotiation")
        finish = self._codec.negotiation_finish(local_nonce, plain)
        # The finish frame is still protected with the local key; the session key applies after it.
        session_key, self._codec.session_key = self._codec.session_key, None
        self._write(session, p.SESS_KEY_NEG_FINISH, finish)
        self._codec.session_key = session_key
        await session.writer.drain()

    async def _read_loop(self, session: _Session) -> None:
        try:
            while True:
                frame, plain = await self._read_frame(session)
                self._dispatch(session, frame, plain)
        except asyncio.CancelledError:
            raise
        except (OSError, asyncio.IncompleteReadError, p.TuyaError) as err:
            _LOGGER.debug("connection to %s lost: %s", self.device_id, type(err).__name__)
            await self._teardown(session, notify=True, err=p.TuyaConnectionError(type(err).__name__))

    def _dispatch(self, session: _Session, frame: p.Frame, plain: bytes) -> None:
        self._trace("<-", frame.cmd, frame.seq, frame.retcode)
        if frame.cmd == p.STATUS:
            self._handle_status(plain)
            return
        fut = session.pending.pop(frame.cmd, None)
        if fut is None or fut.done():
            return
        try:
            if frame.retcode:
                raise TuyaCommandRefused(frame.cmd, frame.retcode)
            fut.set_result(p.parse_json(plain))
        except p.TuyaProtocolError as err:
            fut.set_exception(err)

    def _handle_status(self, plain: bytes) -> None:
        try:
            dps = p.extract_dps(p.parse_json(plain))
        except p.TuyaProtocolError:
            _LOGGER.debug("ignoring a status push that could not be read")
            return
        if dps and self.on_status:
            self.on_status(dps)

    async def _heartbeat_loop(self, session: _Session) -> None:
        """Keep an idle connection alive. Any frame from the device counts, so a connection that is
        polled or pushing never gets a heartbeat on top."""
        try:
            while True:
                wait = self.heartbeat_interval - (self._clock() - session.last_rx)
                if wait > 0:
                    await asyncio.sleep(wait)
                    continue
                try:
                    await self._request(p.HEART_BEAT, only=session)
                except TuyaCommandRefused:
                    pass  # it answered: it is alive
        except asyncio.CancelledError:
            raise
        except p.TuyaError as err:
            await self._teardown(session, notify=True, err=err)

    async def _request(self, cmd: int, data: bytes = b"", only: _Session | None = None) -> dict[str, Any] | None:
        """Send one command and wait for its answer. Connects first if needed (not for ``only``: a
        heartbeat belongs to one connection and must not open another)."""
        self._waiting += 1
        try:
            async with self._lock:
                if only is not None and self._session is not only:
                    raise p.TuyaConnectionError("connection changed")
                await self._connect_locked()
                session = self._session
                if session is None:  # closed between connecting and here: report it, never assert
                    raise p.TuyaConnectionError("not connected")
                try:
                    return await self._exchange(session, cmd, data, notify=only is not None)
                finally:
                    if not self.persistent and self._waiting <= 1:
                        await self._teardown(session, notify=False)
        finally:
            self._waiting -= 1

    async def _exchange(self, session: _Session, cmd: int, data: bytes, notify: bool) -> dict[str, Any] | None:
        key = _RESPONSE_FOR[cmd]
        fut = asyncio.get_running_loop().create_future()
        session.pending[key] = fut
        self.stats.count(cmd)
        try:
            self._write(session, cmd, data)
            await asyncio.wait_for(session.writer.drain(), self.timeout)
            result = await asyncio.wait_for(fut, self.timeout)
        except TimeoutError as err:
            session.pending.pop(key, None)
            self._retry.failed(self._clock())
            await self._teardown(session, notify=notify, err=p.TuyaConnectionError("timed out"))
            raise p.TuyaConnectionError(f"{self.device_id} did not answer command {cmd}") from err
        except OSError as err:
            self._retry.failed(self._clock())
            await self._teardown(session, notify=notify)
            raise p.TuyaConnectionError(type(err).__name__) from err
        self._retry.reset()
        return result

    # -- public API ------------------------------------------------------

    def _query_payload(self) -> bytes:
        body = {"gwId": self.device_id, "devId": self.device_id, "uid": self.device_id, "t": str(int(time.time()))}
        return json.dumps(body, separators=(",", ":")).encode()

    async def heartbeat(self) -> None:
        await self._request(p.HEART_BEAT)

    async def status(self) -> dict[str, Any]:
        """Query all datapoints."""
        if self.version == "3.5":
            # What TinyTuya sends for v3.5: an empty object.
            return p.extract_dps(await self._request(p.DP_QUERY_NEW, b"{}"))
        cmd = p.DP_QUERY_NEW if self.version == "3.4" else p.DP_QUERY
        return p.extract_dps(await self._request(cmd, self._query_payload()))

    async def set_dps(self, dps: dict[str, Any]) -> None:
        """Write one or more datapoints, keys are DP ids."""
        t = int(time.time())
        if self.version in p.SESSION_KEY_VERSIONS:
            body: dict[str, Any] = {"protocol": 5, "t": t, "data": {"dps": dps}}
            cmd = p.CONTROL_NEW
        else:
            body = {"devId": self.device_id, "uid": self.device_id, "t": str(t), "dps": dps}
            cmd = p.CONTROL
        await self._request(cmd, json.dumps(body, separators=(",", ":")).encode())

"""Asyncio TCP client for a single Tuya device on the local network."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import Callable
from typing import Any

from . import protocol as p

_LOGGER = logging.getLogger(__name__)

DEFAULT_PORT = 6668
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


class TuyaLocalClient:
    """Keeps one TCP connection to a device, with heartbeat and push updates."""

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
    ) -> None:
        self.host, self.port, self.device_id = host, port, device_id
        self.version = version
        self.timeout = timeout
        self.heartbeat_interval = heartbeat_interval
        self.on_status = on_status
        self.on_disconnect = on_disconnect
        self._codec = p.Codec(local_key, version)
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._tasks: list[asyncio.Task] = []
        self._pending: dict[int, asyncio.Future] = {}
        self._lock = asyncio.Lock()
        self._seq = 0

    @property
    def connected(self) -> bool:
        return self._writer is not None

    # -- lifecycle -------------------------------------------------------

    async def connect(self) -> None:
        if self.connected:
            return
        self._codec.reset()
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), self.timeout
            )
        except (OSError, TimeoutError) as err:
            raise p.TuyaUnreachable(f"cannot connect to {self.host}:{self.port}: {err}") from err
        try:
            if self.version in p.SESSION_KEY_VERSIONS:
                await asyncio.wait_for(self._negotiate_session_key(), self.timeout)
        except BaseException as err:
            await self._teardown(notify=False)
            raise _negotiation_error(err) from err
        self._tasks = [
            asyncio.create_task(self._read_loop()),
            asyncio.create_task(self._heartbeat_loop()),
        ]

    async def close(self) -> None:
        await self._teardown(notify=False)

    async def _teardown(self, notify: bool, err: Exception | None = None) -> None:
        was_connected = self.connected
        current = asyncio.current_task()
        for task in self._tasks:
            if task is not current:
                task.cancel()
        self._tasks = []
        writer, self._writer, self._reader = self._writer, None, None
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except (OSError, asyncio.CancelledError):
                pass
        self._fail_pending(err or p.TuyaConnectionError("connection closed"))
        if notify and was_connected and self.on_disconnect:
            self.on_disconnect()

    def _fail_pending(self, err: Exception) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(err)
        self._pending.clear()

    # -- wire ------------------------------------------------------------

    def _next_seq(self) -> int:
        self._seq = (self._seq + 1) & 0xFFFFFFFF
        return self._seq

    async def _read_frame(self) -> tuple[p.Frame, bytes]:
        assert self._reader is not None
        header, rest = await read_raw_frame(self._reader)
        frame = self._codec.parse(header, rest)
        return frame, self._codec.decode(frame.payload, frame.cmd)

    def _write(self, cmd: int, data: bytes = b"") -> None:
        assert self._writer is not None
        self._writer.write(self._codec.encode(cmd, self._next_seq(), data))

    async def _negotiate_session_key(self) -> None:
        local_nonce = os.urandom(16)
        self._write(p.SESS_KEY_NEG_START, self._codec.negotiation_start(local_nonce))
        frame, plain = await self._read_frame()
        if frame.cmd != p.SESS_KEY_NEG_RESP:
            raise p.TuyaProtocolError(f"unexpected command {frame.cmd} during negotiation")
        finish = self._codec.negotiation_finish(local_nonce, plain)
        # The finish frame is still protected with the local key; the session key applies after it.
        session_key, self._codec.session_key = self._codec.session_key, None
        self._write(p.SESS_KEY_NEG_FINISH, finish)
        self._codec.session_key = session_key
        await self._writer.drain()  # type: ignore[union-attr]

    async def _read_loop(self) -> None:
        try:
            while True:
                frame, plain = await self._read_frame()
                self._dispatch(frame, plain)
        except asyncio.CancelledError:
            raise
        except (OSError, asyncio.IncompleteReadError, p.TuyaError) as err:
            _LOGGER.debug("connection to %s lost: %s", self.host, err)
            await self._teardown(notify=True, err=p.TuyaConnectionError(str(err)))

    def _dispatch(self, frame: p.Frame, plain: bytes) -> None:
        if frame.cmd == p.STATUS:
            self._handle_status(plain)
            return
        fut = self._pending.pop(frame.cmd, None)
        if fut is None or fut.done():
            _LOGGER.debug("unsolicited frame cmd=%s", frame.cmd)
            return
        try:
            if frame.retcode:
                raise p.TuyaProtocolError(f"device returned error code {frame.retcode}")
            fut.set_result(p.parse_json(plain))
        except p.TuyaProtocolError as err:
            fut.set_exception(err)

    def _handle_status(self, plain: bytes) -> None:
        try:
            dps = p.extract_dps(p.parse_json(plain))
        except p.TuyaProtocolError as err:
            _LOGGER.debug("ignoring bad status push: %s", err)
            return
        if dps and self.on_status:
            self.on_status(dps)

    async def _heartbeat_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self.heartbeat_interval)
                await self.heartbeat()
        except asyncio.CancelledError:
            raise
        except p.TuyaError as err:
            await self._teardown(notify=True, err=err)

    async def _request(self, cmd: int, data: bytes = b"") -> dict[str, Any] | None:
        if not self.connected:
            raise p.TuyaConnectionError("not connected")
        async with self._lock:
            fut = asyncio.get_running_loop().create_future()
            self._pending[_RESPONSE_FOR[cmd]] = fut
            try:
                self._write(cmd, data)
                return await asyncio.wait_for(fut, self.timeout)
            except TimeoutError as err:
                self._pending.pop(_RESPONSE_FOR[cmd], None)
                await self._teardown(notify=True, err=p.TuyaConnectionError("timed out"))
                raise p.TuyaConnectionError(f"{self.host} did not answer command {cmd}") from err
            except OSError as err:
                await self._teardown(notify=True)
                raise p.TuyaConnectionError(str(err)) from err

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

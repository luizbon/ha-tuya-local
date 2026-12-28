"""A minimal in-process Tuya device speaking v3.3 / v3.4 / v3.5 over a real localhost TCP socket."""

from __future__ import annotations

import asyncio
import json
import os
import struct

from custom_components.tuya_lan import protocol as p
from custom_components.tuya_lan.client import read_raw_frame


class FakeDevice:
    def __init__(self, local_key: str, version: str = "3.3", dps: dict | None = None) -> None:
        self.codec = p.Codec(local_key, version)
        self.version = version
        self.dps = dict(dps or {"1": False})
        self.received: list[tuple[int, dict | None]] = []
        self.silent = False  # when True, never answer (timeout tests)
        self.retcode = 0  # return code on every answer (1: the device refuses)
        self._writers: list[asyncio.StreamWriter] = []
        self._server: asyncio.Server | None = None
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for w in self._writers:
            w.close()
        self._server.close()
        await self._server.wait_closed()

    def drop_connections(self) -> None:
        for w in self._writers:
            w.close()
        self._writers.clear()

    # -- device side framing: responses carry a return code ----------------

    def _reply(self, cmd: int, seq: int, plain: bytes, retcode: int = 0) -> bytes:
        return self.codec.encode(cmd, seq, plain, retcode=retcode)

    def push(self, dps: dict) -> None:
        """Send an unsolicited status frame to all clients."""
        self.dps.update(dps)
        body = {"dps": dps} if self.version == "3.3" else {"protocol": 4, "data": {"dps": dps}}
        for w in self._writers:
            w.write(self._reply(p.STATUS, 0, json.dumps(body).encode()))

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.append(writer)
        self.codec.reset()
        local_nonce = b""
        try:
            while True:
                header, rest = await read_raw_frame(reader)
                frame = self.codec.parse(header, rest, from_device=False)
                seq, cmd = frame.seq, frame.cmd
                plain = self.codec.decode(frame.payload, cmd)
                if cmd == p.SESS_KEY_NEG_START:
                    local_nonce = plain
                    remote_nonce = os.urandom(16)
                    self._remote_nonce = remote_nonce
                    body = remote_nonce + p.hmac_sha256(self.codec.local_key, local_nonce)
                    writer.write(self._reply(p.SESS_KEY_NEG_RESP, seq, body))
                    continue
                if cmd == p.SESS_KEY_NEG_FINISH:
                    assert plain == p.hmac_sha256(self.codec.local_key, self._remote_nonce)
                    mixed = bytes(a ^ b for a, b in zip(local_nonce, self._remote_nonce))
                    self.codec.session_key = p.derive_session_key(self.version, self.codec.local_key, local_nonce, mixed)
                    continue
                data = p.parse_json(plain) if plain else None
                self.received.append((cmd, data))
                if self.silent:
                    continue
                if cmd == p.HEART_BEAT:
                    writer.write(self._reply(cmd, seq, b"", self.retcode))
                elif cmd in (p.DP_QUERY, p.DP_QUERY_NEW):
                    body = {"devId": "dev", "dps": self.dps}
                    writer.write(self._reply(cmd, seq, json.dumps(body).encode(), self.retcode))
                elif cmd in (p.CONTROL, p.CONTROL_NEW):
                    new = data["dps"] if cmd == p.CONTROL else data["data"]["dps"]
                    self.dps.update(new)
                    writer.write(self._reply(cmd, seq, b"", self.retcode))
        except (asyncio.IncompleteReadError, ConnectionError, p.TuyaError):
            pass
        finally:
            writer.close()

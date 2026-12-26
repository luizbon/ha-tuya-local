"""A minimal in-process Tuya device speaking v3.3 / v3.4 over a real localhost TCP socket."""

from __future__ import annotations

import asyncio
import json
import os
import struct

from custom_components.tuya_local import protocol as p


class FakeDevice:
    def __init__(self, local_key: str, version: str = "3.3", dps: dict | None = None) -> None:
        self.codec = p.Codec(local_key, version)
        self.version = version
        self.dps = dict(dps or {"1": False})
        self.received: list[tuple[int, dict | None]] = []
        self.silent = False  # when True, never answer (timeout tests)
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
        c = self.codec
        prefix = b"" if cmd in p.NO_VERSION_HEADER else c._header
        if self.version == "3.4":
            payload = p.aes_encrypt(c.key, prefix + plain)
        else:
            payload = (prefix + p.aes_encrypt(c.key, plain)) if plain else b""
        return p.build_frame(cmd, seq, struct.pack(">I", retcode) + payload, self.version, c.key)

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
                header = await reader.readexactly(p.HEADER_LEN)
                seq, cmd, length = p.parse_header(header)
                rest = await reader.readexactly(length)
                frame = p.parse_frame(header, rest, self.version, self.codec.key, from_device=False)
                plain = self.codec.decode(frame.payload)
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
                    self.codec.session_key = p.aes_encrypt_raw(self.codec.local_key, mixed)
                    continue
                data = p.parse_json(plain) if plain else None
                self.received.append((cmd, data))
                if self.silent:
                    continue
                if cmd == p.HEART_BEAT:
                    writer.write(self._reply(cmd, seq, b""))
                elif cmd in (p.DP_QUERY, p.DP_QUERY_NEW):
                    body = {"devId": "dev", "dps": self.dps}
                    writer.write(self._reply(cmd, seq, json.dumps(body).encode()))
                elif cmd in (p.CONTROL, p.CONTROL_NEW):
                    new = data["dps"] if cmd == p.CONTROL else data["data"]["dps"]
                    self.dps.update(new)
                    writer.write(self._reply(cmd, seq, b""))
        except (asyncio.IncompleteReadError, ConnectionError, p.TuyaError):
            pass
        finally:
            writer.close()

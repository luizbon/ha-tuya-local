"""Pure Tuya local protocol (v3.3 and v3.4) frame codec.

No Home Assistant imports and no I/O here, so it can be tested in isolation.

Frame layout (big endian)::

    prefix 0x000055AA | seqno u32 | cmd u32 | length u32 | payload | sig | suffix 0x0000AA55

``length`` counts payload + sig + suffix. ``sig`` is CRC32 (4 bytes) for v3.3 and
HMAC-SHA256 (32 bytes) for v3.4. Frames sent by a device carry a 4 byte return
code at the start of the payload.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import struct
import zlib
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

PREFIX = 0x000055AA
SUFFIX = 0x0000AA55
HEADER_LEN = 16

# Command ids
SESS_KEY_NEG_START = 0x03
SESS_KEY_NEG_RESP = 0x04
SESS_KEY_NEG_FINISH = 0x05
CONTROL = 0x07
STATUS = 0x08
HEART_BEAT = 0x09
DP_QUERY = 0x0A
CONTROL_NEW = 0x0D
DP_QUERY_NEW = 0x10

# Commands whose payload does not carry the "3.x" + 12 byte version header.
NO_VERSION_HEADER = frozenset(
    {DP_QUERY, DP_QUERY_NEW, HEART_BEAT, SESS_KEY_NEG_START, SESS_KEY_NEG_RESP, SESS_KEY_NEG_FINISH}
)

SUPPORTED_VERSIONS = ("3.3", "3.4")

# Well known, public key used by devices for their UDP discovery broadcasts (same as TinyTuya's udpkey).
UDP_DISCOVERY_KEY = hashlib.md5(b"yGAdlopoPVldABfn").digest()


class TuyaError(Exception):
    """Base error."""


class TuyaConnectionError(TuyaError):
    """Could not reach the device or the connection dropped."""


class TuyaProtocolError(TuyaError):
    """Malformed or unexpected data from the device."""


class TuyaAuthError(TuyaProtocolError):
    """The device did not accept our local key."""


class ChecksumError(TuyaProtocolError):
    """CRC / HMAC of a frame did not match."""


@dataclass(frozen=True)
class Frame:
    seq: int
    cmd: int
    retcode: int | None
    payload: bytes  # still encrypted, without retcode / signature


# -- AES-128-ECB with PKCS7 -------------------------------------------------


def aes_encrypt(key: bytes, data: bytes) -> bytes:
    padder = padding.PKCS7(128).padder()
    enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()  # noqa: S305 - mandated by the protocol
    return enc.update(padder.update(data) + padder.finalize()) + enc.finalize()


def aes_decrypt(key: bytes, data: bytes) -> bytes:
    if not data or len(data) % 16:
        raise TuyaAuthError("ciphertext is not a multiple of the AES block size")
    dec = Cipher(algorithms.AES(key), modes.ECB()).decryptor()  # noqa: S305
    unpadder = padding.PKCS7(128).unpadder()
    try:
        return unpadder.update(dec.update(data) + dec.finalize()) + unpadder.finalize()
    except ValueError as err:
        raise TuyaAuthError("could not decrypt payload (wrong local key?)") from err


def hmac_sha256(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def _sig_len(version: str) -> int:
    return 32 if version == "3.4" else 4


# -- Framing ---------------------------------------------------------------


def build_frame(cmd: int, seq: int, payload: bytes, version: str, key: bytes) -> bytes:
    """Wrap an already prepared (encrypted) payload in a signed frame."""
    length = len(payload) + _sig_len(version) + 4
    body = struct.pack(">IIII", PREFIX, seq, cmd, length) + payload
    sig = hmac_sha256(key, body) if version == "3.4" else struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
    return body + sig + struct.pack(">I", SUFFIX)


def parse_header(header: bytes) -> tuple[int, int, int]:
    """Return (seq, cmd, length_of_rest) from the 16 byte header."""
    prefix, seq, cmd, length = struct.unpack(">IIII", header)
    if prefix != PREFIX:
        raise TuyaProtocolError(f"bad frame prefix {prefix:#x}")
    if length < 8 or length > 0x10000:
        raise TuyaProtocolError(f"implausible frame length {length}")
    return seq, cmd, length


def _check_signature(version: str, key: bytes, body: bytes, sig: bytes) -> None:
    if version == "3.4":
        if not hmac.compare_digest(sig, hmac_sha256(key, body)):
            raise ChecksumError("HMAC mismatch")
    elif sig != struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF):
        raise ChecksumError("CRC mismatch")


def parse_frame(header: bytes, rest: bytes, version: str, key: bytes, *, from_device: bool = True) -> Frame:
    """Validate and split a frame given its header and the ``length`` bytes after it."""
    seq, cmd, _ = parse_header(header)
    sig_len = _sig_len(version)
    if len(rest) < sig_len + 4:
        raise TuyaProtocolError("frame too short")
    if struct.unpack(">I", rest[-4:])[0] != SUFFIX:
        raise TuyaProtocolError("bad frame suffix")
    payload, sig = rest[: -4 - sig_len], rest[-4 - sig_len : -4]
    _check_signature(version, key, header + payload, sig)
    retcode = None
    # A return code is a small big-endian integer, so its first 3 bytes are zero.
    if from_device and len(payload) >= 4 and payload[:3] == b"\x00\x00\x00":
        retcode = struct.unpack(">I", payload[:4])[0]
        payload = payload[4:]
    return Frame(seq, cmd, retcode, payload)


# -- Payload encryption ------------------------------------------------------


class Codec:
    """Encodes and decodes frames for one connection."""

    def __init__(self, local_key: str, version: str = "3.3") -> None:
        if version not in SUPPORTED_VERSIONS:
            raise ValueError(f"unsupported protocol version {version}")
        key = local_key.encode()
        if len(key) != 16:
            raise ValueError("local key must be 16 characters")
        self.version = version
        self.local_key = key
        self.session_key: bytes | None = None  # v3.4 only, after negotiation
        self._header = version.encode() + b"\x00" * 12

    @property
    def key(self) -> bytes:
        return self.session_key or self.local_key

    def reset(self) -> None:
        self.session_key = None

    def encode(self, cmd: int, seq: int, data: bytes = b"") -> bytes:
        """Build a full frame for plaintext ``data``."""
        prefix = b"" if cmd in NO_VERSION_HEADER else self._header
        if self.version == "3.4":
            payload = aes_encrypt(self.key, prefix + data)
        else:
            payload = prefix + aes_encrypt(self.key, data) if data else b""
        return build_frame(cmd, seq, payload, self.version, self.key)

    def parse(self, header: bytes, rest: bytes) -> Frame:
        return parse_frame(header, rest, self.version, self.key)

    def decode(self, payload: bytes) -> bytes:
        """Decrypt the payload of a received frame to plaintext."""
        if not payload:
            return b""
        if self.version == "3.4":
            plain = aes_decrypt(self.key, payload)
        else:
            if payload.startswith(b"{"):  # some firmwares answer in the clear
                return payload
            if payload.startswith(self._header[:3]):
                payload = payload[15:]
            plain = aes_decrypt(self.key, payload)
        if plain.startswith(self._header[:3]):
            plain = plain[15:]
        return plain

    # -- v3.4 session key negotiation --------------------------------------

    def negotiation_start(self, local_nonce: bytes) -> bytes:
        return local_nonce

    def negotiation_finish(self, local_nonce: bytes, resp_plain: bytes) -> bytes:
        """Validate the device's answer, switch to the session key, return the finish payload."""
        if len(resp_plain) < 48:
            raise TuyaAuthError("short session key negotiation response")
        remote_nonce, remote_hmac = resp_plain[:16], resp_plain[16:48]
        if not hmac.compare_digest(remote_hmac, hmac_sha256(self.local_key, local_nonce)):
            raise TuyaAuthError("device failed session key negotiation (wrong local key?)")
        mixed = bytes(a ^ b for a, b in zip(local_nonce, remote_nonce, strict=True))
        self.session_key = aes_encrypt_raw(self.local_key, mixed)
        return hmac_sha256(self.local_key, remote_nonce)


def aes_encrypt_raw(key: bytes, block: bytes) -> bytes:
    """AES-ECB without padding (exactly one or more full blocks)."""
    enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()  # noqa: S305
    return enc.update(block) + enc.finalize()


# -- JSON helpers ------------------------------------------------------------


def parse_json(plain: bytes) -> dict[str, Any] | None:
    if not plain:
        return None
    try:
        data = json.loads(plain)
    except ValueError as err:
        raise TuyaProtocolError(f"device replied with non-JSON data: {plain[:40]!r}") from err
    return data if isinstance(data, dict) else None


def extract_dps(data: dict[str, Any] | None) -> dict[str, Any]:
    """Return the DPS dict from either the v3.3 or v3.4 JSON shape."""
    if not data:
        return {}
    if isinstance(data.get("dps"), dict):
        return data["dps"]
    inner = data.get("data")
    if isinstance(inner, dict) and isinstance(inner.get("dps"), dict):
        return inner["dps"]
    return {}

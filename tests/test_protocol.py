import json
import struct

import pytest

from custom_components.tuya_local import protocol as p

KEY = "0123456789abcdef"


def split(frame: bytes):
    return frame[:16], frame[16:]


@pytest.mark.parametrize("version", ["3.3", "3.4"])
def test_encode_parse_decode_roundtrip(version):
    c = p.Codec(KEY, version)
    plain = json.dumps({"devId": "x", "dps": {"1": True}}).encode()
    frame = c.encode(p.CONTROL, 7, plain)
    header, rest = split(frame)
    assert header[:4] == bytes.fromhex("000055aa")
    assert struct.unpack(">I", header[12:16])[0] == len(rest)
    parsed = p.parse_frame(header, rest, version, c.key, from_device=False)
    assert (parsed.seq, parsed.cmd) == (7, p.CONTROL)
    assert c.decode(parsed.payload) == plain


def test_v33_control_has_plain_version_header_query_does_not():
    c = p.Codec(KEY, "3.3")
    ctrl = p.parse_frame(*split(c.encode(p.CONTROL, 1, b"{}")), "3.3", c.key, from_device=False)
    assert ctrl.payload.startswith(b"3.3" + b"\x00" * 12)
    query = p.parse_frame(*split(c.encode(p.DP_QUERY, 1, b"{}")), "3.3", c.key, from_device=False)
    assert not query.payload.startswith(b"3.3")


def test_empty_heartbeat_v33_has_no_payload_v34_is_encrypted():
    assert p.parse_frame(*split(p.Codec(KEY, "3.3").encode(p.HEART_BEAT, 1)), "3.3", KEY.encode(), from_device=False).payload == b""
    c4 = p.Codec(KEY, "3.4")
    f = p.parse_frame(*split(c4.encode(p.HEART_BEAT, 1)), "3.4", KEY.encode(), from_device=False)
    assert len(f.payload) == 16 and c4.decode(f.payload) == b""


def test_aes_known_vector():
    # NIST SP 800-38A F.1.1 ECB-AES128 block 1 (padding block is dropped for the comparison)
    key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    plain = bytes.fromhex("6bc1bee22e409f96e93d7e117393172a")
    assert p.aes_encrypt(key, plain)[:16].hex() == "3ad77bb40d7a3660a89ecaf32466ef97"
    assert p.aes_decrypt(key, p.aes_encrypt(key, plain)) == plain


def test_bad_crc_and_bad_hmac_detected():
    c = p.Codec(KEY, "3.3")
    header, rest = split(c.encode(p.DP_QUERY, 1, b"{}"))
    with pytest.raises(p.ChecksumError):
        p.parse_frame(header, rest[:4] + b"\xff" + rest[5:], "3.3", c.key)
    c4 = p.Codec(KEY, "3.4")
    header, rest = split(c4.encode(p.DP_QUERY_NEW, 1, b"{}"))
    with pytest.raises(p.ChecksumError):
        p.parse_frame(header, rest, "3.4", b"f" * 16)


def test_bad_prefix_and_suffix():
    with pytest.raises(p.TuyaProtocolError):
        p.parse_header(b"\x00" * 16)
    c = p.Codec(KEY)
    header, rest = split(c.encode(p.DP_QUERY, 1, b"{}"))
    with pytest.raises(p.TuyaProtocolError):
        p.parse_frame(header, rest[:-1] + b"\x00", "3.3", c.key)


def test_wrong_key_fails_decrypt():
    frame = p.Codec(KEY).encode(p.DP_QUERY, 1, b'{"a":1}')
    f = p.parse_frame(*split(frame), "3.3", KEY.encode(), from_device=False)
    with pytest.raises(p.TuyaAuthError):
        p.Codec("fedcba9876543210").decode(f.payload)


def test_retcode_is_split_off_for_device_frames():
    payload = struct.pack(">I", 0) + p.aes_encrypt(KEY.encode(), b"{}")
    frame = p.build_frame(p.DP_QUERY, 3, payload, "3.3", KEY.encode())
    f = p.parse_frame(*split(frame), "3.3", KEY.encode())
    assert f.retcode == 0 and len(f.payload) == 16


def test_session_key_negotiation_both_sides_agree():
    dev, cli = p.Codec(KEY, "3.4"), p.Codec(KEY, "3.4")
    ln, rn = b"L" * 16, b"R" * 16
    finish = cli.negotiation_finish(ln, rn + p.hmac_sha256(dev.local_key, ln))
    assert finish == p.hmac_sha256(dev.local_key, rn)
    assert cli.session_key == p.aes_encrypt_raw(dev.local_key, bytes(a ^ b for a, b in zip(ln, rn)))


def test_negotiation_rejects_wrong_key():
    cli = p.Codec(KEY, "3.4")
    with pytest.raises(p.TuyaAuthError):
        cli.negotiation_finish(b"L" * 16, b"R" * 16 + p.hmac_sha256(b"x" * 16, b"L" * 16))


def test_extract_dps_both_shapes():
    assert p.extract_dps({"dps": {"1": True}}) == {"1": True}
    assert p.extract_dps({"data": {"dps": {"2": 5}}}) == {"2": 5}
    assert p.extract_dps(None) == {}


def test_codec_rejects_bad_key_and_version():
    with pytest.raises(ValueError):
        p.Codec("short")
    with pytest.raises(ValueError):
        p.Codec(KEY, "3.5")

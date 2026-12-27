"""Protocol 3.5 (AES-GCM, 0x6699 frames), checked byte for byte against TinyTuya's implementation."""

import asyncio
import json
import os
import struct

import pytest
import tinytuya
from tinytuya.core import command_types as CT
from tinytuya.core import header as H
from tinytuya.core.message_helper import TuyaMessage, pack_message, parse_header, unpack_message

from custom_components.tuya_lan import protocol as p

from .fake_device import FakeDevice

KEY = "0123456789abcdef"
IV = b"0123456789ab"
BODY = json.dumps({"protocol": 5, "t": 1, "data": {"dps": {"1": True}}}, separators=(",", ":")).encode()


def split(frame: bytes):
    n = p.header_len(frame[:4])
    return frame[:n], frame[n:]


def tt_pack(cmd, seq, payload, key, retcode=None, iv=IV):
    return pack_message(TuyaMessage(seq, cmd, retcode, payload, 0, True, H.PREFIX_6699_VALUE, iv), hmac_key=key)


def test_our_frame_is_identical_to_tinytuyas():
    ours = p.build_frame_6699(CT.CONTROL_NEW, 9, b"3.5" + b"\x00" * 12 + BODY, KEY.encode(), IV)
    theirs = tt_pack(CT.CONTROL_NEW, 9, b"3.5" + b"\x00" * 12 + BODY, KEY.encode())
    assert ours == theirs


def test_codec_encode_matches_tinytuya_for_control_and_for_commands_without_version_header():
    c = p.Codec(KEY, "3.5")
    for cmd, header in ((CT.CONTROL_NEW, b"3.5" + b"\x00" * 12), (CT.DP_QUERY_NEW, b""), (CT.HEART_BEAT, b"")):
        assert c.encode(cmd, 4, BODY, iv=IV) == tt_pack(cmd, 4, header + BODY, KEY.encode())


def test_we_read_what_tinytuya_writes_including_a_device_return_code():
    plain = b"3.5" + b"\x00" * 12 + b'{"dps":{"1":true}}'
    frame = tt_pack(CT.STATUS, 77, plain, KEY.encode(), retcode=0)
    c = p.Codec(KEY, "3.5")
    parsed = c.parse(*split(frame))
    assert (parsed.seq, parsed.cmd, parsed.retcode) == (77, CT.STATUS, 0)
    assert c.decode(parsed.payload, parsed.cmd) == b'{"dps":{"1":true}}'


def test_tinytuya_reads_what_we_write():
    c = p.Codec(KEY, "3.5")
    frame = c.encode(p.CONTROL_NEW, 5, BODY)
    msg = unpack_message(frame, hmac_key=KEY.encode(), no_retcode=True)
    assert msg.crc_good and msg.cmd == CT.CONTROL_NEW and msg.seqno == 5
    assert msg.payload == b"3.5" + b"\x00" * 12 + BODY


def test_header_layout_and_lengths_agree_with_tinytuya():
    frame = p.Codec(KEY, "3.5").encode(p.HEART_BEAT, 3, b"", iv=IV)
    header, rest = split(frame)
    assert len(header) == p.HEADER_LEN_6699 == 18 and header[:4] == b"\x00\x00\x66\x99"
    ours = p.parse_header(header)
    theirs = parse_header(frame)
    assert ours == (theirs.seqno, theirs.cmd, theirs.length + 4)
    assert len(rest) == ours[2] and rest[-4:] == b"\x00\x00\x99\x66"


def test_tampering_and_wrong_key_are_rejected_not_decrypted():
    c = p.Codec(KEY, "3.5")
    header, rest = split(c.encode(p.CONTROL_NEW, 1, BODY))
    flipped = rest[:14] + bytes([rest[14] ^ 1]) + rest[15:]
    with pytest.raises(p.ChecksumError):
        c.parse(header, flipped)
    with pytest.raises(p.ChecksumError):
        p.Codec("fedcba9876543210", "3.5").parse(header, rest)
    moved = header[:8] + b"\x00\x00\x00\x09" + header[12:]  # the header is authenticated too
    with pytest.raises(p.ChecksumError):
        c.parse(moved, rest)


def test_bad_suffix_and_short_frames_are_protocol_errors():
    c = p.Codec(KEY, "3.5")
    header, rest = split(c.encode(p.HEART_BEAT, 1, b""))
    with pytest.raises(p.TuyaProtocolError):
        c.parse(header, rest[:-1] + b"\x00")
    with pytest.raises(p.TuyaProtocolError):
        p.parse_header(header[:4] + struct.pack(">HIII", 0, 1, 1, 5))  # shorter than iv + tag


def test_session_key_matches_tinytuyas_negotiation():
    """Run TinyTuya's client side of the handshake and ours on the same nonces: same session key, same finish."""
    dev = tinytuya.Device("devid", "127.0.0.1", KEY, version=3.5)
    first = dev._negotiate_session_key_generate_step_1()
    local_nonce, remote_nonce = dev.local_nonce, b"R" * 16
    assert first.cmd == CT.SESS_KEY_NEG_START
    answer = TuyaMessage(1, CT.SESS_KEY_NEG_RESP, 0, remote_nonce + p.hmac_sha256(KEY.encode(), local_nonce), 0, True, H.PREFIX_6699_VALUE, IV)
    finish = dev._negotiate_session_key_generate_step_3(answer)
    dev._negotiate_session_key_generate_finalize()

    ours = p.Codec(KEY, "3.5")
    our_finish = ours.negotiation_finish(local_nonce, remote_nonce + p.hmac_sha256(KEY.encode(), local_nonce))
    assert our_finish == finish.payload
    assert ours.session_key == dev.local_key
    assert ours.session_key != KEY.encode()


def test_negotiation_rejects_a_device_with_another_key():
    c = p.Codec(KEY, "3.5")
    with pytest.raises(p.TuyaAuthError):
        c.negotiation_finish(b"L" * 16, b"R" * 16 + p.hmac_sha256(b"x" * 16, b"L" * 16))


def test_a_nonce_that_starts_with_the_version_text_is_not_stripped():
    c = p.Codec(KEY, "3.5")
    nonce_answer = b"3.5" + b"\x01" * 13 + b"\x02" * 32
    assert c.decode(nonce_answer, p.SESS_KEY_NEG_RESP) == nonce_answer
    assert c.decode(b"3.5" + b"\x00" * 12 + b"{}", p.STATUS) == b"{}"


def test_session_frames_use_the_session_key_and_tinytuya_can_read_them():
    c = p.Codec(KEY, "3.5")
    c.negotiation_finish(b"L" * 16, b"R" * 16 + p.hmac_sha256(KEY.encode(), b"L" * 16))
    frame = c.encode(p.DP_QUERY_NEW, 2, b"{}")
    assert unpack_message(frame, hmac_key=c.session_key, no_retcode=True).crc_good
    assert not unpack_message(frame, hmac_key=KEY.encode(), no_retcode=True).crc_good


async def test_a_real_tinytuya_client_talks_to_our_fake_v35_device():
    """TinyTuya negotiates, queries and writes against the fake, so the fake (and our codec) speak real 3.5."""
    fake = FakeDevice(KEY, "3.5", {"1": False, "2": 100})
    await fake.start()
    try:
        dev = tinytuya.Device("devid", "127.0.0.1", KEY, version=3.5, port=fake.port, connection_timeout=2, connection_retry_limit=1)
        dev.set_socketPersistent(True)
        loop = asyncio.get_running_loop()
        status = await loop.run_in_executor(None, dev.status)
        assert status["dps"] == {"1": False, "2": 100}
        await loop.run_in_executor(None, lambda: dev.set_value(1, True))
        assert fake.dps["1"] is True
        again = await loop.run_in_executor(None, dev.status)
        assert again["dps"]["1"] is True
        dev.close()
    finally:
        await fake.stop()

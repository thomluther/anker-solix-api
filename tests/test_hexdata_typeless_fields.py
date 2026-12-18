"""Offline unit test for fields without value type byte in MQTT messages.

The decoder tolerates fields that do not carry a value type byte (as used by some
A1903 and A110A messages). The value of such a field must still be as long as the
field length says, otherwise the field iteration of the whole message is misaligned
and all following fields are lost or misread.

The sample is a 0a00 message of a charger (sanitized, no device specific data). Its
field b1 holds a 2 byte value 02 00, where the first byte looks like the type of a
2 byte value, so the decoder assumes a missing type byte. With the value one byte too
short, field b2 is swallowed and misread, and for a display language of 3 (inside b2)
the misread bytes look like the type of a 4 byte value and everything after b1 is lost.

Runs without a live account or device, no model mapping is involved.
"""

from anker_solix_api.mqtttypes import DeviceHexData

SAMPLE = (
    "ff:09:8c:00:03:01:0f:0a:00:00:a1:01:34:a2:03:02:ea:03:a5:02:04:03:b0:05:04:00:00:00:00:"
    "b1:02:02:00:b2:05:04:00:64:3c:00:be:01:04:bf:05:04:01:00:00:00:c0:04:04:01:79:14:c1:0e:"
    "04:01:ed:07:8e:00:41:0b:ff:07:01:00:5a:00:c2:0e:04:01:06:02:1d:00:96:00:ff:00:ff:ff:ff:"
    "ff:c9:0d:04:01:a4:06:82:00:a2:08:03:05:00:ff:ff:e0:02:04:5d:e2:05:04:a8:88:00:00:e1:10:"
    "04:44:00:00:00:00:00:ff:ff:ff:ff:08:00:17:00:7f:fe:05:03:5b:75:22:6b:c5"
)
# Language byte inside field b2 (after field id, length and type byte)
B2_LANGUAGE_IDX = bytes.fromhex(SAMPLE.replace(":", "")).index(b"\xb2\x05\x04") + 3
FIELDS = [
    "a1",
    "a2",
    "a5",
    "b0",
    "b1",
    "b2",
    "be",
    "bf",
    "c0",
    "c1",
    "c2",
    "c9",
    "e0",
    "e2",
    "e1",
    "fe",
]


def _message(language: int) -> DeviceHexData:
    """Return the decoded sample message with the given language value in field b2."""
    data = bytearray.fromhex(SAMPLE.replace(":", ""))
    data[B2_LANGUAGE_IDX] = language
    # fix the XOR checksum in the last byte
    checksum = 0
    for byte in data[:-1]:
        checksum ^= byte
    data[-1] = checksum
    return DeviceHexData(hexbytes=data)


def test_typeless_field_value_length() -> None:
    """The value of a field without type byte must have the length of the field."""
    for language in range(4):
        msg = _message(language)
        assert (
            list(msg.msg_fields) == FIELDS
        ), f"Language {language}: fields misaligned, got {list(msg.msg_fields)}"
        assert msg.msg_fields["b1"].f_value == bytearray(
            b"\x02\x00"
        ), f"Language {language}: b1 value is {msg.msg_fields['b1'].f_value.hex()}"
        assert msg.msg_fields["b2"].f_value == bytearray(
            [language, 100, 60, 0]
        ), f"Language {language}: b2 value is {msg.msg_fields['b2'].f_value.hex()}"


if __name__ == "__main__":
    test_typeless_field_value_length()
    print("OK")

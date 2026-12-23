"""Read the playing time of an MP3 from its frame headers.

Telegram shows a voice message as 0 seconds long unless it is told otherwise.
Layer III only, which is what "mp3" means here (ISO/IEC 11172-3 and 13818-3).
"""

from typing import Optional

# kbit/s by bitrate index, for MPEG-1 and for MPEG-2 and 2.5.
_BITRATES_1 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
_BITRATES_2 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
# Hz by version bits: MPEG-2.5, reserved, MPEG-2, MPEG-1.
_SAMPLE_RATES = {
    0: (11025, 12000, 8000),
    2: (22050, 24000, 16000),
    3: (44100, 48000, 32000),
}


def mp3_duration(audio: bytes) -> Optional[int]:
    """Whole seconds of audio, at least 1; None if no frame is found."""
    seconds = 0.0
    position = 0
    # Skip an ID3v2 tag, whose size uses 7 bits of each byte.
    if audio[:3] == b"ID3" and len(audio) >= 10:
        size = 0
        for byte in audio[6:10]:
            size = (size << 7) | (byte & 0x7F)
        position = 10 + size + (10 if audio[5] & 0x10 else 0)

    while 0 <= position <= len(audio) - 4:
        first, second, third = audio[position : position + 3]
        version = (second >> 3) & 3
        bitrate_index = third >> 4
        rate_index = (third >> 2) & 3
        if (
            first != 0xFF
            or second & 0xE0 != 0xE0
            or version == 1
            or (second >> 1) & 3 != 1  # Layer III
            or bitrate_index in (0, 15)
            or rate_index == 3
        ):
            position = audio.find(b"\xff", position + 1)
            continue
        mpeg1 = version == 3
        bitrate = (_BITRATES_1 if mpeg1 else _BITRATES_2)[bitrate_index] * 1000
        sample_rate = _SAMPLE_RATES[version][rate_index]
        samples = 1152 if mpeg1 else 576
        seconds += samples / sample_rate
        position += samples // 8 * bitrate // sample_rate + ((third >> 1) & 1)

    return max(1, round(seconds)) if seconds else None

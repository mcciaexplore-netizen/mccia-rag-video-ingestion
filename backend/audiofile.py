"""Read the 16 kHz mono WAV made by ffmpeg, of ANY length.

Python's `wave` module cannot open WAV files above 4 GB (about 37 hours of 16 kHz audio), and ffmpeg itself writes
such long files as RF64 when asked (`-rf64 auto`). This reader finds the audio data inside a normal WAV or an RF64 file
and reads only the seconds asked for (np.fromfile with an offset), so a 100 hour recording never has to fit in memory.
"""
import os
import struct

import numpy as np


class WavError(Exception):
    pass


def info(path):
    """-> (data_offset, frames, rate) of a 16-bit mono PCM WAV or RF64 file."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        head = f.read(12)
        if len(head) < 12 or head[:4] not in (b"RIFF", b"RF64") or head[8:12] != b"WAVE":
            raise WavError("not a WAV file")
        rate, ds64_data = None, None
        while True:
            hdr = f.read(8)
            if len(hdr) < 8:
                raise WavError("no audio data in the WAV file")
            cid, csize = hdr[:4], struct.unpack("<I", hdr[4:])[0]
            if cid == b"fmt ":
                fmt = f.read(csize)
                channels, rate, bits = struct.unpack("<H", fmt[2:4])[0], struct.unpack("<I", fmt[4:8])[0], struct.unpack("<H", fmt[14:16])[0]
                if channels != 1 or bits != 16:
                    raise WavError("expected 16-bit mono audio")
            elif cid == b"ds64":
                body = f.read(csize)
                ds64_data = struct.unpack("<Q", body[8:16])[0]  # the real size of the data chunk
            elif cid == b"data":
                offset = f.tell()
                n = ds64_data if (csize == 0xFFFFFFFF and ds64_data) else csize
                n = min(n, size - offset) if n else size - offset  # a stream-written file may have no size: use the file end
                if rate is None:
                    raise WavError("no fmt chunk before the data")
                return offset, n // 2, rate
            else:
                f.seek(csize + (csize & 1), 1)


def duration(path):
    _, frames, rate = info(path)
    return frames / rate


def read_part(path, start=0.0, length=None):
    """Seconds start..start+length as float32 in -1..1 (all the rest if length is None)."""
    offset, frames, rate = info(path)
    a = min(int(start * rate), frames)
    n = frames - a if length is None else min(int(length * rate), frames - a)
    raw = np.fromfile(path, dtype="<i2", count=max(n, 0), offset=offset + 2 * a)
    return raw.astype(np.float32) / 32768.0


def is_ok(path):
    try:
        return info(path)[1] > 0
    except (OSError, WavError, struct.error):
        return False

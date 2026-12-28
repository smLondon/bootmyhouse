"""Opus encoding and decoding through the system's libopus (ctypes; no Python package needed).
The speaker (backend/providers/speaker.py) sends and receives Opus frames: 16 kHz from its
microphones, 24 kHz to its loudspeaker, 60 ms each."""

from __future__ import annotations

import ctypes
import ctypes.util

_lib: ctypes.CDLL | None = None

APPLICATION_VOIP = 2048
APPLICATION_AUDIO = 2049
OPUS_SET_BITRATE = 4002


def lib() -> ctypes.CDLL:
    global _lib
    if _lib is None:
        name = ctypes.util.find_library("opus") or "libopus.so.0"
        _lib = ctypes.CDLL(name)
        _lib.opus_encoder_create.restype = ctypes.c_void_p
        _lib.opus_encoder_create.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        _lib.opus_encode.restype = ctypes.c_int32
        _lib.opus_encode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int32]
        _lib.opus_encoder_destroy.argtypes = [ctypes.c_void_p]
        _lib.opus_encoder_ctl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int32]
        _lib.opus_decoder_create.restype = ctypes.c_void_p
        _lib.opus_decoder_create.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        _lib.opus_decode.restype = ctypes.c_int
        _lib.opus_decode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
        _lib.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
    return _lib


class Encoder:
    """Mono 16-bit PCM in, one Opus packet per frame out."""

    def __init__(self, rate: int = 24000, frame_ms: int = 60, bitrate: int = 32000):
        err = ctypes.c_int()
        self.rate = rate
        self.samples = rate * frame_ms // 1000
        self._st = lib().opus_encoder_create(rate, 1, APPLICATION_AUDIO, ctypes.byref(err))
        if err.value != 0 or not self._st:
            raise RuntimeError(f"opus_encoder_create: {err.value}")
        lib().opus_encoder_ctl(self._st, OPUS_SET_BITRATE, bitrate)
        self._out = ctypes.create_string_buffer(4000)

    def frames(self, pcm: bytes) -> list[bytes]:
        """The PCM (16-bit little-endian), padded with silence to whole frames, as Opus packets."""
        step = self.samples * 2
        if len(pcm) % step:
            pcm += b"\0" * (step - len(pcm) % step)
        out = []
        for i in range(0, len(pcm), step):
            n = lib().opus_encode(self._st, pcm[i : i + step], self.samples, self._out, len(self._out))
            if n < 0:
                raise RuntimeError(f"opus_encode: {n}")
            out.append(self._out.raw[:n])
        return out

    def __del__(self) -> None:
        if getattr(self, "_st", None):
            lib().opus_encoder_destroy(self._st)
            self._st = None


class Decoder:
    """Opus packets in, mono 16-bit PCM out."""

    def __init__(self, rate: int = 16000):
        err = ctypes.c_int()
        self.rate = rate
        self._st = lib().opus_decoder_create(rate, 1, ctypes.byref(err))
        if err.value != 0 or not self._st:
            raise RuntimeError(f"opus_decoder_create: {err.value}")
        self._max = rate * 120 // 1000  # the longest Opus frame
        self._out = ctypes.create_string_buffer(self._max * 2)

    def decode(self, packet: bytes) -> bytes:
        n = lib().opus_decode(self._st, packet, len(packet), self._out, self._max, 0)
        if n < 0:
            return b""
        return self._out.raw[: n * 2]

    def __del__(self) -> None:
        if getattr(self, "_st", None):
            lib().opus_decoder_destroy(self._st)
            self._st = None

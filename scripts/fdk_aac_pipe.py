#!/usr/bin/python3 -I
"""Raw 48 kHz stereo S16 on stdin, AAC (ADTS) on stdout: AAC-LC, HE-AAC or HE-AAC v2.

Debian's ffmpeg has no HE-AAC encoder (the licence of fdk-aac). The library itself
is on the box, built for Bluetooth's AAC (build_bluealsa.sh), so it is used here
through ctypes. usage: fdk_aac_pipe.py LIBRARY aac|he-aac|he-aac-v2 KBPS
"""

import ctypes as C
import sys

RATE, CHANNELS = 48000, 2
AOT = {"aac": 2, "he-aac": 5, "he-aac-v2": 29}


class Info(C.Structure):
    _fields_ = [(n, C.c_uint) for n in ("maxOutBufBytes", "maxAncBytes", "inBufFillLevel", "inputChannels", "frameLength",
                                       "nDelay", "nDelayCore")] + [("confBuf", C.c_ubyte * 64), ("confSize", C.c_uint)]


class Buf(C.Structure):
    _fields_ = [("numBufs", C.c_int), ("bufs", C.POINTER(C.c_void_p)), ("ids", C.POINTER(C.c_int)),
                ("sizes", C.POINTER(C.c_int)), ("elSizes", C.POINTER(C.c_int))]


class InArgs(C.Structure):
    _fields_ = [("numInSamples", C.c_int), ("numAncBytes", C.c_int)]


class OutArgs(C.Structure):
    _fields_ = [(n, C.c_int) for n in ("numOutBytes", "numInSamples", "numAncBytes", "bitResState")]


def buffer(data, ident, element):
    ptr, i = C.c_void_p(C.addressof(data)), C.c_int(ident)
    size, el = C.c_int(C.sizeof(data)), C.c_int(element)
    desc = Buf(1, C.pointer(ptr), C.pointer(i), C.pointer(size), C.pointer(el))
    return desc, size


def main() -> int:
    lib, kind, kbps = C.CDLL(sys.argv[1]), sys.argv[2], int(sys.argv[3])
    h = C.c_void_p()
    lib.aacEncoder_SetParam.argtypes = [C.c_void_p, C.c_int, C.c_uint]
    lib.aacEncInfo.argtypes = [C.c_void_p, C.POINTER(Info)]
    lib.aacEncEncode.argtypes = [C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p]
    if lib.aacEncOpen(C.byref(h), C.c_uint(0), C.c_uint(CHANNELS)):
        raise SystemExit("fdk-aac did not open")
    # type, rate, channels, WAV order, bitrate, afterburner, ADTS
    for param, value in ((0x100, AOT[kind]), (0x103, RATE), (0x106, CHANNELS), (0x107, 1), (0x101, kbps * 1000), (0x200, 1), (0x300, 2)):
        if lib.aacEncoder_SetParam(h, param, value):
            raise SystemExit(f"fdk-aac refused setting {param:#x} = {value}")
    if lib.aacEncEncode(h, None, None, None, None):
        raise SystemExit("fdk-aac refused these settings")
    info = Info()
    lib.aacEncInfo(h, C.byref(info))
    pcm = (C.c_short * (info.frameLength * CHANNELS))()
    out = (C.c_ubyte * max(8192, info.maxOutBufBytes))()
    ind, size = buffer(pcm, 0, 2)
    outd, _ = buffer(out, 3, 1)
    result = OutArgs()
    src, dst, want = sys.stdin.buffer, sys.stdout.buffer, C.sizeof(pcm)
    while len(data := src.read(want)) == want:
        C.memmove(pcm, data, want)
        size.value = want
        if lib.aacEncEncode(h, C.byref(ind), C.byref(outd), C.byref(InArgs(len(pcm), 0)), C.byref(result)):
            raise SystemExit("fdk-aac failed")
        if result.numOutBytes:
            dst.write(memoryview(out)[:result.numOutBytes])
            dst.flush()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (BrokenPipeError, KeyboardInterrupt):
        sys.exit(0)

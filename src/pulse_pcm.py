"""Cancellable child for libpulse-simple's blocking PCM API (PipeWire/PulseAudio)."""
import ctypes as c
import errno
import os
import signal
import sys


class SampleSpec(c.Structure):
    _fields_ = [("format", c.c_int), ("rate", c.c_uint32), ("channels", c.c_uint8)]


class BufferAttr(c.Structure):
    _fields_ = [(name, c.c_uint32) for name in ("maxlength", "tlength", "prebuf", "minreq", "fragsize")]


def pulse_library():
    lib = c.CDLL("libpulse-simple.so.0")
    error_ptr = c.POINTER(c.c_int)
    lib.pa_simple_new.argtypes = [c.c_char_p, c.c_char_p, c.c_int, c.c_char_p, c.c_char_p,
                                  c.POINTER(SampleSpec), c.c_void_p, c.POINTER(BufferAttr), error_ptr]
    lib.pa_simple_new.restype = c.c_void_p
    for transfer in (lib.pa_simple_read, lib.pa_simple_write):
        transfer.argtypes = [c.c_void_p, c.c_void_p, c.c_size_t, error_ptr]
        transfer.restype = c.c_int
    lib.pa_simple_drain.argtypes = [c.c_void_p, error_ptr]
    lib.pa_simple_free.argtypes = [c.c_void_p]
    lib.pa_simple_free.restype = None
    return lib


def exit_reason(error):
    # Public pa_error_code_t values from pulse/def.h, converted to errno for the parent.
    return {1: errno.EACCES, 3: errno.EINVAL, 5: errno.ENODEV, 6: errno.ENOTCONN,
            8: errno.ETIMEDOUT, 9: errno.EACCES, 11: errno.ENOTCONN, 13: errno.ENOTCONN,
            19: errno.EINVAL, 26: errno.EBUSY}.get(error.value, errno.EIO)


def stream(record, rate, seconds):
    try:
        lib = pulse_library()
    except OSError:
        return errno.ENOSYS
    error = c.c_int()
    spec = SampleSpec(3, rate, 1)  # PA_SAMPLE_S16LE, mono, in either direction.
    frame = rate // 50 * 2  # 20 ms, including for short press-to-talk clips.
    any_size = 0xffffffff
    attr = BufferAttr(any_size, any_size if record else 5 * frame, any_size, any_size,
                      frame if record else any_size)
    handle = lib.pa_simple_new(None, b"KimiRC", 2 if record else 1, None,
                               b"Dictation" if record else b"Read aloud", c.byref(spec), None,
                               c.byref(attr), c.byref(error))
    if not handle:
        return exit_reason(error)
    try:
        # The parent consumes this byte before reading any audio or requesting speech.
        os.write(1, b"R")
        if record:
            block = c.create_string_buffer(frame)
            for _ in range(seconds * 50):
                if lib.pa_simple_read(handle, block, frame, c.byref(error)) < 0:
                    return exit_reason(error)
                sys.stdout.buffer.write(block.raw)
                sys.stdout.buffer.flush()
        else:
            while block := sys.stdin.buffer.read(2048):
                if len(block) % 2:
                    return errno.EINVAL
                if lib.pa_simple_write(handle, block, len(block), c.byref(error)) < 0:
                    return exit_reason(error)
            if lib.pa_simple_drain(handle, c.byref(error)) < 0:
                return exit_reason(error)
        return 0
    finally:
        lib.pa_simple_free(handle)


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        sys.exit(stream(sys.argv[1] == "record", int(sys.argv[2]), int(sys.argv[3])))
    except KeyboardInterrupt:
        sys.exit(0)

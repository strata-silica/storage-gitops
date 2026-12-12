"""Process-owned byte buffers. No process IDs, device pointers or arbitrary addresses."""

import argparse
import base64
import ctypes as C
import ctypes.util
import hashlib
import json
import re
import sys

MAX_BYTES = 64 * 1024 * 1024
CHUNK = 1024 * 1024


def check(condition):
    if not condition:
        raise ValueError("invalid buffer operation")


class OpenCL:
    """One in-order queue. Blocking transfers complete before the next command."""

    def __init__(self, index):
        lib = C.CDLL(C.util.find_library("OpenCL") or "libOpenCL.so.1")
        ptr, uint, size, bits = C.c_void_p, C.c_uint, C.c_size_t, C.c_uint64

        def bind(name, ret, *args):
            fn = getattr(lib, name)
            fn.argtypes = args
            fn.restype = ret
            return fn

        def ids(fn, *args):
            count = uint()
            rc = fn(*args, 0, None, C.byref(count))
            if rc == -1:
                return []
            self.ok(rc)
            items = (ptr * count.value)()
            self.ok(fn(*args, count, items, None))
            return list(items)

        platforms = ids(bind("clGetPlatformIDs", C.c_int, uint, ptr, ptr))
        get = bind("clGetDeviceIDs", C.c_int, ptr, bits, uint, ptr, ptr)
        devices = [d for p in platforms for d in ids(get, p, 4)]
        check(0 <= index < len(devices))
        device = ptr(devices[index])
        info = bind("clGetDeviceInfo", C.c_int, ptr, uint, size, ptr, ptr)
        unified = uint()
        self.ok(info(device, 0x1035, C.sizeof(unified), C.byref(unified), None))
        self.unified = bool(unified.value)
        self.allocate = bind("clCreateBuffer", ptr, ptr, bits, size, ptr, ptr)
        self.free = bind("clReleaseMemObject", C.c_int, ptr)
        self.release_context = bind("clReleaseContext", C.c_int, ptr)
        self.release_queue = bind("clReleaseCommandQueue", C.c_int, ptr)
        signature = [ptr, ptr, uint, size, size, ptr, uint, ptr, ptr]
        self.upload = bind("clEnqueueWriteBuffer", C.c_int, *signature)
        self.download = bind("clEnqueueReadBuffer", C.c_int, *signature)
        error = C.c_int()
        self.context = bind("clCreateContext", ptr, ptr, uint, ptr, ptr, ptr, ptr)(
            None, 1, C.byref(device), None, None, C.byref(error)
        )
        self.ok(error.value)
        self.queue = bind("clCreateCommandQueue", ptr, ptr, ptr, bits, ptr)(
            self.context, device, 0, C.byref(error)
        )
        if error.value:
            self.release_context(self.context)
            self.ok(error.value)

    @staticmethod
    def ok(status):
        if status:
            raise RuntimeError("OpenCL status " + str(status))

    def create(self, n):
        error = C.c_int()
        handle = self.allocate(self.context, 1, n, None, C.byref(error))
        self.ok(error.value)
        try:
            for i in range(0, n, CHUNK):
                self.write(handle, i, bytes(min(CHUNK, n - i)))
        except Exception:
            self.delete(handle)
            raise
        return handle

    def write(self, h, start, data):
        self.ok(
            self.upload(
                self.queue, h, 1, start, len(data), C.c_char_p(data), 0, None, None
            )
        )

    def read(self, h, start, n):
        out = C.create_string_buffer(n)
        self.ok(self.download(self.queue, h, 1, start, n, out, 0, None, None))
        return out.raw

    def delete(self, h):
        self.ok(self.free(h))

    def close(self):
        try:
            self.ok(self.release_queue(self.queue))
        finally:
            self.ok(self.release_context(self.context))


class Store:
    def __init__(self, device):
        self.items = {}
        self.device = device
        if device == "ram":
            self.gpu = None
        elif re.fullmatch("opencl:[0-9]{1,3}", device):
            self.gpu = OpenCL(int(device.split(":")[1]))
        else:
            raise ValueError("use ram or opencl:N")

    def digest(self, name):
        n = self.items[name][0]
        h = hashlib.sha256()
        for i in range(0, n, CHUNK):
            h.update(self.read(name, i, min(n - i, CHUNK)))
        return h.hexdigest()

    def span(self, name, start, n):
        size, handle = self.items[name]
        check(
            type(start) is int
            and type(n) is int
            and 0 <= start
            and 0 < n <= CHUNK
            and start + n <= size
        )
        return handle

    def read(self, name, start, n):
        h = self.span(name, start, n)
        return self.gpu.read(h, start, n) if self.gpu else bytes(h[start : start + n])

    def write(self, name, start, data):
        h = self.span(name, start, len(data))
        if self.gpu:
            self.gpu.write(h, start, data)
        else:
            h[start : start + len(data)] = data

    def delete(self, name):
        if self.gpu:
            self.gpu.delete(self.items[name][1])
        del self.items[name]

    def create(self, name, n):
        check(isinstance(name, str) and re.fullmatch("[a-zA-Z0-9_-]{1,64}", name))
        check(
            name not in self.items
            and len(self.items) < 128
            and type(n) is int
            and 0 < n <= MAX_BYTES - sum(x[0] for x in self.items.values())
        )
        self.items[name] = (n, self.gpu.create(n) if self.gpu else bytearray(n))

    def request(
        self, op, name=None, size=None, offset=0, base64_data=None, source=None
    ):
        if op == "list":
            return {k: v[0] for k, v in self.items.items()}
        check(isinstance(name, str))
        if op == "create":
            self.create(name, size)
        elif op == "read":
            return {
                "base64_data": base64.b64encode(self.read(name, offset, size)).decode()
            }
        elif op == "write":
            self.write(name, offset, base64.b64decode(base64_data, validate=True))
        elif op == "copy":
            n = self.items[source][0]
            self.create(name, n)
            try:
                for i in range(0, n, CHUNK):
                    self.write(name, i, self.read(source, i, min(n - i, CHUNK)))
            except Exception:
                self.delete(name)
                raise
        elif op == "delete":
            self.delete(name)
            return {"deleted": True}
        elif op == "sha256":
            return {"sha256": self.digest(name)}
        else:
            raise ValueError("unknown operation")
        return {"size": self.items[name][0]}

    def close(self):
        try:
            for name in list(self.items):
                self.delete(name)
        finally:
            if self.gpu:
                self.gpu.close()


class Probe:
    def __init__(self, store, name):
        self.store, self.name = store, name
        self.values = [
            bytes(CHUNK),
            bytes(range(256)) * 4096,
            bytes(reversed(range(256))) * 4096,
        ]

    def absent(self):
        return self.name not in self.store.items

    def create(self):
        self.store.create(self.name, CHUNK)
        try:
            self.store.write(self.name, 0, self.values[1])
        except Exception:
            self.delete()
            raise

    def read(self):
        return self.values.index(self.store.read(self.name, 0, CHUNK))

    def update(self):
        self.store.write(self.name, 0, self.values[2])

    def delete(self):
        self.store.delete(self.name)


def main(argv):
    p = argparse.ArgumentParser(
        prog="storagectl buffer",
        description="One JSON request per line: create, list, read, write, copy, sha256, delete. EOF releases all buffers.",
    )
    p.add_argument("--device", required=True, help="ram or opencl:N (GPU index)")
    a = p.parse_args(argv)
    try:
        s = Store(a.device)
    except Exception as e:
        print(json.dumps({"error": type(e).__name__, "device": a.device}))
        return 1
    failed = False
    try:
        while line := sys.stdin.buffer.readline(2 * CHUNK + 1):
            if len(line) > 2 * CHUNK:
                print('{"error":"request_too_large"}', flush=True)
                return 1
            try:
                out = {"ok": True, "result": s.request(**json.loads(line))}
            except Exception as e:
                failed = True
                out = {"ok": False, "error": type(e).__name__}
            print(json.dumps(out), flush=True)
    finally:
        s.close()
    return int(failed)

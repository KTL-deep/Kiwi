import ctypes as C, threading, time
from engine import *
import psutil


def windows():
    if sys.platform != "win32":
        return []
    u = C.windll.user32
    items = []

    @C.WINFUNCTYPE(C.c_int, C.c_void_p, C.c_void_p)
    def visit(h, _):
        h = C.c_void_p(h)
        if u.IsWindowVisible(h):
            pid = C.c_ulong()
            u.GetWindowThreadProcessId(h, C.byref(pid))
            buf = C.create_unicode_buffer(512)
            u.GetWindowTextW(h, buf, 512)
            if buf.value and pid.value != os.getpid():
                try:
                    items.append(
                        (pid.value, psutil.Process(pid.value).name(), buf.value)
                    )
                except psutil.Error:
                    pass
        return 1

    u.EnumWindows(visit, 0)
    return items


def is_call(item):
    return bool(
        re.search(
            r"телемост|telemost|trueconf|zoom meeting|google meet|совещание.*teams",
            item[2],
            re.I,
        )
    )


class Recorder:
    def __init__(self, folder):
        self.folder = folder
        self.state = C.c_long()
        self.files = {}
        self.level = [0.0, 0.0]
        self.lock = threading.Lock()
        self.paused = True
        self.start_time = 0
        self.offset = 0
        self.error = ""
        self.mic = None
        self.thread = None
        self.last = [0, 0]

    def elapsed(self):
        return self.offset + (0 if self.paused else time.monotonic() - self.start_time)

    def pause(self):
        with self.lock:
            self.offset = self.elapsed()
            self.start_time = time.monotonic()
            self.paused = not self.paused

    def store(self, i, x):
        with self.lock:
            if self.paused:
                return
            f = self.files[i]
            gap = int(self.elapsed() * 16000) - f.tell() // 2 - len(x)
            if gap > 1200:
                f.seek(gap * 2, 1)
            if gap < -1600:
                x = x[min(-gap, len(x)) :]
            if not len(x):
                return
            self.level[i] = float(np.max(np.abs(x.astype("i4")))) / 32768
            if self.level[i] > 0.003:
                self.last[i] = self.elapsed()
            f.write(x.astype("<i2").tobytes())

    def start(self, pid, mic):
        import sounddevice as sd

        self.pid = pid
        self.files = {
            i: (self.folder / name).open("wb", buffering=0)
            for i, name in enumerate(["mic.raw", "app.raw"])
        }
        cb = C.CFUNCTYPE(None, C.c_void_p, C.c_uint32)

        @cb
        def push(buf, n):
            try:
                if not buf:
                    return
                x = np.frombuffer(C.string_at(buf, n * 4), "<i2")
                self.store(1, x[: len(x) // 6 * 6].reshape(-1, 6).mean(1))
            except Exception as e:
                self.error = str(e)

        def run():
            try:
                lib = C.CDLL(str(BASE / "loop.dll"))
                lib.capture.argtypes = [C.c_uint32, C.POINTER(C.c_long), cb]
                hr = lib.capture(pid, C.byref(self.state), push)
                if hr < 0:
                    self.error = f"Windows WASAPI: 0x{hr&0xffffffff:08X}"
            except Exception as e:
                self.error = str(e)

        def mic_cb(data, frames, when, status):
            try:
                self.store(0, np.frombuffer(data, "<i2").reshape(-1, 3).mean(1))
            except Exception as e:
                self.error = str(e)

        self.mic = sd.RawInputStream(
            device=mic,
            samplerate=48000,
            channels=1,
            dtype="int16",
            blocksize=960,
            callback=mic_cb,
        )
        self.mic.start()
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        for _ in range(220):
            if self.state.value == 1:
                self.pause()
                return
            if self.error:
                break
            time.sleep(0.05)
        raise RuntimeError(self.error or "Нет ответа WASAPI")

    def stop(self):
        if not self.paused:
            self.pause()
        self.state.value = 2
        if self.mic:
            self.mic.close()
        if self.thread:
            self.thread.join(1)
        for f in self.files.values():
            f.close()
        for name in ["mic.raw", "app.raw"]:
            with (self.folder / name).open("ab") as f:
                f.truncate(int(self.offset * 16000) * 2)


class Player:
    def __init__(self):
        self.stream = None
        self.pos = 0
        self.speed = 1

    def stop(self):
        if self.stream:
            self.stream.close()
            self.stream = None

    def play(self, path, t):
        import sounddevice as sd

        self.stop()
        self.pos = t
        data = np.memmap(path, dtype="<i2", offset=44, mode="r")

        def pull(out, n, when, status):
            idx = ((self.pos + np.arange(n) * self.speed / 48000) * 16000).astype(
                "int64"
            )
            self.pos += n * self.speed / 48000
            out[:] = (
                np.where(idx < len(data), data[np.minimum(idx, len(data) - 1)], 0)
                .astype("<i2")
                .tobytes()
            )
            if idx[-1] >= len(data):
                raise sd.CallbackStop

        self.stream = sd.RawOutputStream(
            samplerate=48000, channels=1, dtype="int16", callback=pull
        )
        self.stream.start()

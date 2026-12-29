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


MIC_DISABLED = '__kiwi_app_only__'


class RecordingStopError(RuntimeError):
    pass


class PCMDownsampler:
    """Continuous 48 kHz -> 16 kHz conversion with antialias FIR.

    Keep filter state and decimator phase across packets, including packet
    lengths not divisible by three. Input is mono float samples (stereo is
    averaged by the caller). Reset on pause/resume to avoid paused audio bleed.
    """
    taps = 63
    _n = np.arange(taps) - (taps - 1) / 2
    _h = 2 * (7200/48000) * np.sinc(2 * (7200/48000) * _n) * np.hamming(taps)
    _h = (_h / _h.sum()).astype(np.float32)

    def __init__(self):
        self.reset()

    def reset(self):
        self.history = np.zeros(self.taps-1,dtype=np.float32)
        self.phase = 0

    def feed(self, x):
        x = np.asarray(x,dtype=np.float32).reshape(-1)
        if not len(x):return np.empty(0,dtype='<i2')
        all_x = np.concatenate((self.history,x))
        y = np.convolve(all_x,self._h,mode='valid')
        first = (2-self.phase)%3
        self.phase = (self.phase+len(x))%3
        self.history = all_x[-(self.taps-1):].copy()
        return np.rint(y[first::3]).clip(-32768,32767).astype('<i2')


class Recorder:
    def __init__(self, folder):
        self.folder = folder
        self.state = C.c_long()
        self.files = {}
        self.level = [0.0, 0.0]
        self.lock = threading.RLock()
        self.paused = True
        self.start_time = 0
        self.offset = 0
        self.error = ''
        self.mic = None
        self.thread = None
        self.last = [0, 0]
        self.pid = None
        self.has_mic = True
        self._stop_requested = False
        self._started = False
        self.stopped = False
        self._resamplers = [PCMDownsampler(),PCMDownsampler()]

    def elapsed(self):
        return self.offset + (0 if self.paused else time.monotonic() - self.start_time)

    def pause(self):
        with self.lock:
            if self._stop_requested:return
            self.offset = self.elapsed()
            self.start_time = time.monotonic()
            self.paused = not self.paused
            for r in self._resamplers:r.reset()
            self.level=[0.0,0.0]

    def store(self, i, x):
        with self.lock:
            if self.paused or self._stop_requested:
                return
            f = self.files.get(i)
            if f is None or f.closed:return
            # Pad real gaps to keep streams aligned; do not throw away valid
            # recorded samples merely because the callback arrives early.
            gap = int(self.elapsed() * 16000) - f.tell() // 2 - len(x)
            if gap > 1200:
                f.seek(gap * 2, 1)
            if not len(x):
                return
            self.level[i] = float(np.max(np.abs(x.astype('i4')))) / 32768
            if self.level[i] > 0.003:
                self.last[i] = self.elapsed()
            block=x.astype('<i2',copy=False).tobytes()
            if f.write(block)!=len(block):
                raise OSError('Неполная запись аудио на диск')

    def _store_pcm48(self, i, mono):
        with self.lock:
            if self.paused or self._stop_requested:return
            x=self._resamplers[i].feed(mono)
            self.store(i,x)

    def start(self, pid, mic):
        if self._stop_requested or self.files or self.thread:
            raise RuntimeError('Эта запись уже открыта')
        self.pid = int(pid)
        self.has_mic = mic != MIC_DISABLED
        # Open no microphone unless the user selected the ordinary mic mode.
        # Never silently fall back to app-only on a failed mic.
        if self.has_mic:
            import sounddevice as sd
            try:
                sd.check_input_settings(device=mic,samplerate=48000,channels=1,dtype='int16')
            except Exception as e:
                raise RuntimeError('Микрофон недоступен. Выберите другой или явно режим «Только приложение».') from e
        try:
            for i,name in enumerate(['mic.raw','app.raw']):
                # Refuse accidental overwrite if a previous recording exists.
                self.files[i]=(self.folder/name).open('xb',buffering=0)
            cb = C.CFUNCTYPE(None, C.c_void_p, C.c_uint32)

            @cb
            def push(buf, n):
                try:
                    with self.lock:
                        if self.state.value==1 and not self._started and not self._stop_requested:
                            self._started=True;self.start_time=time.monotonic();self.paused=False
                    if not n:return
                    if buf:
                        x=np.frombuffer(C.string_at(buf,n*4),'<i2').reshape(-1,2).mean(axis=1)
                    else:
                        # WASAPI flags silence explicitly; retain its duration.
                        x=np.zeros(n,dtype=np.float32)
                    self._store_pcm48(1,x)
                except Exception as e:
                    self.error=f'Запись приложения: {e}'

            def run():
                try:
                    lib=C.CDLL(str(BASE/'loop.dll'))
                    lib.capture.argtypes=[C.c_uint32,C.POINTER(C.c_long),cb]
                    lib.capture.restype=C.c_long
                    hr=lib.capture(self.pid,C.byref(self.state),push)
                    if hr<0 and not self._stop_requested:
                        self.error=f'Windows WASAPI: 0x{hr&0xffffffff:08X}'
                except Exception as e:
                    if not self._stop_requested:self.error=str(e)

            def mic_cb(data, frames, when, status):
                try:
                    if status:
                        self.error='Микрофон: пропуск аудиоданных ('+str(status)+')'
                    self._store_pcm48(0,np.frombuffer(data,'<i2'))
                except Exception as e:
                    self.error=f'Запись микрофона: {e}'

            if self.has_mic:
                self.mic=sd.RawInputStream(device=mic,samplerate=48000,channels=1,dtype='int16',blocksize=960,callback=mic_cb)
                self.mic.start()
            self.thread=threading.Thread(target=run,daemon=True)
            self.thread.start()
            for _ in range(220):
                if self.state.value==1:
                    with self.lock:
                        if not self._started:
                            self._started=True;self.start_time=time.monotonic();self.paused=False
                    return
                if self.error or not self.thread.is_alive():break
                time.sleep(0.05)
            raise RuntimeError(self.error or 'Нет ответа WASAPI')
        except Exception:
            # Preserve the original start exception, but always request a
            # bounded shutdown. The caller retains the Recorder if cleanup
            # is incomplete and offers the user to retry stop.
            try:self.stop()
            except RecordingStopError:pass
            raise

    def stop(self):
        """Stop is safe to retry and never truncates recorded data.

        Block callbacks first, then attempt every cleanup operation even if
        another fails. Keep unresolved handles visible to the caller; return
        only after successful cleanup or raise a recoverable stop error.
        """
        errs=[]
        with self.lock:
            if self.stopped:return
            if not self.paused:
                self.offset=self.elapsed();self.paused=True
            self._stop_requested=True
            self.state.value=2
            self.level=[0.0,0.0]
        if self.mic is not None:
            stream=self.mic
            try:
                if stream.active:stream.stop()
            except Exception as e:
                errs.append('остановка микрофона: '+str(e))
                try:stream.abort()
                except Exception:pass
            try:
                stream.close();self.mic=None
            except Exception as e:errs.append('закрытие микрофона: '+str(e))
        if self.thread is not None:
            try:
                self.thread.join(3)
                if self.thread.is_alive():errs.append('захват приложения ещё завершается')
                else:self.thread=None
            except Exception as e:errs.append('захват приложения: '+str(e))
        with self.lock:
            for f in self.files.values():
                if f.closed:continue
                try:f.flush();os.fsync(f.fileno())
                except Exception as e:errs.append('сохранение дорожки: '+str(e))
                try:f.close()
                except Exception as e:errs.append('закрытие дорожки: '+str(e))
            # Preserve captured bytes even if monotonic duration is shorter.
            # Pad only after clean closure, for a real started recording.
            closed=all(f.closed for f in self.files.values())
            self.stopped=self.mic is None and self.thread is None and closed
            if self.stopped and self._started and not errs:
                paths=[self.folder/n for n in ('mic.raw','app.raw')]
                try:
                    lengths=[p.stat().st_size for p in paths if p.is_file()]
                    longest=max([int(self.offset*16000)*2,*lengths])
                    # No shrinking (even after clock glitches or final packets).
                    for p in paths:
                        if p.is_file() and p.stat().st_size<longest:
                            with p.open('ab') as out:
                                out.truncate(longest);out.flush();os.fsync(out.fileno())
                    self.offset=max(self.offset,longest//2/16000)
                except OSError as e:errs.append('выравнивание дорожек: '+str(e))
        if errs:
            self.error='; '.join(errs)
            raise RecordingStopError(self.error)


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

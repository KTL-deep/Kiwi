"""Run on the two WAV examples in the unpacked Russian model archive."""

import sys
from engine import *

tracks = []
for final in [False, True]:
    asr = model(final)
    for f in sorted(Path(sys.argv[1]).glob("*.wav")):
        with wave.open(str(f)) as w:
            assert w.getframerate() == 16000 and w.getnchannels() == 1
            x = np.frombuffer(w.readframes(w.getnframes()), "<i2")
        if not final:
            tracks.append(x)
        t = time.perf_counter()
        text = transcribe(asr, x.astype("f") / 32768)
        print(final, len(x) / 16000, time.perf_counter() - t, text)
with tempfile.TemporaryDirectory() as td:
    p = Path(td)
    np.concatenate(tracks * 2).tofile(p / "app.raw")
    tracks[-1].tofile(p / "mic.raw")
    for count in [-1, 2]:
        print(finalize(p, dict(speakers=count), print))

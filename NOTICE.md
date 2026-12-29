Kiwi 0.2.0-alpha · experimental Windows build

CPython 3.11.9 (PSF), NumPy (BSD), psutil (BSD), sounddevice and PortAudio (MIT), cffi (MIT), pycparser (BSD), sherpa-onnx (Apache 2.0), ONNX Runtime (MIT). See accompanying licenses and distribution metadata in runtime.
Qt, PySide6 and Shiboken 6.8.3 are dynamically loaded under LGPL v3. Users may replace the libraries and debug modifications. Sources:
https://download.qt.io/archive/qt/6.8/6.8.3/single/
https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.8.3-src/
https://github.com/k2-fsa/sherpa-onnx/tree/v1.12.29
https://github.com/microsoft/onnxruntime/tree/v1.23.2
https://github.com/PortAudio/portaudio/tree/v19.7.0
Optional models downloaded separately from upstream. See RESEARCH.md in the source distribution. Qwen 2.5 3B uses the Qwen Research license. Review upstream terms before use.

Exact Windows wheels (including transitive `shiboken6` and `sherpa-onnx-core`) are recorded in `wheel-manifest.json` and `requirements-win-lock.txt`. Runtime carries wheel distribution license metadata, CPython license, LGPL-3/GPL-3 texts and official ONNX Runtime v1.23.2 MIT license and third-party notices under `licenses/`. The PortAudio wheel reports 19.7.0-devel with unknown revision; the upstream v19.7.0 notice is retained, and the wheel itself is pinned by exact SHA-256. Qt and PySide6 sources are linked above; combined license compliance and application license selection require confirmation before stable publication. This notice does not itself grant a new license to the Kiwi application.

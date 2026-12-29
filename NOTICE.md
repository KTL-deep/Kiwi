Kiwi 0.3.0 · Windows release

CPython 3.11.9 (PSF), NumPy (BSD), psutil (BSD), sounddevice and PortAudio (MIT), cffi (MIT), pycparser (BSD), sherpa-onnx (Apache 2.0), ONNX Runtime (MIT). See accompanying licenses and distribution metadata in runtime.
Qt, PySide6 and Shiboken 6.8.3 are dynamically loaded under LGPL v3. Users may replace the libraries and debug modifications. Sources:
https://download.qt.io/archive/qt/6.8/6.8.3/single/
https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.8.3-src/
https://github.com/k2-fsa/sherpa-onnx/tree/v1.12.29
https://github.com/microsoft/onnxruntime/tree/v1.23.2
https://github.com/PortAudio/portaudio/tree/v19.7.0
Optional models downloaded separately from upstream. See RESEARCH.md in the source distribution. Qwen 2.5 3B uses the Qwen Research license. Review upstream terms before use.

Exact Windows wheels (including transitive `shiboken6` and `sherpa-onnx-core`) are recorded in `wheel-manifest.json` and `requirements-win-lock.txt`. Runtime carries wheel distribution license metadata, CPython license, LGPL-3/GPL-3 texts and official ONNX Runtime v1.23.2 MIT license and third-party notices under `licenses/`. The PortAudio wheel reports 19.7.0-devel with unknown revision; the upstream v19.7.0 notice is retained, and the wheel itself is pinned by exact SHA-256. Qt and PySide6 sources are linked above; The upstream licenses continue to apply to the bundled libraries. The application source is provided for inspection/build verification; no new application license is granted. This notice does not itself grant a new license to the Kiwi application.

Optional experimental Russian-only ASR: GigaAM-v3 RNNT (plain, INT8 ONNX
conversion), GigaChat Team, MIT. Weights are not included in the installer
or portable archive. If explicitly requested inside Kiwi, it downloads
four pinned files from the following revision (229,343,109 bytes total);
see the exact file SHA-256 values in `model_manifest.json`.

Upstream model and code: https://huggingface.co/ai-sage/GigaAM-v3 and https://github.com/salute-developers/GigaAM
Verified ONNX conversion: https://huggingface.co/csukuangfj/sherpa-onnx-nemo-transducer-giga-am-v3-russian-2025-12-16/tree/0424d62637b37d8b7b1eb0f75a04d78dec55fdcc
Exact accompanying MIT notice: `licenses/gigaam-v3-MIT.txt`. No new project license
is implied. All recognition is local once the optional weights are installed.

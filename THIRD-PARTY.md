# Third-party software and models

O-jarvis's own code is under the [MIT license](./LICENSE). The packages it ships and the models it downloads keep their own licenses.

## Bundled in the `.deb` and the AppImage

| Component | License | Use in O-jarvis |
|---|---|---|
| [edge-tts](https://github.com/rany2/edge-tts) | LGPL-3.0-only (some files MIT) | Jarvis's voice, read by Microsoft Edge's online service |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper), [CTranslate2](https://github.com/OpenNMT/CTranslate2) | MIT | Speech to text on the PC |
| [openWakeWord](https://github.com/dscripka/openWakeWord) | Apache-2.0 | Wake word (« Hey Jarvis ») |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime) | MIT | Runs the wake word, speech detection and memory models on the CPU |
| [Playwright](https://github.com/microsoft/playwright-python) | Apache-2.0 | Jarvis's own browser |
| [PyAV](https://github.com/PyAV-Org/PyAV) | BSD-3-Clause | Audio decoding |
| [PyInstaller](https://github.com/pyinstaller/pyinstaller) bootloader | GPL-2.0-or-later with the PyInstaller exception | Starts the bundled engine |

edge-tts is used unmodified. Since the complete source code and the build recipe ([`engine/packaging/`](./engine/packaging)) are public in this repository, anyone can rebuild the engine with their own version of it, as the LGPL-3.0 allows. The other Python dependencies are listed with their versions in [`engine/uv.lock`](./engine/uv.lock).

## Models downloaded at first use

| Model | License |
|---|---|
| [EmbeddingGemma 2](https://huggingface.co/google/embeddinggemma-2), text part ([q4 ONNX version](https://huggingface.co/onnx-community/embeddinggemma-2-ONNX) by onnx-community): memory search by meaning | Apache 2.0, with Google's [Gemma Prohibited Use Policy](https://ai.google.dev/gemma/prohibited_use_policy) |

Every other model downloaded from Réglages › Modèles locaux keeps the license shown on its own page. Muse Spark, Muse Spark Open, Muse Wonder and SAM 3.1 are called through APIs and follow their providers' terms; so do Edge's voices and, when you choose them, Groq and Cartesia.

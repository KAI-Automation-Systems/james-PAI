"""Speech-to-text — local, offline transcription via faster-whisper.

James hears Kevin through this module. Audio captured by ``voice/voice_loop.py``
(a float32 mono 16 kHz numpy array) is transcribed entirely on-device — nothing
leaves the machine.

Design notes / hardware constraints
-----------------------------------
- Runs on a Snapdragon X Plus (ARM) under x64-emulated Python 3.14.
- ``faster-whisper`` (CTranslate2 backend) runs on CPU and works under x64
  emulation. Models are downloaded once to the HuggingFace cache, then served
  fully offline.
- Default model is ``base`` (good accuracy / ~1-3s latency). Configurable via
  the ``STT_MODEL`` env var; ``small`` or ``large-v3-turbo`` only if the machine
  keeps up.
- Language is hinted to Dutch (``nl``) by default since James mostly hears Kevin
  speak Dutch; German (``de``) is the secondary language. Override via
  ``STT_LANGUAGE`` (set it empty to let Whisper auto-detect).

FALLBACK
--------
If ``faster-whisper`` cannot be installed under x64 emulation on ARM Windows
(CTranslate2 wheel issues), the documented fallback is the pure-Python
``openai-whisper`` package::

    pip install openai-whisper
    import whisper
    model = whisper.load_model("base")
    result = model.transcribe(audio, language="nl")
    text = result["text"]

That path is slower but has no native CTranslate2 dependency. Swap the
``_load_model`` / ``transcribe`` bodies below if needed.
"""

from __future__ import annotations

import io
import os
import sys
import threading
from pathlib import Path

STT_MODEL = os.getenv("STT_MODEL", "base").strip() or "base"
# Empty STT_LANGUAGE => auto-detect. Default to Dutch; German is the secondary.
STT_LANGUAGE = os.getenv("STT_LANGUAGE", "nl").strip()
# CPU under x64 emulation: int8 keeps memory + latency low on 16GB ARM.
STT_COMPUTE_TYPE = os.getenv("STT_COMPUTE_TYPE", "int8").strip() or "int8"

_model = None
_model_lock = threading.Lock()


def _load_model():
    """Lazily load (and cache) the faster-whisper model. Loaded once."""
    global _model
    if _model is not None:
        return _model
    with _model_lock:
        if _model is not None:
            return _model
        from faster_whisper import WhisperModel

        print(
            f"[stt] Loading faster-whisper model '{STT_MODEL}' "
            f"(compute_type={STT_COMPUTE_TYPE})…",
            file=sys.stderr,
        )
        try:
            _model = WhisperModel(STT_MODEL, device="cpu", compute_type=STT_COMPUTE_TYPE)
        except Exception as exc:
            # config.py sets HF_HUB_OFFLINE=1 to lock the embedding stack to its
            # local cache. On the very first voice run the Whisper weights are
            # not cached yet, so that flag blocks the one-time download. Retry
            # once with the offline flags lifted to fetch the weights; after
            # this they live in the HF cache and every later run is fully offline.
            print(f"[stt] Initial load failed ({exc}); attempting one-time model download…", file=sys.stderr)
            _saved = {k: os.environ.get(k) for k in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")}
            os.environ["HF_HUB_OFFLINE"] = "0"
            os.environ["TRANSFORMERS_OFFLINE"] = "0"
            try:
                _model = WhisperModel(STT_MODEL, device="cpu", compute_type=STT_COMPUTE_TYPE)
            finally:
                for _k, _v in _saved.items():
                    if _v is None:
                        os.environ.pop(_k, None)
                    else:
                        os.environ[_k] = _v
        print("[stt] Model ready.", file=sys.stderr)
        return _model


def transcribe(audio_bytes_or_path) -> str:
    """Transcribe an utterance to text.

    Accepts:
    - a ``numpy.ndarray`` of float32 mono samples at 16 kHz (preferred — this is
      what ``voice_loop`` provides),
    - a path (``str`` / ``pathlib.Path``) to an audio file,
    - raw ``bytes`` of an encoded audio file (e.g. WAV).

    Returns the transcript as a stripped string, or an empty string on silence,
    empty input, or any failure (never raises — the voice loop must keep running).
    """
    try:
        audio = _coerce_audio(audio_bytes_or_path)
        if audio is None:
            return ""

        model = _load_model()
        language = STT_LANGUAGE or None
        segments, _info = model.transcribe(
            audio,
            language=language,
            vad_filter=True,
            beam_size=5,
        )
        text = " ".join(segment.text.strip() for segment in segments).strip()
        return text
    except Exception as exc:  # never crash the voice loop
        print(f"[stt] Transcription failed: {exc}", file=sys.stderr)
        return ""


def _coerce_audio(audio_bytes_or_path):
    """Normalise the input into something faster-whisper can decode."""
    if audio_bytes_or_path is None:
        return None

    # numpy array of samples (preferred path from the voice loop).
    try:
        import numpy as np

        if isinstance(audio_bytes_or_path, np.ndarray):
            if audio_bytes_or_path.size == 0:
                return None
            return audio_bytes_or_path.astype("float32")
    except ImportError:
        pass

    # Filesystem path.
    if isinstance(audio_bytes_or_path, (str, Path)):
        path = Path(audio_bytes_or_path)
        if not path.is_file():
            return None
        return str(path)

    # Raw encoded bytes (e.g. WAV) -> file-like for the av/ffmpeg decoder.
    if isinstance(audio_bytes_or_path, (bytes, bytearray)):
        if not audio_bytes_or_path:
            return None
        return io.BytesIO(bytes(audio_bytes_or_path))

    return None

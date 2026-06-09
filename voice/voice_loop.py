"""Voice loop — orchestrates the mic -> STT -> James pipeline -> TTS cycle.

This is purely an input/output layer. It captures Kevin's speech from the
microphone, transcribes it locally (``voice/stt.py``), POSTs the transcript to
the SAME ``/chat`` endpoint the browser UI uses, then speaks James' reply aloud
(``voice/tts.py``). Routing, agents, tools and memory are untouched.

Key properties
--------------
- Runs in a background daemon thread; never blocks FastAPI.
- Voice activity detection is a simple RMS energy threshold — no dedicated VAD
  library, for portability on Snapdragon X ARM under x64 emulation.
- Uses a distinct ``chat_id`` ("0") so it shares the pipeline with, but never
  interferes with, the browser UI ("default").
- While transcribing / thinking / speaking, incoming mic audio is dropped so
  James never transcribes his own TTS output.
- All audio processing happens in Python. The browser never touches the mic.
"""

from __future__ import annotations

import os
import sys
import math
import queue
import platform
import threading
import traceback
from collections import deque

import numpy as np
import requests


def _import_sounddevice():
    """Import sounddevice, working around ARM-Windows x64 emulation.

    On Snapdragon X ARM, ``platform.machine()`` returns ``ARM64`` even when the
    Python process is x64-emulated. sounddevice then tries to load the
    (non-existent) ``libportaudioarm64.dll`` and fails. The amd64 wheel ships
    ``libportaudio64bit.dll`` — the correct DLL for our emulated x64 process —
    so we temporarily make ``platform.machine()`` report ``AMD64`` for the
    duration of the import to select that x64 binary.
    """
    needs_patch = (
        platform.system() == "Windows"
        and platform.machine().lower() in ("arm64", "aarch64")
    )
    original_machine = platform.machine
    if needs_patch:
        platform.machine = lambda: "AMD64"
    try:
        import sounddevice as _sd

        return _sd
    finally:
        if needs_patch:
            platform.machine = original_machine


sd = _import_sounddevice()

import config
from voice import stt, tts

# --- Tunables (overridable via .env) -----------------------------------------
SAMPLE_RATE = int(os.getenv("VOICE_SAMPLE_RATE", "16000"))
BLOCK_SECONDS = 0.1                      # VAD granularity
BLOCK_SIZE = int(SAMPLE_RATE * BLOCK_SECONDS)
# RMS (float32 [-1, 1]) above this counts as speech. Tune to the mic/room.
RMS_THRESHOLD = float(os.getenv("VOICE_RMS_THRESHOLD", "0.015"))
# Sustained speech needed to START an utterance, and silence to END it.
SPEECH_START_SECONDS = 0.5
SILENCE_END_SECONDS = 1.5
START_BLOCKS = max(1, math.ceil(SPEECH_START_SECONDS / BLOCK_SECONDS))
END_BLOCKS = max(1, math.ceil(SILENCE_END_SECONDS / BLOCK_SECONDS))
PREROLL_BLOCKS = 5                       # keep audio just before the trigger
# Guard against runaway captures (e.g. constant background noise).
MAX_UTTERANCE_SECONDS = 30.0

CHAT_URL = f"http://127.0.0.1:{config.JAMES_PORT}/chat"
VOICE_CHAT_ID = os.getenv("VOICE_CHAT_ID", "0")
CHAT_TIMEOUT = float(os.getenv("VOICE_CHAT_TIMEOUT", "120"))


def is_enabled() -> bool:
    """Read VOICE_ENABLED from the environment (default false)."""
    return os.getenv("VOICE_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")


class VoiceController:
    """Owns the background capture thread and exposes start/stop/status."""

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._processing = threading.Event()   # set while STT/chat/TTS runs
        self._audio_q: "queue.Queue[np.ndarray]" = queue.Queue()
        self._lock = threading.Lock()
        self._last_transcript = ""

    # -- lifecycle ------------------------------------------------------------
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        """Start the capture thread if not already running. Returns running state."""
        with self._lock:
            if self.is_running():
                return True
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="james-voice-loop", daemon=True
            )
            self._thread.start()
            return True

    def stop(self, timeout: float = 3.0) -> None:
        with self._lock:
            self._stop.set()
            thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None

    def status(self) -> dict:
        return {
            "enabled": is_enabled(),
            "running": self.is_running(),
            "engine": tts.ACTIVE_ENGINE,
            "stt_model": stt.STT_MODEL,
            "language": stt.STT_LANGUAGE or "auto",
            "last_transcript": self._last_transcript,
        }

    # -- audio capture --------------------------------------------------------
    def _audio_callback(self, indata, frames, time_info, status) -> None:
        if status:
            print(f"[voice] input status: {status}", file=sys.stderr)
        # Drop audio captured while James is transcribing/thinking/speaking so
        # he never hears himself.
        if self._processing.is_set():
            return
        self._audio_q.put(indata[:, 0].copy())

    def _drain_queue(self) -> None:
        try:
            while True:
                self._audio_q.get_nowait()
        except queue.Empty:
            pass

    def _run(self) -> None:
        print("[voice] Voice loop started", file=sys.stderr)
        try:
            try:
                stream = sd.InputStream(
                    samplerate=SAMPLE_RATE,
                    channels=1,
                    dtype="float32",
                    blocksize=BLOCK_SIZE,
                    callback=self._audio_callback,
                )
            except Exception as exc:
                print(
                    f"[voice] Failed to open InputStream "
                    f"(samplerate={SAMPLE_RATE}, blocksize={BLOCK_SIZE}): {exc}",
                    file=sys.stderr,
                )
                traceback.print_exc()
                raise
            with stream:
                self._capture_loop()
        except Exception as exc:
            print(f"[voice] Voice loop stopped (audio error): {exc}", file=sys.stderr)
            traceback.print_exc()
        finally:
            print("[voice] Voice loop ended", file=sys.stderr)

    def _capture_loop(self) -> None:
        preroll: deque[np.ndarray] = deque(maxlen=PREROLL_BLOCKS)
        voiced: list[np.ndarray] = []
        in_speech = False
        speech_run = 0
        silence_run = 0
        max_blocks = int(MAX_UTTERANCE_SECONDS / BLOCK_SECONDS)

        while not self._stop.is_set():
            try:
                block = self._audio_q.get(timeout=0.5)
            except queue.Empty:
                continue

            rms = float(np.sqrt(np.mean(np.square(block)))) if block.size else 0.0
            is_voice = rms > RMS_THRESHOLD

            if not in_speech:
                preroll.append(block)
                if is_voice:
                    speech_run += 1
                    if speech_run >= START_BLOCKS:
                        in_speech = True
                        voiced = list(preroll)
                        silence_run = 0
                else:
                    speech_run = 0
                continue

            # In speech: accumulate until trailing silence ends the utterance.
            voiced.append(block)
            if is_voice:
                silence_run = 0
            else:
                silence_run += 1
                if silence_run >= END_BLOCKS:
                    self._handle_utterance(np.concatenate(voiced))
                    in_speech = False
                    speech_run = 0
                    silence_run = 0
                    voiced = []
                    preroll.clear()

            if len(voiced) >= max_blocks:
                self._handle_utterance(np.concatenate(voiced))
                in_speech = False
                speech_run = 0
                silence_run = 0
                voiced = []
                preroll.clear()

    # -- pipeline -------------------------------------------------------------
    def _handle_utterance(self, audio: np.ndarray) -> None:
        """STT -> /chat -> TTS for one captured utterance."""
        self._processing.set()
        try:
            transcript = stt.transcribe(audio)
            if not transcript.strip():
                print("[voice] (no speech transcribed)", file=sys.stderr)
                return
            self._last_transcript = transcript
            print(f"[voice] Transcription: {transcript}", file=sys.stderr)

            reply = self._ask_james(transcript)
            if not reply:
                return
            print(f"[voice] James: {reply}", file=sys.stderr)
            tts.speak(reply)
        except Exception as exc:
            print(f"[voice] Utterance handling failed: {exc}", file=sys.stderr)
            traceback.print_exc()
        finally:
            # Discard anything captured during processing, then resume listening.
            self._drain_queue()
            self._processing.clear()

    def _ask_james(self, message: str) -> str:
        """POST the transcript to the existing /chat endpoint; return reply text."""
        try:
            resp = requests.post(
                CHAT_URL,
                json={"message": message, "chat_id": VOICE_CHAT_ID, "language": "nl"},
                timeout=CHAT_TIMEOUT,
            )
            resp.raise_for_status()
            data = resp.json()
            return str(data.get("response") or "").strip()
        except Exception as exc:
            print(f"[voice] /chat request failed: {exc}", file=sys.stderr)
            return ""


# --- Module-level singleton + helpers ----------------------------------------
_controller: VoiceController | None = None


def get_controller() -> VoiceController:
    global _controller
    if _controller is None:
        _controller = VoiceController()
    return _controller


def start_voice_loop() -> bool:
    """Start the voice loop only if VOICE_ENABLED. Returns True if running."""
    if not is_enabled():
        print("[voice] VOICE_ENABLED is false — voice loop not started.", file=sys.stderr)
        return False
    return get_controller().start()


def stop_voice_loop() -> None:
    get_controller().stop()


def voice_status() -> dict:
    return get_controller().status()


def set_voice_enabled(enabled: bool) -> dict:
    """Persist VOICE_ENABLED to .env and start/stop the loop accordingly."""
    _persist_env_flag("VOICE_ENABLED", "true" if enabled else "false")
    os.environ["VOICE_ENABLED"] = "true" if enabled else "false"
    controller = get_controller()
    if enabled:
        controller.start()
    else:
        controller.stop()
    return controller.status()


def _persist_env_flag(key: str, value: str) -> None:
    """Set ``key=value`` in the project .env, preserving the rest of the file."""
    env_path = config.PROJECT_ROOT / ".env"
    line = f"{key}={value}"
    try:
        if env_path.is_file():
            existing = env_path.read_text(encoding="utf-8").splitlines()
        else:
            existing = []
        replaced = False
        out: list[str] = []
        for raw in existing:
            stripped = raw.strip()
            if stripped.startswith(f"{key}=") or stripped.startswith(f"{key} ="):
                out.append(line)
                replaced = True
            else:
                out.append(raw)
        if not replaced:
            if out and out[-1].strip():
                out.append("")
            out.append("# --- Voice interface ---")
            out.append(line)
        env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
    except Exception as exc:
        print(f"[voice] Could not persist {key} to .env: {exc}", file=sys.stderr)

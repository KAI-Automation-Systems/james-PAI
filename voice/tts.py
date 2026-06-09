"""Text-to-speech — local, offline spoken replies for James.

``speak(text)`` synthesises and plays the given text and BLOCKS until playback
finishes, so the voice loop never advances (or starts listening again) while
James is still talking.

Engines
-------
- **pyttsx3** (primary): zero install beyond pip, zero latency, fully offline,
  uses the Windows SAPI5 voices. This is the reliable baseline on Snapdragon X
  ARM under x64 emulation.
- **Chatterbox TTS** (optional, higher quality): attempted at import time. If it
  imports and initialises without a CUDA / AVX2 failure, James uses it. On any
  ImportError or init error we fall back to pyttsx3 silently. The active engine
  is logged once at startup.

All text is cleaned (markdown, emoji, ``<<MARKER>>`` patterns removed) before it
reaches the synthesiser so James speaks clean prose only.
"""

from __future__ import annotations

import os
import re
import sys
import threading

TTS_ENGINE_PREF = os.getenv("TTS_ENGINE", "pyttsx3").strip().lower() or "pyttsx3"
# Optional preferred SAPI5 voice substring (e.g. "Frank", "Hedda", "Dutch").
TTS_VOICE = os.getenv("TTS_VOICE", "").strip()

# Guards pyttsx3, which is not safe to drive from multiple threads at once.
_speak_lock = threading.Lock()

# Active engine label for status reporting: "chatterbox" | "pyttsx3" | "none".
ACTIVE_ENGINE = "none"

# --- Chatterbox (optional) ---------------------------------------------------
_chatterbox_model = None


def _try_init_chatterbox() -> bool:
    """Attempt to import + initialise Chatterbox. Returns True on success."""
    global _chatterbox_model
    if TTS_ENGINE_PREF == "pyttsx3":
        return False  # explicitly pinned to pyttsx3
    try:
        from chatterbox.tts import ChatterboxTTS  # type: ignore

        # CPU device: avoid CUDA so it works under x64 emulation on ARM.
        _chatterbox_model = ChatterboxTTS.from_pretrained(device="cpu")
        return True
    except Exception as exc:  # ImportError, CUDA/AVX2 failures, anything
        print(f"[tts] Chatterbox unavailable, falling back to pyttsx3: {exc}", file=sys.stderr)
        _chatterbox_model = None
        return False


# --- Text cleaning -----------------------------------------------------------
# Complete James markers like <<SAVE:{…}>>, <<CRM_LOG:{…}>>, <<GENDOC:{…}>>.
_MARKER_RE = re.compile(r"<<.*?>>", re.DOTALL)
# Residual marker brackets (model sometimes omits the closing >>).
_MARKER_RESIDUAL_RE = re.compile(r"<<|>>")
_CODE_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`]*)`")
_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE)
_BOLD_ITALIC_RE = re.compile(r"[*_]{1,3}")
_BULLET_RE = re.compile(r"^\s*[-*•]\s+", re.MULTILINE)
# Broad emoji / pictographic ranges + common symbols James emits (⚠️ 🔔 📅 💰 ✓ …).
_EMOJI_RE = re.compile(
    "[" 
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F000-\U0001F0FF"
    "\U00002190-\U000021FF"
    "\U00002B00-\U00002BFF"
    "\U0000FE00-\U0000FE0F"
    "\U00002000-\U0000206F"
    "\u2713\u2714\u2717\u2718"
    "]",
    flags=re.UNICODE,
)


def clean_text(text: str) -> str:
    """Strip markdown, emoji and ``<<MARKER>>`` patterns for clean speech."""
    if not text:
        return ""
    s = text
    s = _CODE_FENCE_RE.sub(" ", s)
    s = _MARKER_RE.sub(" ", s)
    s = _MARKER_RESIDUAL_RE.sub(" ", s)
    s = _LINK_RE.sub(r"\1", s)            # keep link label, drop URL
    s = _INLINE_CODE_RE.sub(r"\1", s)
    s = _HEADING_RE.sub("", s)
    s = _BULLET_RE.sub("", s)
    s = _BOLD_ITALIC_RE.sub("", s)
    s = _EMOJI_RE.sub("", s)
    # Collapse leftover whitespace.
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{2,}", "\n", s)
    return s.strip()


# --- pyttsx3 -----------------------------------------------------------------
def _speak_pyttsx3(text: str) -> None:
    """Speak via pyttsx3, blocking until playback completes.

    A fresh engine is created per call: on Windows SAPI5 a long-lived engine can
    hang after the first ``runAndWait()``, so a per-utterance engine is the most
    robust pattern.
    """
    import pyttsx3

    engine = pyttsx3.init()
    try:
        voices = list(engine.getProperty("voices"))
    except Exception:
        voices = []

    chosen_id = None
    if voices:
        preferred = ("nl", "dutch", "en-us", "english")
        blocked = ("de", "german", "deutsch")

        def _is_blocked(hay: str) -> bool:
            return any(b in hay for b in blocked)

        # 1) Honour an explicit TTS_VOICE override if it matches a voice.
        if TTS_VOICE:
            for voice in voices:
                haystack = f"{voice.name} {voice.id}".lower()
                if TTS_VOICE.lower() in haystack:
                    chosen_id = voice.id
                    break
        # 2) Prefer a Dutch/English voice. Checked first so a Dutch/English
        #    voice is never rejected by the German guard (e.g. "Desktop").
        if chosen_id is None:
            for voice in voices:
                haystack = f"{voice.name} {voice.id}".lower()
                if any(p in haystack for p in preferred):
                    chosen_id = voice.id
                    break
        # 3) Otherwise take the first voice that is NOT a German one.
        if chosen_id is None:
            for voice in voices:
                haystack = f"{voice.name} {voice.id}".lower()
                if not _is_blocked(haystack):
                    chosen_id = voice.id
                    break
        # 4) Fall back to the first available voice.
        if chosen_id is None:
            chosen_id = voices[0].id

    if chosen_id is not None:
        try:
            engine.setProperty("voice", chosen_id)
        except Exception:
            pass
    try:
        engine.setProperty("rate", 170)
    except Exception:
        pass
    engine.say(text)
    engine.runAndWait()
    try:
        engine.stop()
    except Exception:
        pass


def _speak_chatterbox(text: str) -> None:
    """Speak via Chatterbox, blocking until playback completes."""
    import sounddevice as sd

    wav = _chatterbox_model.generate(text)
    sample_rate = getattr(_chatterbox_model, "sr", 24000)
    # Chatterbox returns a torch tensor; move to a 1-D numpy float32 array.
    try:
        data = wav.squeeze().detach().cpu().numpy()
    except AttributeError:
        data = wav
    sd.play(data, samplerate=sample_rate)
    sd.wait()  # block until playback finishes


def speak(text: str) -> None:
    """Synthesise and play ``text``, blocking until playback completes.

    Never raises — TTS failure must not break the voice loop.
    """
    cleaned = clean_text(text)
    if not cleaned:
        return
    with _speak_lock:
        try:
            if ACTIVE_ENGINE == "chatterbox" and _chatterbox_model is not None:
                _speak_chatterbox(cleaned)
            else:
                _speak_pyttsx3(cleaned)
        except Exception as exc:
            print(f"[tts] Speech failed: {exc}", file=sys.stderr)


def _select_engine() -> str:
    if _try_init_chatterbox():
        return "chatterbox"
    # Verify pyttsx3 is importable so status is honest.
    try:
        import pyttsx3  # noqa: F401

        return "pyttsx3"
    except Exception as exc:
        print(f"[tts] pyttsx3 unavailable: {exc}", file=sys.stderr)
        return "none"


# Resolve the active engine once at import and log it.
ACTIVE_ENGINE = _select_engine()
print(f"[tts] Active engine: {ACTIVE_ENGINE}", file=sys.stderr)

"""Standalone voice diagnostics — run from project root with .venv active."""
import traceback
import sys

print("Python:", sys.executable)
print("Platform:", sys.platform)

import platform
print("Machine:", platform.machine())

print("\n--- Testing ARM PortAudio patch ---")
needs_patch = (
    platform.system() == "Windows"
    and platform.machine().lower() in ("arm64", "aarch64")
)
print("Patch needed:", needs_patch)
if needs_patch:
    original = platform.machine
    platform.machine = lambda: "AMD64"
    print("Patched machine() ->", platform.machine())

print("\n--- Importing sounddevice ---")
try:
    import sounddevice as sd
    print("sounddevice OK:", sd.__version__)
except Exception as e:
    print("sounddevice FAILED:")
    traceback.print_exc()
    sys.exit(1)
finally:
    if needs_patch:
        platform.machine = original

print("\n--- Listing audio devices ---")
try:
    devices = sd.query_devices()
    print(devices)
    default_in = sd.query_devices(kind='input')
    print("\nDefault input:", default_in['name'])
except Exception as e:
    print("query_devices FAILED:")
    traceback.print_exc()
    sys.exit(1)

print("\n--- Testing InputStream open ---")
import numpy as np
import queue

q = queue.Queue()
def cb(indata, frames, time, status):
    if status:
        print("Status:", status)
    q.put(indata.copy())

try:
    with sd.InputStream(samplerate=16000, channels=1, dtype='float32',
                        blocksize=1600, callback=cb):
        print("InputStream opened OK — recording 2 seconds...")
        import time
        time.sleep(2)
        print("Done. Blocks captured:", q.qsize())
except Exception as e:
    print("InputStream FAILED:")
    traceback.print_exc()
    sys.exit(1)

print("\nAll voice diagnostics passed.")

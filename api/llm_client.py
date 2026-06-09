"""Foundry Local client with automatic port detection.

Microsoft Foundry Local binds to a *dynamic* port on every start. Instead of
hardcoding it, James inspects running processes with psutil, finds the Foundry
inference service, reads its listening TCP port, and verifies the endpoint by
calling the OpenAI-compatible ``/v1/models`` route. The detected URL is cached
in memory and written back to .env so subsequent starts are fast.

All traffic stays on 127.0.0.1 — nothing leaves the machine.
"""

from __future__ import annotations

import asyncio
import sys

import httpx
import psutil
from dotenv import set_key

import config

ENV_PATH = config.PROJECT_ROOT / ".env"

# Process names that indicate a Foundry Local / ONNX inference host is running.
_FOUNDRY_HINTS = ("foundry", "inference.service", "inference.agent", "onnxruntime")

_base_url: str | None = config.FOUNDRY_BASE_URL or None
_async_client = httpx.AsyncClient(timeout=120.0)


def _candidate_ports() -> list[int]:
    """Return listening localhost ports owned by Foundry-like processes."""
    ports: list[int] = []
    for proc in psutil.process_iter(["name", "pid"]):
        name = (proc.info.get("name") or "").lower()
        if not any(hint in name for hint in _FOUNDRY_HINTS):
            continue
        try:
            for conn in proc.net_connections(kind="inet"):
                if conn.status != psutil.CONN_LISTEN:
                    continue
                if conn.laddr and conn.laddr.ip in ("127.0.0.1", "0.0.0.0", "::", "::1"):
                    if conn.laddr.port not in ports:
                        ports.append(conn.laddr.port)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return ports


def _probe(url: str, timeout: float = 3.0) -> bool:
    """Confirm an OpenAI-compatible server answers at ``url`` (e.g. .../v1)."""
    try:
        resp = httpx.get(f"{url}/models", timeout=timeout)
        return resp.status_code == 200
    except Exception:
        return False


def detect_foundry_url(persist: bool = True) -> str | None:
    """Scan processes for the active Foundry endpoint. Returns a /v1 URL."""
    for port in _candidate_ports():
        url = f"http://127.0.0.1:{port}/v1"
        if _probe(url):
            if persist:
                _remember(url)
            return url
    return None


def _remember(url: str) -> None:
    global _base_url
    _base_url = url
    try:
        set_key(str(ENV_PATH), "FOUNDRY_BASE_URL", url)
    except Exception as exc:  # pragma: no cover - .env may be read-only
        print(f"[llm_client] Could not persist FOUNDRY_BASE_URL: {exc}", file=sys.stderr)


def get_base_url(force_detect: bool = False) -> str | None:
    """Return the active Foundry base URL, detecting it if necessary."""
    global _base_url
    if force_detect:
        return detect_foundry_url()
    if _base_url and _probe(_base_url):
        return _base_url
    return detect_foundry_url()


def health() -> dict:
    """Lightweight status snapshot for the /status endpoint and startup logs."""
    url = _base_url
    online = bool(url) and _probe(url)
    if not online:
        url = detect_foundry_url()
        online = url is not None
    return {"online": online, "base_url": url, "model": config.FOUNDRY_MODEL}


async def chat_complete(
    messages: list[dict],
    system_prompt: str,
    temperature: float = 0.7,
    max_tokens: int = 2048,
) -> str:
    """Send a chat completion to Foundry Local, with one auto-redetect retry."""
    base_url = await asyncio.to_thread(get_base_url)
    if not base_url:
        return (
            "James kan Foundry Local niet bereiken. Controleer of de Foundry-service "
            "draait en dat het model is geladen, en probeer het opnieuw."
        )

    payload = {
        "model": config.FOUNDRY_MODEL,
        "messages": [{"role": "system", "content": system_prompt}] + messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }

    for attempt in range(2):
        try:
            resp = await _async_client.post(f"{base_url}/chat/completions", json=payload)
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"]
        except (httpx.ConnectError, httpx.ReadTimeout, httpx.HTTPStatusError) as exc:
            if attempt == 0:
                redetected = await asyncio.to_thread(detect_foundry_url)
                if redetected:
                    print(f"[llm_client] Re-detected Foundry at {redetected}", file=sys.stderr)
                    base_url = redetected
                    continue
            print(f"[llm_client] Chat failed: {exc}", file=sys.stderr)
        except Exception as exc:
            print(f"[llm_client] Unexpected error: {exc}", file=sys.stderr)
            break

    return "James is op dit moment niet beschikbaar. Probeer het zo dadelijk opnieuw."


async def aclose() -> None:
    await _async_client.aclose()

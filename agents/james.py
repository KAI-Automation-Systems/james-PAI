"""James — the orchestrator persona.

This is James' default voice: the COO with oversight across every department.
It draws on persistent strategic memory and the indexed knowledge base.

Unlike the other agents, James is *tool-aware*: a compact tool manifest is
injected into his system prompt and ``handle`` runs a bounded tool-execution
loop. Read-only tools (read_file, list_dir, execute_command) run inline and
their results are fed back to the model; write tools (write_file, append_file)
are never executed here — they return a confirmation request for Kevin to
approve via ``POST /tool/confirm``.
"""

from __future__ import annotations

import asyncio
import json
import re

from agents import build_system_prompt, strategic_memory
from api.llm_client import chat_complete
from memory import rag
from tools import google_workspace, system_tools

NAME = "james"

ROLE_CONTEXT = (
    "Je opereert in je algemene COO-hoedanigheid met overzicht over alle afdelingen: "
    "boekhouding, juridisch, sales, marketing, onboarding en research. "
    "Je helpt Kevin met het runnen van de onderneming: je houdt overzicht, signaleert prioriteiten, "
    "en verwijst waar nodig naar de juiste specialist. "
    "Je bent ook een live proof-of-concept van wat KAI Automation Systems voor klanten bouwt — "
    "houd je antwoorden dus scherp, concreet en bruikbaar."
)

# Compact, readable tool description injected into James' system prompt. This is
# deliberately NOT the full docstrings — just enough for the model to choose a
# tool and emit a well-formed call.
TOOLS_MANIFEST = (
    "Available tools (emit <<TOOL:{...}>> to use one):\n"
    "- read_file(path): Read a file from the local filesystem. Returns text content.\n"
    "- write_file(path, content): Write text to a file. Requires Kevin's confirmation first.\n"
    "- append_file(path, content): Append text to an existing file. Requires confirmation.\n"
    "- list_dir(path): List contents of a directory. Returns names, types, sizes.\n"
    "- execute_command(command): Run a read-only PowerShell command. No delete/rm allowed.\n"
    "- create_calendar_event(summary, start_datetime, end_datetime, description): "
    "Maak een Google Calendar event aan. Datum/tijd in ISO 8601 formaat.\n"
    "- list_upcoming_events(days_ahead): "
    "Haal aankomende agenda-items op. Standaard 7 dagen vooruit.\n"
    "- send_email(to, subject, body): "
    "Verstuur een email via Gmail. ALTIJD eerst bevestiging vragen aan Kevin.\n"
    "- create_draft(to, subject, body): "
    "Maak een Gmail concept aan zonder te versturen.\n"
    "- list_recent_emails(query): "
    "Lees recente emails uit Gmail inbox.\n"
    "- upload_to_drive(local_path, folder_name): "
    "Upload een bestand naar Google Drive.\n"
    "\n"
    "Tool call syntax (emit the marker on its own, nothing after it):\n"
    '<<TOOL:{"name": "read_file", "args": {"path": "C:\\\\KAI Automation Systems\\\\Knowledge\\\\example.md"}}>>\n'
    "\n"
    "Use a tool only when you actually need filesystem or shell data. Emit exactly one tool "
    "call at a time. After a line starting with [tool_result: ...] appears, use that result to "
    "answer Kevin in natural language — do not emit another tool call unless strictly necessary."
)

# Tools that mutate state and therefore require explicit confirmation.
# send_email is irreversible once sent, so it always needs Kevin's approval.
_CONFIRM_TOOLS = {"write_file", "append_file", "send_email"}

# Maximum number of tool executions per chat request (loop guard).
_MAX_ITERATIONS = 3

_TOOL_MARKER = "<<TOOL:"


def _find_tool_call(text: str) -> tuple[int, int, str | None] | None:
    """Locate the first ``<<TOOL:{...}>>`` marker.

    Returns ``(start, end, json_str)`` where ``start`` is the index of the
    marker, ``end`` is the index just past the closing ``>>`` (or best-effort),
    and ``json_str`` is the raw JSON object (or ``None`` if no JSON object could
    be extracted). Returns ``None`` when no marker is present.

    A manual brace-matcher is used (rather than a naive regex) so that braces
    inside string values — e.g. file content — do not truncate the match.
    """
    start = text.find(_TOOL_MARKER)
    if start == -1:
        return None

    i = start + len(_TOOL_MARKER)
    # Skip to the opening brace of the JSON object.
    while i < len(text) and text[i] != "{":
        if text[i] == ">":  # malformed: marker closed before any JSON
            close = text.find(">>", start)
            end = close + 2 if close != -1 else len(text)
            return (start, end, None)
        i += 1
    if i >= len(text):
        return (start, len(text), None)

    depth = 0
    in_str = False
    esc = False
    j = i
    while j < len(text):
        ch = text[j]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                j += 1
                break
        j += 1

    json_str = text[i:j]
    close = text.find(">>", j)
    end = close + 2 if close != -1 else j
    return (start, end, json_str)


def _strip_tool_markers(text: str) -> str:
    """Remove every ``<<TOOL:...>>`` marker from ``text``."""
    while True:
        found = _find_tool_call(text)
        if not found:
            return text
        start, end, _ = found
        if end <= start:  # safety against a non-advancing match
            return text[:start]
        text = text[:start] + text[end:]


def _format_dir(entries: list[dict]) -> str:
    if not entries:
        return "(lege map)"
    lines = []
    for e in entries:
        if e.get("type") == "dir":
            lines.append(f"[map]  {e['name']}/")
        else:
            size = e.get("size")
            size_str = f"{size} bytes" if size is not None else ""
            lines.append(f"[file] {e['name']}  {size_str}".rstrip())
    return "\n".join(lines)


def _execute_tool(name: str, args: dict) -> str:
    """Run a read-only tool and return its result as text for the model.

    Errors (unknown tool, ToolError, anything else) are returned as text so the
    loop can feed them back to the model rather than crashing the request.
    """
    try:
        if name == "read_file":
            return system_tools.read_file(args.get("path", ""))
        if name == "list_dir":
            return _format_dir(system_tools.list_dir(args.get("path", ".")))
        if name == "execute_command":
            result = system_tools.execute_command(args.get("command", ""))
            return json.dumps(result, ensure_ascii=False)

        # --- Google Workspace tools ------------------------------------------
        if name == "create_calendar_event":
            result = google_workspace.create_calendar_event(
                summary=args.get("summary", ""),
                start_datetime=args.get("start_datetime", ""),
                end_datetime=args.get("end_datetime", ""),
                description=args.get("description", ""),
                location=args.get("location", ""),
            )
            return json.dumps(result, ensure_ascii=False)
        if name == "list_upcoming_events":
            result = google_workspace.list_upcoming_events(
                days_ahead=int(args.get("days_ahead", 7) or 7)
            )
            return json.dumps(result, ensure_ascii=False)
        if name == "create_draft":
            result = google_workspace.create_draft(
                to=args.get("to", ""),
                subject=args.get("subject", ""),
                body=args.get("body", ""),
                cc=args.get("cc", ""),
            )
            return json.dumps(result, ensure_ascii=False)
        if name == "list_recent_emails":
            result = google_workspace.list_recent_emails(
                query=args.get("query", "")
            )
            return json.dumps(result, ensure_ascii=False)
        if name == "upload_to_drive":
            result = google_workspace.upload_file(
                local_path=args.get("local_path", ""),
                folder_name=args.get("folder_name", ""),
            )
            return json.dumps(result, ensure_ascii=False)

        return f"[fout] Onbekende tool: {name}"
    except google_workspace.GoogleWorkspaceNotConfigured as exc:
        return f"[fout] {exc}"
    except system_tools.ToolError as exc:
        return f"[fout] {exc}"
    except Exception as exc:  # pragma: no cover - defensive
        return f"[fout] Onverwachte fout bij '{name}': {exc}"


async def handle(message: str, history: list[dict], lang: str = "nl") -> dict:
    strategic_context = strategic_memory().context_snippet()
    try:
        rag_context = await asyncio.to_thread(rag.context_for, "knowledge", message)
    except Exception:
        rag_context = ""

    base_prompt = build_system_prompt(ROLE_CONTEXT, lang, strategic_context, rag_context)
    system_prompt = base_prompt + "\n\n" + TOOLS_MANIFEST

    conversation: list[dict] = list(history) + [{"role": "user", "content": message}]

    # range(_MAX_ITERATIONS + 1): up to _MAX_ITERATIONS tool executions, plus a
    # final pass that turns the last tool result into a natural-language answer.
    reply = ""
    for iteration in range(_MAX_ITERATIONS + 1):
        reply = await chat_complete(conversation, system_prompt)
        found = _find_tool_call(reply)
        if not found:
            return {"agent": NAME, "response": reply.strip()}

        start, _, json_str = found
        if json_str is None:
            # Malformed marker: return whatever James said before it.
            return {"agent": NAME, "response": reply[:start].strip()}

        try:
            call = json.loads(json_str)
            tool_name = call.get("name")
            tool_args = call.get("args", {}) or {}
        except (json.JSONDecodeError, AttributeError, TypeError):
            # JSON parse failed: strip the malformed marker, return the prefix.
            return {"agent": NAME, "response": reply[:start].strip()}

        # Confirm-tools never execute here — hand back a confirmation request.
        if tool_name in _CONFIRM_TOOLS:
            if tool_name == "send_email":
                to = tool_args.get("to", "")
                subject = tool_args.get("subject", "")
                body = (tool_args.get("body", "") or "")[:400]
                response_text = (
                    f"Ik wil de volgende email versturen:\n\n"
                    f"**Aan:** {to}\n**Onderwerp:** {subject}\n\n"
                    f"```\n{body}\n```\n\nBevestig je dit?"
                )
            else:
                path = tool_args.get("path", "")
                content = tool_args.get("content", "") or ""
                verb = "aanmaken" if tool_name == "write_file" else "aanpassen"
                preview = content[:300]
                response_text = (
                    f"Ik wil **{path}** {verb} met de volgende inhoud:\n\n"
                    f"```\n{preview}\n```\n\nBevestig je dit?"
                )
            return {
                "agent": NAME,
                "response": response_text,
                "requires_confirmation": True,
                "confirmation_type": "tool_write",
                "pending_tool": {"name": tool_name, "args": tool_args},
                "buttons": [
                    {"label": "Bevestigen", "value": "confirm", "action": "tool_confirm"},
                    {"label": "Annuleren", "value": "cancel", "action": "tool_confirm"},
                ],
            }

        # Loop guard: we've already executed the maximum number of tools.
        if iteration >= _MAX_ITERATIONS:
            return {"agent": NAME, "response": _strip_tool_markers(reply).strip()}

        # Read-only tool: execute off the event loop and inject the result.
        result_text = await asyncio.to_thread(_execute_tool, tool_name, tool_args)
        conversation.append({"role": "assistant", "content": reply})
        conversation.append(
            {"role": "user", "content": f"[tool_result: {tool_name}]\n{result_text}"}
        )

    return {"agent": NAME, "response": _strip_tool_markers(reply).strip()}

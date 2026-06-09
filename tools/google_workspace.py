"""Google Workspace connector for James.

A single shared OAuth flow backs every Google service used by KAI Automation
Systems: Calendar, Gmail and Drive. Unlike the rest of James (which is strictly
local-first), this module is an explicit, opt-in bridge to Google. It is only
active once Kevin places an OAuth client file at
``credentials/google_credentials.json`` and authorizes once via the browser.

Design rules:
- ``is_configured()`` never touches the network — it only checks for the
  credentials file, so startup and the dashboard can probe cheaply.
- ``get_credentials()`` performs the actual (silent) auth / refresh, and only
  opens a browser when there is no usable token yet.
- Every public function returns a plain dict / list of dicts so the tool loop
  can serialize the result straight back to the model.
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from pathlib import Path

import config

# Lazy imports: the google-* packages are only needed once a real call is made,
# so importing them inside the functions keeps startup fast and lets the rest of
# James run even if the libraries are not installed yet.

CREDENTIALS_PATH = config.PROJECT_ROOT / "credentials" / "google_credentials.json"
TOKEN_PATH = config.PROJECT_ROOT / "credentials" / "google_token.json"

SCOPES = [
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/drive.file",
]


class GoogleWorkspaceNotConfigured(Exception):
    """Raised when the OAuth client file is missing."""


# --- Auth --------------------------------------------------------------------
def is_configured() -> bool:
    """Return True if the OAuth client file exists. Does NOT attempt auth."""
    return CREDENTIALS_PATH.is_file()


def get_credentials(interactive: bool = True):
    """Return valid Google OAuth credentials, refreshing or authorizing as needed.

    - Valid token on disk  -> returned silently.
    - Expired token        -> refreshed silently.
    - No token             -> if ``interactive`` (the default), InstalledAppFlow
                              opens the browser once and the resulting token is
                              persisted to ``TOKEN_PATH``. If ``interactive`` is
                              False (e.g. a background dashboard poll), it raises
                              ``GoogleWorkspaceNotConfigured`` instead of opening
                              a browser, so polls never spawn a consent window.
    - No credentials file  -> raises ``GoogleWorkspaceNotConfigured``.
    """
    if not CREDENTIALS_PATH.is_file():
        raise GoogleWorkspaceNotConfigured(
            "Google Workspace niet geconfigureerd. Plaats credentials.json in credentials/"
        )

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    creds = None
    if TOKEN_PATH.is_file():
        try:
            creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)
        except (ValueError, OSError):
            creds = None

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _save_token(creds)
            return creds
        except Exception:
            # Refresh failed (revoked / scope change): fall back to a fresh flow.
            creds = None

    if not interactive:
        raise GoogleWorkspaceNotConfigured(
            "Google Workspace nog niet geautoriseerd. Voer eenmalig een agenda- of "
            "mailactie uit via James om in te loggen."
        )

    flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_PATH), SCOPES)
    creds = flow.run_local_server(port=0)
    _save_token(creds)
    return creds


def is_authorized() -> bool:
    """True if usable credentials exist without launching an interactive flow."""
    try:
        get_credentials(interactive=False)
        return True
    except Exception:
        return False


def _save_token(creds) -> None:
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")


def _calendar_service():
    from googleapiclient.discovery import build

    return build("calendar", "v3", credentials=get_credentials(), cache_discovery=False)


def _gmail_service():
    from googleapiclient.discovery import build

    return build("gmail", "v1", credentials=get_credentials(), cache_discovery=False)


def _drive_service():
    from googleapiclient.discovery import build

    return build("drive", "v3", credentials=get_credentials(), cache_discovery=False)


# --- Calendar ----------------------------------------------------------------
def create_calendar_event(
    summary: str,
    start_datetime: str,
    end_datetime: str,
    description: str = "",
    location: str = "",
    calendar_id: str = "primary",
) -> dict:
    """Create a Google Calendar event. Datetimes are ISO 8601 strings."""
    try:
        service = _calendar_service()
        body = {
            "summary": summary,
            "description": description,
            "location": location,
            "start": {"dateTime": start_datetime, "timeZone": "Europe/Vienna"},
            "end": {"dateTime": end_datetime, "timeZone": "Europe/Vienna"},
        }
        event = (
            service.events()
            .insert(calendarId=calendar_id, body=body)
            .execute()
        )
        return {
            "created": True,
            "event_id": event.get("id", ""),
            "event_url": event.get("htmlLink", ""),
            "summary": event.get("summary", summary),
            "start": event.get("start", {}).get("dateTime", start_datetime),
            "end": event.get("end", {}).get("dateTime", end_datetime),
        }
    except GoogleWorkspaceNotConfigured:
        raise
    except Exception as exc:
        return {"created": False, "error": str(exc)}


def list_upcoming_events(days_ahead: int = 7, max_results: int = 10) -> list[dict]:
    """Return upcoming events sorted by start time ascending."""
    service = _calendar_service()
    now = datetime.now(timezone.utc)
    time_min = now.isoformat()
    time_max = (now + timedelta(days=days_ahead)).isoformat()
    result = (
        service.events()
        .list(
            calendarId="primary",
            timeMin=time_min,
            timeMax=time_max,
            maxResults=max_results,
            singleEvents=True,
            orderBy="startTime",
        )
        .execute()
    )
    events = []
    for item in result.get("items", []):
        start = item.get("start", {})
        end = item.get("end", {})
        events.append(
            {
                "summary": item.get("summary", "(geen titel)"),
                "start": start.get("dateTime", start.get("date", "")),
                "end": end.get("dateTime", end.get("date", "")),
                "location": item.get("location", ""),
                "event_id": item.get("id", ""),
            }
        )
    return events


# --- Gmail -------------------------------------------------------------------
def _build_mime(to: str, subject: str, body: str, cc: str = "") -> str:
    message = MIMEText(body, "plain", "utf-8")
    message["to"] = to
    message["subject"] = subject
    if cc:
        message["cc"] = cc
    return base64.urlsafe_b64encode(message.as_bytes()).decode("utf-8")


def send_email(to: str, subject: str, body: str, cc: str = "") -> dict:
    """Send a plain-text email via Gmail."""
    try:
        service = _gmail_service()
        raw = _build_mime(to, subject, body, cc)
        sent = (
            service.users()
            .messages()
            .send(userId="me", body={"raw": raw})
            .execute()
        )
        return {"sent": True, "message_id": sent.get("id", "")}
    except GoogleWorkspaceNotConfigured:
        raise
    except Exception as exc:
        return {"sent": False, "error": str(exc)}


def create_draft(to: str, subject: str, body: str, cc: str = "") -> dict:
    """Create a Gmail draft without sending it."""
    try:
        service = _gmail_service()
        raw = _build_mime(to, subject, body, cc)
        draft = (
            service.users()
            .drafts()
            .create(userId="me", body={"message": {"raw": raw}})
            .execute()
        )
        return {"created": True, "draft_id": draft.get("id", "")}
    except GoogleWorkspaceNotConfigured:
        raise
    except Exception as exc:
        return {"created": False, "error": str(exc)}


def list_recent_emails(max_results: int = 5, query: str = "") -> list[dict]:
    """Return recent emails matching ``query`` (default: unread inbox)."""
    service = _gmail_service()
    q = query or "is:inbox is:unread"
    listing = (
        service.users()
        .messages()
        .list(userId="me", q=q, maxResults=max_results)
        .execute()
    )
    emails = []
    for ref in listing.get("messages", []):
        msg = (
            service.users()
            .messages()
            .get(
                userId="me",
                id=ref["id"],
                format="metadata",
                metadataHeaders=["Subject", "From", "Date"],
            )
            .execute()
        )
        headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
        emails.append(
            {
                "subject": headers.get("subject", "(geen onderwerp)"),
                "from": headers.get("from", ""),
                "date": headers.get("date", ""),
                "snippet": msg.get("snippet", ""),
                "message_id": msg.get("id", ""),
            }
        )
    return emails


# --- Drive -------------------------------------------------------------------
def _find_or_create_folder(service, folder_name: str) -> str:
    """Return the Drive folder id for ``folder_name``, creating it if needed."""
    safe = folder_name.replace("'", "\\'")
    query = (
        "mimeType='application/vnd.google-apps.folder' and trashed=false "
        f"and name='{safe}'"
    )
    found = (
        service.files()
        .list(q=query, spaces="drive", fields="files(id, name)", pageSize=1)
        .execute()
    )
    items = found.get("files", [])
    if items:
        return items[0]["id"]
    created = (
        service.files()
        .create(
            body={"name": folder_name, "mimeType": "application/vnd.google-apps.folder"},
            fields="id",
        )
        .execute()
    )
    return created["id"]


def upload_file(local_path: str, folder_name: str = "", make_public: bool = False) -> dict:
    """Upload a local file to Google Drive, optionally into a named folder."""
    try:
        from googleapiclient.http import MediaFileUpload

        path = Path(local_path)
        if not path.is_file():
            return {"uploaded": False, "error": f"Bestand niet gevonden: {local_path}"}

        service = _drive_service()
        metadata: dict = {"name": path.name}
        if folder_name:
            metadata["parents"] = [_find_or_create_folder(service, folder_name)]

        media = MediaFileUpload(str(path), resumable=False)
        file = (
            service.files()
            .create(body=metadata, media_body=media, fields="id, name, webViewLink")
            .execute()
        )
        file_id = file.get("id", "")

        if make_public and file_id:
            service.permissions().create(
                fileId=file_id, body={"role": "reader", "type": "anyone"}
            ).execute()

        return {
            "uploaded": True,
            "file_id": file_id,
            "file_url": file.get("webViewLink", ""),
            "filename": file.get("name", path.name),
        }
    except GoogleWorkspaceNotConfigured:
        raise
    except Exception as exc:
        return {"uploaded": False, "error": str(exc)}


def list_drive_files(folder_name: str = "", max_results: int = 10) -> list[dict]:
    """List Drive files, optionally scoped to a named folder."""
    service = _drive_service()
    query = "trashed=false"
    if folder_name:
        folder_id = _find_or_create_folder(service, folder_name)
        query += f" and '{folder_id}' in parents"
    listing = (
        service.files()
        .list(
            q=query,
            spaces="drive",
            orderBy="modifiedTime desc",
            pageSize=max_results,
            fields="files(id, name, webViewLink, modifiedTime, mimeType)",
        )
        .execute()
    )
    files = []
    for item in listing.get("files", []):
        files.append(
            {
                "name": item.get("name", ""),
                "file_id": item.get("id", ""),
                "url": item.get("webViewLink", ""),
                "modified": item.get("modifiedTime", ""),
                "mime_type": item.get("mimeType", ""),
            }
        )
    return files

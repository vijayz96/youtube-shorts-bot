#!/usr/bin/env python3
"""
Google Drive to YouTube Shorts Auto-Poster Bot
----------------------------------------------
Watches a Google Drive folder (paste the full share link or folder ID),
parses the scheduled post date (and optional time) plus caption from each
video's filename, and uploads due videos to YouTube Shorts.

Supported filename formats:
  1. YYYY-MM-DD - Your caption here #tags.mp4
  2. YYYY-MM-DD HH-MM - Your caption here #tags.mp4   (24-hour time)
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, time, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

# ======================== CONFIGURATION ========================

DRIVE_FOLDER_LINK = os.getenv(
    "DRIVE_FOLDER_LINK",
    "https://drive.google.com/drive/folders/YOUR_FOLDER_ID_HERE",
)

TIMEZONE_NAME = os.getenv("BOT_TIMEZONE", "Asia/Kolkata")
PRIVACY_STATUS = os.getenv("YOUTUBE_PRIVACY", "public")
SCHEDULE_FUTURE_ON_YOUTUBE = os.getenv("SCHEDULE_FUTURE", "false").lower() == "true"
DEFAULT_DESCRIPTION_FOOTER = "\n\n#Shorts"
YOUTUBE_CATEGORY_ID = os.getenv("YOUTUBE_CATEGORY_ID", "22")
MAX_UPLOADS_PER_RUN = int(os.getenv("MAX_UPLOADS_PER_RUN", "1"))
# YouTube Data API free quota: 10,000 units/day, each upload costs 1,600
# units, so at most 6 uploads/day. Hourly runs must respect this cap.
DAILY_UPLOAD_LIMIT = int(os.getenv("DAILY_UPLOAD_LIMIT", "6"))

SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly"  # NOTE: changing this scope breaks the existing token; trash step warns until token is regenerated with full Drive access,
    "https://www.googleapis.com/auth/youtube.upload",
]

CREDENTIALS_FILE = Path(os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json"))
TOKEN_FILE = Path(os.getenv("GOOGLE_TOKEN_FILE", "token.json"))
POSTED_LOG_FILE = Path(os.getenv("POSTED_LOG_FILE", "posted_log.json"))

SUPPORTED_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm"}
VIDEO_MIME_PREFIX = "video/"

FILENAME_PATTERN = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})"
    r"(?:\s+(?P<hour>\d{2})-(?P<minute>\d{2}))?"
    r"\s*[-_]\s*"
    r"(?P<caption>.+?)$"
)

# ===============================================================


@dataclass
class ParsedVideo:
    file_id: str
    filename: str
    scheduled_at: datetime
    caption: str
    extension: str
    has_explicit_time: bool


def extract_folder_id(link_or_id: str) -> str:
    """Extract a Google Drive folder ID from a full URL or return the ID as-is."""
    value = link_or_id.strip()
    if not value or "YOUR_FOLDER_ID_HERE" in value:
        raise ValueError(
            "Please set DRIVE_FOLDER_LINK to your real Google Drive folder link or ID."
        )

    match = re.search(r"/folders/([a-zA-Z0-9_-]+)", value)
    if match:
        return match.group(1)

    match = re.search(r"[?&]id=([a-zA-Z0-9_-]+)", value)
    if match:
        return match.group(1)

    if re.fullmatch(r"[a-zA-Z0-9_-]{10,}", value):
        return value

    raise ValueError(f"Could not extract a Drive folder ID from: {value}")


def parse_video_filename(
    filename: str,
    tz: ZoneInfo,
    file_id: str = "",
) -> Optional[ParsedVideo]:
    """Parse post date (and optional HH-MM time) + caption from a filename."""
    path = Path(filename)
    ext = path.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        return None

    stem = path.stem.strip()
    match = FILENAME_PATTERN.match(stem)
    if not match:
        return None

    date_str = match.group("date")
    hour_str = match.group("hour")
    minute_str = match.group("minute")
    caption = " ".join(match.group("caption").split()).strip()
    if not caption:
        return None

    try:
        post_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return None

    if hour_str is not None and minute_str is not None:
        hour, minute = int(hour_str), int(minute_str)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return None
        post_time = time(hour=hour, minute=minute)
        has_time = True
    else:
        post_time = time(hour=0, minute=0)
        has_time = False

    scheduled_at = datetime.combine(post_date, post_time, tzinfo=tz)
    return ParsedVideo(
        file_id=file_id,
        filename=filename,
        scheduled_at=scheduled_at,
        caption=caption,
        extension=ext,
        has_explicit_time=has_time,
    )


def build_youtube_metadata(
    caption: str, footer: str = DEFAULT_DESCRIPTION_FOOTER
) -> tuple[str, str]:
    """Ensure #Shorts is included and title stays within YouTube's 100-char limit."""
    has_shorts_tag = "#shorts" in caption.lower()
    title = caption if has_shorts_tag else f"{caption} #Shorts"

    if len(title) > 100:
        suffix = " #Shorts" if not has_shorts_tag else ""
        max_len = 100 - len(suffix)
        title = caption[:max_len].rstrip() + suffix

    description = caption if has_shorts_tag else f"{caption}{footer}"
    return title, description


def authenticate_google() -> tuple:
    """Authenticate with Google OAuth and return (drive_service, youtube_service)."""
    creds: Optional[Credentials] = None
    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if os.getenv("GITHUB_ACTIONS") == "true" or os.getenv("CI") == "true":
                raise RuntimeError(
                    "Running in CI/GitHub Actions without a valid refreshable token.json. "
                    "Add GOOGLE_TOKEN_JSON to GitHub Secrets."
                )
            if not CREDENTIALS_FILE.exists():
                raise FileNotFoundError(
                    f"Missing {CREDENTIALS_FILE}. Download OAuth credentials "
                    "from Google Cloud Console and save them as credentials.json."
                )
            flow = InstalledAppFlow.from_client_secrets_file(
                str(CREDENTIALS_FILE), SCOPES
            )
            creds = flow.run_local_server(port=0)

        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")

    drive_service = build("drive", "v3", credentials=creds)
    youtube_service = build("youtube", "v3", credentials=creds)
    return drive_service, youtube_service


def load_posted_log() -> dict:
    if POSTED_LOG_FILE.exists():
        try:
            return json.loads(POSTED_LOG_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def save_posted_log(log_data: dict) -> None:
    POSTED_LOG_FILE.write_text(
        json.dumps(log_data, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def list_drive_videos(drive_service, folder_id: str) -> list[dict]:
    """List all non-trashed video files directly inside the Drive folder."""
    files: list[dict] = []
    page_token: Optional[str] = None
    query = f"'{folder_id}' in parents and trashed = false"

    while True:
        response = (
            drive_service.files()
            .list(
                q=query,
                fields="nextPageToken, files(id, name, mimeType, size)",
                pageSize=100,
                pageToken=page_token,
            )
            .execute()
        )
        for item in response.get("files", []):
            name = item.get("name", "")
            mime = item.get("mimeType", "")
            ext = Path(name).suffix.lower()
            if mime.startswith(VIDEO_MIME_PREFIX) or ext in SUPPORTED_EXTENSIONS:
                files.append(item)

        page_token = response.get("nextPageToken")
        if not page_token:
            break

    return files


def download_drive_file(drive_service, file_id: str, dest_path: Path) -> None:
    request = drive_service.files().get_media(fileId=file_id)
    with io.FileIO(dest_path, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, request, chunksize=5 * 1024 * 1024)
        done = False
        while not done:
            status, done = downloader.next_chunk()
            if status:
                print(f"  Download progress: {int(status.progress() * 100)}%")


def upload_to_youtube(
    youtube_service,
    video_path: Path,
    parsed: ParsedVideo,
    schedule_publish_at: Optional[datetime] = None,
) -> str:
    title, description = build_youtube_metadata(parsed.caption)
    status_body: dict = {"selfDeclaredMadeForKids": False}

    if schedule_publish_at is not None:
        status_body["privacyStatus"] = "private"
        status_body["publishAt"] = (
            schedule_publish_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        )
    else:
        status_body["privacyStatus"] = PRIVACY_STATUS

    body = {
        "snippet": {
            "title": title,
            "description": description,
            "categoryId": YOUTUBE_CATEGORY_ID,
        },
        "status": status_body,
    }

    media = MediaFileUpload(
        str(video_path),
        chunksize=5 * 1024 * 1024,
        resumable=True,
    )
    request = youtube_service.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media,
    )

    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            print(f"  Upload progress: {int(status.progress() * 100)}%")

    return response["id"]


def run_bot(dry_run: bool = False) -> None:
    tz = ZoneInfo(TIMEZONE_NAME)
    now = datetime.now(tz)
    folder_id = extract_folder_id(DRIVE_FOLDER_LINK)
    posted_log = load_posted_log()

    print(f"[{now.strftime('%Y-%m-%d %H:%M:%S %Z')}] Scanning Drive folder: {folder_id}")
    drive_service, youtube_service = authenticate_google()

    try:
        channel = youtube_service.channels().list(part="snippet", mine=True).execute()
        items = channel.get("items", [])
        if items:
            print(f"YouTube channel: {items[0]['snippet']['title']} ({items[0]['id']})")
    except Exception as exc:
        print(f"Could not read YouTube channel name: {exc}")

    drive_files = list_drive_videos(drive_service, folder_id)
    if not drive_files:
        print("No video files found in the Drive folder.")
        return

    parsed_videos: list[ParsedVideo] = []
    for item in drive_files:
        parsed = parse_video_filename(item["name"], tz=tz, file_id=item["id"])
        if parsed is None:
            print(f"SKIP (invalid name format): {item['name']}")
            continue
        parsed_videos.append(parsed)

    parsed_videos.sort(key=lambda v: v.scheduled_at)

    uploaded_today = sum(
        1
        for entry in posted_log.values()
        if str(entry.get("uploaded_at", "")).startswith(now.date().isoformat())
    )
    if uploaded_today >= DAILY_UPLOAD_LIMIT:
        print(
            f"Daily upload limit reached ({uploaded_today}/{DAILY_UPLOAD_LIMIT}); "
            "waiting for tomorrow's YouTube quota reset."
        )
        return

    uploaded_count = 0
    for video in parsed_videos:
        if video.file_id in posted_log:
            print(f"SKIP (already posted): {video.filename}")
            continue

        is_due = video.scheduled_at <= now
        if not is_due and not SCHEDULE_FUTURE_ON_YOUTUBE:
            print(
                f"WAIT (scheduled for {video.scheduled_at.strftime('%Y-%m-%d %H:%M %Z')}): "
                f"{video.filename}"
            )
            continue

        schedule_at = (
            video.scheduled_at if (not is_due and SCHEDULE_FUTURE_ON_YOUTUBE) else None
        )
        title, _ = build_youtube_metadata(video.caption)

        if dry_run:
            mode = (
                f"SCHEDULE ({schedule_at.strftime('%Y-%m-%d %H:%M %Z')})"
                if schedule_at
                else "POST NOW"
            )
            print(f"DRY-RUN [{mode}] | Title: {title!r} | File: {video.filename}")
            continue

        print(f"Processing: {video.filename}")
        with tempfile.TemporaryDirectory() as tmp_dir:
            local_video = Path(tmp_dir) / f"{video.file_id}{video.extension}"
            download_drive_file(drive_service, video.file_id, local_video)

            video_id = upload_to_youtube(
                youtube_service,
                local_video,
                video,
                schedule_publish_at=schedule_at,
            )

        video_url = f"https://youtube.com/shorts/{video_id}"
        posted_log[video.file_id] = {
            "filename": video.filename,
            "youtube_video_id": video_id,
            "youtube_url": video_url,
            "title": title,
            "scheduled_for": video.scheduled_at.isoformat(),
            "uploaded_at": now.isoformat(),
            "mode": "scheduled" if schedule_at else "published",
        }
        save_posted_log(posted_log)
        uploaded_count += 1
        print(f"DONE -> {video_url}")

        # Uploaded successfully: move the Drive file to trash so the
        # folder only ever holds videos still waiting to post.
        try:
            drive_service.files().update(
                fileId=video.file_id, body={"trashed": True}
            ).execute()
            print(f"Moved to Drive trash: {video.filename}")
        except Exception as exc:
            print(f"WARNING: could not trash Drive file {video.filename}: {exc}")
        if uploaded_today + uploaded_count >= DAILY_UPLOAD_LIMIT:
            print(f"Reached daily limit of {DAILY_UPLOAD_LIMIT} upload(s); remaining due videos will post tomorrow.")
            break
        if uploaded_count >= MAX_UPLOADS_PER_RUN:
            print(f"Reached limit of {MAX_UPLOADS_PER_RUN} upload(s) this run; remaining due videos will post on the next run.")
            break

    print(f"Finished. Uploaded {uploaded_count} video(s).")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Auto-post YouTube Shorts from a Google Drive folder."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List and parse files without downloading or uploading to YouTube.",
    )
    args = parser.parse_args()

    try:
        run_bot(dry_run=args.dry_run)
    except HttpError as exc:
        print(f"Google API error: {exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

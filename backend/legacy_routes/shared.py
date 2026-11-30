"""
RESYNC API - Flask Backend Server

This is the main API server that handles all video/audio processing requests from the Discord bot.
It provides multiple resync endpoints for different use cases and handles media downloads, 
processing, and combination using FFmpeg.

MAIN ENDPOINTS:
===============
- /resyncmp4      - Resync with uploaded video + audio URL
- /resyncmp3      - Resync with uploaded video + uploaded audio file
- /resyncmedia    - Resync with video URL + audio URL
- /resyncrandomfile - Resync with uploaded video + random DB audio
- /resyncrandommedia - Resync with video URL + random DB audio
- /autoresyncmp4  - Auto-detect sync with uploaded video + audio URL
- /autoresyncmp3  - Auto-detect sync with uploaded video + uploaded audio
- /autoresyncmedia - Auto-detect sync with video URL + audio URL
- /loopaudio      - Loop a section of audio for editing inspiration
- /downloadaudio  - Download audio from URL (with optional trimming)
- /downloadvideo  - Download video from URL (with optional trimming)

WEBHOOK ENDPOINTS:
==================
- /topgg/webhook  - Handle Top.gg voting webhooks
- /stripe/webhook - Handle Stripe subscription webhooks

DEMO ENDPOINTS (for website):
==============================
- /demo/random-resync  - Demo with random audio from database
- /demo/custom-resync  - Demo with user-provided audio URL
- /demo/analyze-bpm    - Analyze BPM of audio URL
- /demo/preview-media  - Preview/stream media before processing

SECURITY:
=========
All non-demo endpoints require X-Resync-Secret header matching RESYNC_API_SECRET from .env
This prevents unauthorized access to processing endpoints.

HOW IT WORKS:
=============
1. Bot sends request to API endpoint with media files/URLs
2. API downloads media using yt-dlp (with cookies for age-restricted content)
3. API processes media with FFmpeg (trim, extract audio, detect BPM, sync)
4. API combines video + audio and returns processed file
5. Bot receives file and uploads to Discord

DEPENDENCIES:
=============
- Flask (web server)
- yt-dlp (download videos/audio from URLs)
- FFmpeg (process video/audio - trim, combine, extract)
- librosa (BPM detection and audio analysis)
- psutil (system performance monitoring)
- PostgreSQL (track database, usage tracking, progress updates)
- Stripe (premium subscriptions)

CONFIGURATION:
==============
See config.py for all configuration options. Key settings:
- RESYNC_API_SECRET: API authentication secret
- DATABASE_URL: PostgreSQL connection string
- MAX_VIDEO_DURATION: Max video length (seconds)
- MAX_FILE_SIZE: Max upload size (bytes)
- COOKIE_FILE: Path to cookies.txt for age-restricted videos

RUNNING:
========
python resync_api.py

The API runs on port 5000 by default (configurable via PORT environment variable).
In production, use a WSGI server like Gunicorn instead of Flask's development server.

IMPORTANT:
==========
- All temporary files are cleaned up after processing (in /tmp/)
- Progress updates are sent to Discord during long operations
- Error handling uses custom ValidationError and ProcessingError classes
- All user-facing errors are formatted with format_user_error() for clarity
"""

from flask import Flask, request, jsonify, send_file, abort, Response, stream_with_context
import uuid
import shutil
import psutil
import os
import time
import sys
from pathlib import Path
import yt_dlp
from dotenv import load_dotenv
import subprocess
import urllib.parse
import json
import queue
import psycopg2
load_dotenv()

# Get the absolute path of this file's directory (backend/)
BACKEND_DIR = Path(__file__).parent.absolute()
# Get the project root directory (parent of backend/)
PROJECT_ROOT = BACKEND_DIR.parent
# Get the backend directory path
BACKEND_PATH = PROJECT_ROOT / "backend"

# Add both project root and backend to Python path
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(BACKEND_PATH))

from resync_queue import job_queue
from werkzeug.exceptions import RequestEntityTooLarge
import requests
from config import Config
from stripe_handler import stripe_handler
from flask_cors import CORS
from multiprocessing import Manager

# Try to import psutil for direct stats
try:
    
    PSUTIL_AVAILABLE = True
except ImportError:
    PSUTIL_AVAILABLE = False
    print("⚠️ psutil not available - install with: pip install psutil")

from video_utils import (
    logger, parse_timestamp, safe_cleanup, combine_with_ffmpeg, 
    send_combined_video_response, trim_audio_ffmpeg, trim_video_ffmpeg,
    edit_progress, edit_progress_web, download_audio, cleanup_tmp_files, is_valid_video_file,
    get_cookiefile_for_url, download_video_with_retry, get_duration, parse_offset_string,
    format_resync_error, is_discord_cdn, extract_audio_from_video, clean_youtube_url,
    get_video_bpm, find_matching_tracks, download_audio_from_database, find_best_audio_match,
    find_best_beat_match, loop_audio_ffmpeg, handle_sfx_upload, download_tiktok_with_fallbacks,
    format_tiktok_error, trim_video_high_quality, find_downloaded_file, download_audio_high_quality,
    sanitize_filename, resolve_mp3_path)
from error_handler import ValidationError, ProcessingError, format_user_error
from voting_utils import voting_manager

app = Flask(__name__)

CORS(app, origins=["https://www.resyncbot.xyz"])
app.config["MAX_CONTENT_LENGTH"] = Config.MAX_FILE_SIZE  # 100 MB


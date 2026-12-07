import glob
import requests
import os
import logging
import subprocess
import discord
import aiohttp
import yt_dlp
from yt_dlp import YoutubeDL
import urllib.parse
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
import asyncio
import io
from PIL import Image
from urllib.parse import urlparse
from typing import Optional
import time
import subprocess
from backend.command_logger import safe_log_command
from config import Config
from backend.error_handler import ProcessingError, format_user_error
import librosa
import tempfile
from backend.error_handler import ValidationError
import traceback
from pathlib import Path
import numpy as np
import sys
import random
from backend.premium_utils import premium_manager
from scipy import signal
import re

"""
VIDEO UTILITIES - Core Media Processing Functions

This module contains all the utility functions for downloading, processing, and manipulating
video and audio files. These are the building blocks used by the API endpoints.

MAIN CATEGORIES:
================

1. MEDIA DOWNLOAD:
   - download_audio() - Download audio from URLs (YouTube, SoundCloud, Spotify)
   - download_video_with_retry() - Download video with fallback attempts
   - download_tiktok_with_fallbacks() - TikTok-specific download logic
   - download_instagram_fallback() - Instagram fallback when yt-dlp fails

2. MEDIA PROCESSING:
   - combine_with_ffmpeg() - Combine video + audio (with optional watermark)
   - trim_video_ffmpeg() - Cut video to specific time range
   - trim_audio_ffmpeg() - Cut audio to specific time range
   - extract_audio_from_video() - Extract MP3 from video file

3. AUDIO ANALYSIS:
   - get_video_bpm() - Detect BPM/tempo of audio
   - find_best_audio_match() - Auto-sync using waveform correlation
   - find_best_beat_match() - Auto-sync using beat patterns

4. DATABASE OPERATIONS:
   - find_matching_tracks() - Find tracks in DB by BPM
   - download_audio_from_database() - Download specific track from DB

5. HELPERS:
   - parse_timestamp() - Convert "1:23" to seconds
   - get_duration() - Get media file duration
   - is_valid_video_file() - Validate video files
   - safe_cleanup() - Delete temporary files

IMPORTANT NOTES:
================
- All functions use FFmpeg for video/audio processing
- Temporary files are stored in /tmp/ and must be cleaned up
- yt-dlp is used for downloading from YouTube, SoundCloud, etc.
- Cookies (cookies.txt) are required for age-restricted content
- All paths should be absolute to avoid issues in production

DEPENDENCIES:
=============
- FFmpeg (system binary)
- yt-dlp (YouTube downloader)
- librosa (audio analysis, BPM detection)
- scipy (signal processing for sync detection)
- PIL/Pillow (image processing)
- PostgreSQL (for track database queries)
"""

BACKEND_DIR = Path(__file__).parent.absolute()
PROJECT_ROOT = BACKEND_DIR.parent
BACKEND_PATH = PROJECT_ROOT / "backend"

_last_progress_update = 0

logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s: %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger("ResyncBot")

if not hasattr(Image, 'ANTIALIAS'):
    Image.ANTIALIAS = Image.Resampling.LANCZOS


from backend.media.downloaders import download_audio_with_fallback, resolve_mp3_path
from backend.media.ffmpeg_ops import extract_audio_from_video, get_duration, safe_cleanup

def get_video_bpm(video_path):
    """
    Detect BPM/tempo of video's audio track using librosa
    
    ALGORITHM:
    1. Extract first 30 seconds of audio to WAV
    2. Find where music actually starts (skip silence/intro)
    3. Analyze 15 seconds from music start point
    4. Use librosa's beat detection to find tempo
    
    This is used for:
    - Random resync: Find tracks in database with matching BPM
    - Auto-sync: Beat-based synchronization method
    
    Returns:
        int: BPM value, or None if detection fails
    """
    temp_audio = tempfile.mktemp(suffix=".wav")
    
    try:
        # Extract first 30 seconds
        cmd = [
            "ffmpeg", "-y", "-i", video_path, "-t", "30", "-vn",
            "-acodec", "pcm_s16le", "-ar", "22050", "-ac", "1", temp_audio 
        ]
        
        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        y, sr = librosa.load(temp_audio, sr=16000)
        
        # Find when the music actually starts (skip silence/quiet intro)
        # Calculate RMS energy in 1-second windows
        window_size = sr  # 1 second
        energy_threshold = np.max(y**2) * 0.1  # 10% of peak energy
        
        music_start = 0
        for i in range(0, len(y) - window_size, window_size):
            window_energy = np.mean(y[i:i + window_size] ** 2)
            if window_energy > energy_threshold:
                music_start = i
                break
        
        # Analyze BPM starting from where music begins
        music_segment = y[music_start:music_start + 15 * sr]  # 15 seconds from music start
        tempo, beats = librosa.beat.beat_track(
            y=music_segment, sr=sr, 
            hop_length=1024,  # vs 512 - 2x faster
            start_bpm=120
        )
        
        bpm = int(tempo.item())
        start_time = music_start / sr
        logger.info(f"Video BPM: {bpm} (music starts at {start_time:.1f}s)")
        return bpm
    
    except Exception as e:
        logger.error(f"Error detecting BPM: {e}")
        return None
    finally:
        # CRITICAL: Always cleanup temp files to prevent disk space issues
        # The /tmp/ directory can fill up fast with video files
        # Even if an error occurred, we must clean up
        if os.path.exists(temp_audio):
            os.remove(temp_audio)


def find_matching_tracks(target_bpm, tolerance=5):
    import psycopg
    
    try:
        # Connect to database
        print("[DEBUG] Connection string:", repr(Config.DATABASE_URL))
        if not Config.DATABASE_URL:
            raise ValueError("DATABASE_URL is empty or missing!")

        conn = psycopg.connect(Config.DATABASE_URL)
        cursor = conn.cursor()
        
        # Query for matching tracks
        query = """
        SELECT uploader, song, bpm, url, song_id, playlist_id, duration, platform 
        FROM tracks 
        WHERE bpm BETWEEN %s AND %s
        """
        
        min_bpm = target_bpm - tolerance
        max_bpm = target_bpm + tolerance
        
        cursor.execute(query, (min_bpm, max_bpm))
        results = cursor.fetchall()
        
        cursor.close()
        conn.close()
        
        if not results:
            logger.info(f"🚫 No tracks found for BPM range {min_bpm}-{max_bpm}")
            return None
        
        # Convert to list of dictionaries for easier handling
        tracks = []
        for row in results:
            track = {
                "uploader": row[0],
                "song": row[1],
                "bpm": row[2],
                "url": row[3],
                "song_id": row[4],
                "playlist_id": row[5],
                "duration": row[6],
                "platform": row[7]
            }
            tracks.append(track)
        
        logger.info(f"🎵 Found {len(tracks)} matching tracks for BPM {target_bpm}±{tolerance}")
        
        # Return a random track from the matches
        selected_track = random.choice(tracks)
        logger.info(f"🎲 Selected: {selected_track['song']} by {selected_track['uploader']} (BPM: {selected_track['bpm']})")
        
        return selected_track
        
    except psycopg.Error as e:
        logger.error(f"Database error: {e}")
        return None
    except Exception as e:
        logger.error(f"Error finding matching tracks: {e}")
        return None


def download_audio_from_database(song_title: str, uploader: str, platform: str, song_id: str, output_path: str):
    try:
        if platform == "soundcloud":
            logger.info(f"🎵 Searching SoundCloud for: '{song_title}' by '{uploader}'")
            
            # Get cookiefile for SoundCloud
            cookiefile = get_cookiefile_for_url("https://soundcloud.com")
            logger.info(f"🍪 Using SoundCloud cookiefile: {cookiefile}")
            
            song_settings = {
                'format': 'bestaudio[ext=mp3]/bestaudio',
                'outtmpl': output_path.replace('.mp3', ''),
                'postprocessors': [{
                    'key': 'FFmpegExtractAudio',
                    'preferredcodec': 'mp3',
                    'preferredquality': '192',
                }],
                'quiet': True,
                'cookiefile': cookiefile  # Add cookiefile support
            }
            
            # Search by name + artist only
            search_query = f"{song_title} {uploader}"
            
            search_settings = {
                'quiet': True, 
                'extract_flat': True,
                'cookiefile': cookiefile  # Add cookiefile to search too
            }
            search_sc = YoutubeDL(search_settings)
            
            search_result = search_sc.extract_info(f"scsearch1:{search_query}", download=False)
            
            if not search_result["entries"]:
                return False, f"No SoundCloud results for '{search_query}'"
            
            found_song = search_result["entries"][0]
            
            # Get the webpage URL instead of API URL
            if 'webpage_url' in found_song:
                found_url = found_song['webpage_url']
                logger.info(f"🔗 Using webpage URL: {found_url}")
            elif 'url' in found_song and not found_song['url'].startswith('https://api.soundcloud.com'):
                found_url = found_song['url']
                logger.info(f"🔗 Using direct URL: {found_url}")
            else:
                # Fallback: try to construct web URL from available data
                logger.warning(f"🔗 Got API URL, attempting fallback: {found_song.get('url', 'No URL')}")
                # Try using the uploader and title to construct a URL
                uploader_clean = found_song.get('uploader', uploader).replace(' ', '-').lower()
                title_clean = found_song.get('title', song_title).replace(' ', '-').lower()
                found_url = f"https://soundcloud.com/{uploader_clean}/{title_clean}"
                logger.info(f"🔗 Constructed fallback URL: {found_url}")
            
            logger.info(f"✅ Found via name search: {found_song['title']}")
            
            # Download using the web URL
            song_downloader = YoutubeDL(song_settings)
            song_downloader.download([found_url])
                    
        elif platform == "spotify":
            logger.info(f"🔍 Searching YouTube for: '{uploader} - {song_title}'")
            
            yt_settings = {
                'format': 'bestaudio/best',
                'outtmpl': output_path.replace('.mp3', ''),
                'postprocessors': [{
                    'key': 'FFmpegExtractAudio',
                    'preferredcodec': 'mp3',
                    'preferredquality': '192',
                }],
                'cookiefile': Config.COOKIE_FILE if hasattr(Config, 'COOKIE_FILE') else None,
                'quiet': True,
                'no_warnings': True,
            }
            
            # Search using artist - song format
            search_query = f"{uploader} - {song_title}"
            
            search_settings = {'quiet': True, 'extract_flat': True}
            yt_searcher = YoutubeDL(search_settings)
            
            search_result = yt_searcher.extract_info(f"ytsearch1:{search_query}", download=False)
            
            if not search_result["entries"]:
                return False, f"No YouTube results for '{search_query}'"
            
            video_info = search_result["entries"][0]
            search_url = video_info["url"]
            logger.info(f"✅ Found via search: {video_info['title']}")
            
            # Download using search result
            yt_dl = YoutubeDL(yt_settings)
            yt_dl.download([search_url])
        
        # Final check - did we get the file?
        final_path = resolve_mp3_path(output_path)
        if final_path and os.path.exists(final_path):
            if final_path != output_path:
                os.rename(final_path, output_path)
            logger.info(f"✅ Successfully downloaded audio")
            return True, ""
        else:
            return False, f"Download failed - no file created"
            
    except Exception as e:
        logger.error(f"❌ Complete download failure: {e}")
        return False, str(e)


def find_best_audio_match(video_audio_path, database_audio_path, max_search_duration=60):
    """
    AUTO-SYNC: Find where audio should start using waveform cross-correlation
    
    HOW IT WORKS:
    1. Load short sample from video (30 seconds)
    2. Load longer sample from database audio (60+ seconds)
    3. Slide video audio across database audio, comparing waveforms
    4. Find the position with highest correlation (best match)
    5. Apply slight bias toward later parts (favors chorus/drop over intro)
    
    This is the "waveform" sync method - fast and reliable for most content.
    Works by finding where the audio patterns match, similar to how Shazam works.
    
    Returns:
        float: Best matching timestamp in seconds (where audio should start)
    """
    try:
        # Load both audio files
        video_audio, sr = librosa.load(video_audio_path, sr=22050, duration=30)  # Video audio sample
        db_audio, sr = librosa.load(database_audio_path, sr=22050, duration=max_search_duration)

        # Normalize to prevent amplitude mismatch
        def safe_normalize(audio):
            max_val = np.max(np.abs(audio))
            return audio / max_val if max_val > 0 else audio

        video_audio = safe_normalize(video_audio)
        db_audio = safe_normalize(db_audio)

        # Perform cross-correlation
        correlation = signal.correlate(db_audio, video_audio, mode='valid')

        # Apply bias toward later sections
        bias = np.linspace(0.95, 1.05, len(correlation))
        biased_correlation = correlation * bias

        # Find the position with the highest score
        best_sample = np.argmax(biased_correlation)
        best_time = best_sample / sr

        logger.info(f"🎯 Best waveform match at {best_time:.2f}s (biased toward later parts)")
        return best_time

    except Exception as e:
        logger.error(f"Waveform-based audio match failed: {e}")
        return 0  # Fallback to beginning


def find_best_beat_match(video_audio_path, database_audio_path, video_bpm):
    """
    Find best beat-aligned position by comparing beat patterns
    """
    import librosa
    import numpy as np
    
    try:
        # Load audio files
        video_audio, sr = librosa.load(video_audio_path, sr=22050, duration=20)
        db_audio, sr = librosa.load(database_audio_path, sr=22050, duration=120)
        
        # Get beat tracks for both
        _, video_beats = librosa.beat.beat_track(y=video_audio, sr=sr, hop_length=512)
        _, db_beats = librosa.beat.beat_track(y=db_audio, sr=sr, hop_length=512)
        
        # Convert beat frames to time
        video_beat_times = librosa.frames_to_time(video_beats, sr=sr, hop_length=512)
        db_beat_times = librosa.frames_to_time(db_beats, sr=sr, hop_length=512)
        
        # Calculate beat intervals (time between beats)
        video_intervals = np.diff(video_beat_times)
        
        best_score = -1
        best_position = 0
        
        # Test different starting positions in the database audio
        beat_duration = 60.0 / video_bpm
        
        for i in range(0, min(len(db_beat_times) - len(video_intervals), int(60 / beat_duration))):
            # Get corresponding section of database beat intervals
            db_section = np.diff(db_beat_times[i:i+len(video_intervals)+1])
            
            if len(db_section) >= len(video_intervals):
                # Compare beat interval patterns
                score = np.corrcoef(video_intervals, db_section[:len(video_intervals)])[0,1]
                
                if not np.isnan(score) and score > best_score:
                    best_score = score
                    best_position = db_beat_times[i]
        
        logger.info(f"🎯 Best beat match at {best_position:.2f}s (score: {best_score:.3f})")
        
        return best_position
        
    except Exception as e:
        logger.error(f"Beat matching failed: {e}")
        # Fallback: random beat-aligned position
        beat_duration = 60.0 / video_bpm
        return np.random.uniform(0, 2) * beat_duration



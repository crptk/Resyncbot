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


from backend.media.ffmpeg_ops import cleanup_tmp_files, get_duration, is_valid_video_file, safe_cleanup

def is_soundcloud_url(url: str) -> bool:
    """Returns True if the URL is a SoundCloud link."""
    return "soundcloud.com" in urlparse(url).netloc.lower()


def get_audio_download_options(audio_url: str, output_path: str, format_id: str = None) -> dict:
    """Generates yt_dlp options for downloading audio, optionally with a specific format."""
    base_opts = {
        'outtmpl': output_path,
        'postprocessors': [{
            'key': 'FFmpegExtractAudio',
            'preferredcodec': 'mp3',
            'preferredquality': '192',
        }],
    }

    if is_soundcloud_url(audio_url):
        if format_id:
            base_opts['format'] = format_id
        else:
            base_opts['format'] = 'bestaudio/best'
    else:
        base_opts.update({
            'cookiefile': Config.COOKIE_FILE,
            'format': 'bestaudio/best',
            'extract_audio': True,
            'audio_format': 'mp3',
            'audio_quality': '192',
        })

    return base_opts


def resolve_mp3_path(base_path):
    """Returns the actual .mp3 path if it exists, accounting for extension quirks."""
    if os.path.exists(base_path):
        return base_path
    elif os.path.exists(base_path + ".mp3"):
        return base_path + ".mp3"
    return None


async def download_audio_with_fallback(audio_url: str, output_path: str, logger_obj, interaction=None, cookiefile=None) -> bool:
    """
    Downloads an audio file from a SoundCloud or MP3 URL with fallbacks.
    Returns True if successful, False otherwise.
    """
    def get_opts(fmt=None):
        opts = {
            'format': fmt or 'bestaudio/best',
            'outtmpl': output_path.replace(".mp3", ""),
            'noplaylist': True,     
            'playlist_items': '1',   
            'extract_flat': False, 
            'postprocessors': [{
                'key': 'FFmpegExtractAudio',
                'preferredcodec': 'mp3',
                'preferredquality': '192',
            }]
        }

        if cookiefile:
            opts['cookiefile'] = cookiefile
            logger_obj.info(f"🍪 Using cookies for audio download: {cookiefile}")
        return opts
    
    fallback_formats = [
        'http_mp3_128', 'http_mp3_0', 'mp3_0', 'progressive_mp3'
    ]

    # 1. Try bestaudio
    try:
        logger_obj.info(f"🔊 Trying bestaudio: {audio_url}")
        with YoutubeDL(get_opts()) as ydl:
            ydl.download([audio_url])
        if os.path.exists(output_path):
            return True
        final_path = resolve_mp3_path(output_path)

        if os.path.exists(final_path):
            os.rename(final_path, output_path)  # Rename to match your expected path
            return True
    except Exception as e:
        logger_obj.warning(f"❌ bestaudio failed: {e}")

    # 2. Try fallback SoundCloud formats
    for fmt in fallback_formats:
        try:
            logger_obj.info(f"🔁 Trying fallback format: {fmt}")
            with YoutubeDL(get_opts(fmt)) as ydl:
                ydl.download([audio_url])
            if os.path.exists(output_path):
                return True
            final_path = resolve_mp3_path(output_path)

            if os.path.exists(final_path):
                os.rename(final_path, output_path)  # Rename to match your expected path
                return True
        except Exception as e:
            logger_obj.warning(f"❌ Format {fmt} failed: {e}")

    # 3. Try with no format specified (let yt_dlp choose)
    try:
        logger_obj.info("🌐 Trying with no format specified")
        with YoutubeDL(get_opts(None)) as ydl:
            ydl.download([audio_url])
        if os.path.exists(output_path):
            return True
        final_path = resolve_mp3_path(output_path)

        if os.path.exists(final_path):
            os.rename(final_path, output_path)  # Rename to match your expected path
        return True
    except Exception as e:
        logger_obj.warning(f"❌ Fallback no-format failed: {e}")

    # 4. Direct .mp3 download as last resort
    if audio_url.lower().endswith(".mp3"):
        try:
            logger_obj.info("📥 Trying direct MP3 download")
            r = requests.get(audio_url)
            r.raise_for_status()
            with open(output_path, "wb") as f:
                f.write(r.content)
            if os.path.exists(output_path):
                return True
        except Exception as e:
            logger_obj.warning(f"❌ Direct MP3 download failed: {e}")


    # Final fail
    logger_obj.error("❌ All fallback audio downloads failed")
    if interaction:
        await interaction.followup.send("❌ Audio file could not be downloaded properly.")
    return False


def download_audio(audio_url: str, audio_path: str, logger, cookiefile=None):
    try:
        logger.info(f"AUDIO LINK INPUTTED: {audio_url}")
        
        if "spotify.com/track/" in audio_url:
            return download_spotify_track(audio_url, audio_path, logger)
        
        if 'youtube.com' in audio_url or 'youtu.be' in audio_url:
            audio_url = clean_youtube_url(audio_url)
        elif 'soundcloud.com' in audio_url:
            original_url = audio_url
            audio_url = clean_soundcloud_url(audio_url)
            if audio_url != original_url:
                logger.info(f"🧹 Cleaned SoundCloud URL: {original_url[:50]}... -> {audio_url[:50]}...")

        if audio_url.endswith(".mp3"):
            r = requests.get(audio_url)
            r.raise_for_status()
            with open(audio_path, "wb") as f:
                f.write(r.content)
            logger.info(f"[✅] MP3 downloaded to {audio_path}")
            return True, ""
        else:
            # Pass cookies to the fallback function
            result = asyncio.run(download_audio_with_fallback(audio_url, audio_path, logger, cookiefile=cookiefile))
            if result and os.path.exists(audio_path):
                duration = get_duration(audio_path)
                if duration > 0:
                    return True, ""
                else:
                    return False, "Invalid or corrupt audio file"
            return False, "fallback_failed"
    except Exception as e:
        logger.warning(f"[⚠️] Audio download failed: {e}")
        return False, format_user_error(e)


def get_cookiefile_for_url(url: str) -> Optional[str]:
    """
    Return path to cookies.txt if the URL requires authentication
    
    COOKIES ARE NEEDED FOR:
    - Age-restricted YouTube videos
    - Private/unlisted content
    - Some Instagram content
    - Login-required SoundCloud tracks
    
    Cookies are stored in data/cookies.txt (ignored by git)
    Export cookies from your browser using a cookies.txt extension
    
    Returns:
        str: Absolute path to cookies file, or None if not needed/not found
    """
    if any(domain in url for domain in ["youtube.com", "youtu.be", "instagram.com",  'soundcloud.com']):
        cookie_path = Path(Config.COOKIE_FILE)
        if cookie_path.exists():
            logger.info(f"🍪 Using cookiefile: {cookie_path}")
            return str(cookie_path)
        else:
            logger.warning(f"⚠️ Cookie file not found at {cookie_path}")
    return None


def download_video_with_retry(url, ydl_opts, retries=2):
    """
    Download video with retry logic for transient failures
    
    RETRY STRATEGY:
    - Attempt 1: Standard download with provided options
    - Attempt 2: If failed, try again (handles temporary network issues)
    - Instagram: If format fails, retry with most flexible format ('worst')
    - Cookies expired: Raise special error so user knows to update cookies
    
    PLATFORM-SPECIFIC HANDLING:
    - YouTube: Limited to 1080p to avoid 4K timeouts
    - Instagram: Extra flexible format selection + carousel support
    - TikTok: Redirected to dedicated TikTok handler
    """
    if "youtube.com" in url or "youtu.be" in url:
        ydl_opts['format'] = 'bestvideo[height<=1080]+bestaudio[height<=1080]/best[height<=1080]'

    elif "instagram.com" in url:
        # Instagram-specific: be very flexible with formats
        clean_url, carousel_index = parse_instagram_carousel_index(url)

        ydl_opts.update({
            'format': 'best[ext=mp4]/best/worst',
            'merge_output_format': 'mp4',
            'noplaylist': False,
            'playliststart': carousel_index,
            'playlistend': carousel_index,
        })
        url = clean_url
        logger.info(f"Instagram: Using carousel item #{carousel_index}")

    for attempt in range(1, retries + 1):
        try:
            logger.info(f"[yt_dlp] Attempt {attempt} to download video: {url}")
            with yt_dlp.YoutubeDL(ydl_opts.copy()) as ydl:
                ydl.download([url])
            return True
        except yt_dlp.utils.DownloadError as e:
            err_str = str(e)
            logger.warning(f"[yt_dlp] Attempt {attempt} failed: {err_str}")
            
            if "instagram.com" in url and "format" in err_str.lower():
                if attempt == 1:
                    # Try even more flexible format on retry
                    ydl_opts['format'] = 'worst'  # Accept literally anything
                    logger.info(f"🔄 Instagram format failed, trying most flexible fallback")
                    continue
            if 'instagram.com' in url:
                logger.warning(f"[Retry] yt-dlp failed for Instagram: {e}, trying fallback...")
                success, err = download_instagram_fallback(url, ydl_opts['outtmpl'], logger=logger)
                if not success:
                    raise RuntimeError(f"Instagram fallback failed: {err}")
                return
            
            if "403" in err_str or "cookies" in err_str.lower() or "login" in err_str.lower():
                raise RuntimeError("cookies_expired")

            if attempt == retries:
                raise RuntimeError(f"Download failed after {retries} attempts: {err_str}")
            raise  
        except Exception as e:
            logger.error(f"[yt_dlp] Unexpected error: {e}")
            if attempt == retries:
                raise


def is_discord_cdn(url: str) -> bool:
    return any(domain in url.lower() for domain in [
        "cdn.discordapp.com", 
        "media.discordapp.net"
    ])


def clean_youtube_url(url):
    """Clean YouTube URLs to remove problematic parameters like mix playlists"""
    try:
        parsed = urlparse(url)
        query_params = parse_qs(parsed.query)
        
        # Remove problematic parameters that can cause yt-dlp to hang
        problematic_params = ['list', 'start_radio', 'index']
        
        # Keep only essential parameters
        cleaned_params = {}
        for key, value in query_params.items():
            if key not in problematic_params:
                cleaned_params[key] = value
        
        # Reconstruct URL
        new_query = urlencode(cleaned_params, doseq=True)
        cleaned_url = urlunparse((
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            new_query,
            parsed.fragment
        ))
        
        return cleaned_url
    except Exception:
        # If URL parsing fails, return original
        return url


def get_soundcloud_display_url(api_url, song_title, artist):
    """Get the actual SoundCloud display URL, with fallback if track is deleted"""
    # Extract track ID from API URL
    if "api-v2.soundcloud.com/tracks/" in api_url:
        track_id = api_url.split("/tracks/")[-1].split("?")[0]
        
        # Try to get real permalink from SoundCloud API
        try:
            import requests
            response = requests.get(f"https://api-v2.soundcloud.com/tracks/{track_id}", timeout=5)
            if response.status_code == 200:
                data = response.json()
                permalink = data.get('permalink_url')
                if permalink:
                    logger.info(f"✅ Got real SoundCloud URL: {permalink}")
                    return permalink
        except Exception as e:
            logger.warning(f"⚠️ Failed to fetch SoundCloud permalink: {e}")
        
        # Fallback: Don't include URL in embed since track is likely deleted
        logger.warning(f"⚠️ SoundCloud track {track_id} appears to be deleted")
        return None
    
    return api_url  # Return original if not a SoundCloud API URL


def download_spotify_track(spotify_url: str, audio_path: str, logger):
    """
    Download Spotify track by searching YouTube for it
    
    PROCESS:
    1. Use Spotify API to get track name and artist
    2. Search YouTube for "[artist] - [song name]"
    3. Verify the result matches (artist or song in title)
    4. Download audio from YouTube
    
    WHY: Spotify doesn't allow direct downloads, so we find the same song on YouTube
    This is the same method used in database_builder.py for building the track database
    
    Note: Requires SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET in config
    """
    try:
        import spotipy
        from spotipy.oauth2 import SpotifyClientCredentials
        logger.info("Spotify link detected! Attempting to download audio...")
        # Initialize Spotify client
        client_credentials_manager = SpotifyClientCredentials(
            client_id=Config.SPOTIFY_CLIENT_ID,
            client_secret=Config.SPOTIFY_CLIENT_SECRET
        )
        spotify = spotipy.Spotify(client_credentials_manager=client_credentials_manager)
        
        # Extract track ID from URL
        if "/track/" in spotify_url:
            track_id = spotify_url.split("/track/")[1].split('?')[0]
        else:
            return False, "Invalid Spotify URL format"
        
        # Get track info from Spotify
        track = spotify.track(track_id)
        song_artist = track['artists'][0]['name']
        song_name = track['name']
        
        logger.info(f"🎵 Spotify track: {song_name} by {song_artist}")
        
        # Search YouTube for the track (same logic as database_builder)
        search_query = f"{song_artist} - {song_name}"
        
        yt_search_settings = {
            'quiet': True,
            'extract_flat': True
        }
        yt_searcher = YoutubeDL(yt_search_settings)
        
        search_result = yt_searcher.extract_info(f"ytsearch1:{search_query}", download=False)
        
        if not search_result["entries"]:
            return False, f"❌ Couldn't find '{song_name} by {song_artist}' on YouTube. Try using SoundCloud or download the audio manually."
        
        # Get first search result
        video_title = search_result["entries"][0]["title"]
        search_url = search_result["entries"][0]["url"]
        
        # Check if it's a reasonable match (same logic as database_builder)
        if song_artist.lower() in video_title.lower() or song_name.lower() in video_title.lower():
            logger.info(f"✅ Found YouTube match: {video_title}")
            
            # Download from YouTube
            yt_download_settings = {
                'format': 'bestaudio/best',  # Much more flexible
                'outtmpl': audio_path.replace('.mp3', ''),
                'postprocessors': [{
                    'key': 'FFmpegExtractAudio',
                    'preferredcodec': 'mp3',
                    'preferredquality': '192',
                }],
                'cookiefile': Config.COOKIE_FILE if hasattr(Config, 'COOKIE_FILE') else None,
                'quiet': True,
                'no_warnings': True,
            }
            
            yt_dl = YoutubeDL(yt_download_settings)
            yt_dl.download([search_url])
            
            # Check if download was successful
            final_path = resolve_mp3_path(audio_path)
            if final_path and os.path.exists(final_path):
                if final_path != audio_path:
                    os.rename(final_path, audio_path)
                logger.info(f"✅ Successfully downloaded Spotify track from YouTube")
                return True, ""
            else:
                return False, "Failed to download from YouTube"
        else:
            return False, f"❌ No good YouTube match found for '{song_name} by {song_artist}'. Try SoundCloud or download the audio manually."
            
    except Exception as e:
        logger.error(f"❌ Spotify track download failed: {e}")
        return False, f"Failed to process Spotify link: {str(e)}"


def get_tiktok_ydl_opts(base_opts):
    """
    Enhanced yt-dlp options specifically for TikTok
    
    TIKTOK CHALLENGES:
    - Aggressive bot detection
    - Frequent user-agent blocking
    - Rate limiting
    - Regional restrictions
    
    SOLUTIONS:
    - Use mobile user agents (TikTok prefers mobile traffic)
    - Randomize user agents between requests
    - Add proper referer and origin headers
    - Use TikTok-specific API endpoints
    - Add small delays between requests
    """
    
    # TikTok-specific user agents that work well
    tiktok_user_agents = [
        # Mobile browsers (TikTok's preferred traffic)
        'Mozilla/5.0 (iPhone; CPU iPhone OS 15_6_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/15.6.1 Mobile/15E148 Safari/604.1',
        'Mozilla/5.0 (iPhone; CPU iPhone OS 16_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.1 Mobile/15E148 Safari/604.1',
        'Mozilla/5.0 (Linux; Android 12; SM-G991B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/103.0.0.0 Mobile Safari/537.36',
        'Mozilla/5.0 (Linux; Android 11; Pixel 5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/102.0.0.0 Mobile Safari/537.36'
    ]
    
    tiktok_opts = base_opts.copy()
    tiktok_opts.update({
        'format': 'best[height<=1080]',  # Don't try to get 4K from TikTok
        'http_headers': {
            'User-Agent': random.choice(tiktok_user_agents),
            'Accept': '*/*',
            'Accept-Language': 'en-US,en;q=0.9',
            'Accept-Encoding': 'gzip, deflate, br',
            'Referer': 'https://www.tiktok.com/',
            'Origin': 'https://www.tiktok.com',
            'Connection': 'keep-alive',
            'Sec-Fetch-Dest': 'video',
            'Sec-Fetch-Mode': 'cors',
            'Sec-Fetch-Site': 'same-origin',
        },
        'extractor_args': {
            'tiktok': {
                'api_hostname': 'api.tiktokv.com',
                'app_version': '20.1.0',
                'manifest_app_version': '2018',
            }
        },
        'sleep_interval_requests': random.uniform(1, 2),  # Small delays
        'socket_timeout': 30,
        'retries': 3,
    })
    
    return tiktok_opts


def download_tiktok_with_fallbacks(video_url, output_path, retries=3):
    """Multi-method TikTok download with smart fallbacks"""
    
    # Handle shortened TikTok URLs inline
    if "/t/" in video_url:
        try:
            import requests
            response = requests.head(video_url, allow_redirects=True, timeout=10)
            resolved_url = response.url
            logger.info(f"Resolved shortened TikTok URL: {video_url[:50]}... -> {resolved_url[:50]}...")
            video_url = resolved_url
        except Exception as e:
            logger.warning(f"Failed to resolve TikTok shortened URL: {e}")

    # Method 1: Standard yt-dlp with TikTok optimization
    for attempt in range(retries):
        try:
            logger.info(f"🎵 TikTok attempt {attempt + 1}: Standard method")
            
            base_opts = {
                'outtmpl': output_path,
                'merge_output_format': 'mp4',
                'quiet': True,
                'no_warnings': True,
            }
            
            tiktok_opts = get_tiktok_ydl_opts(base_opts)
            
            with yt_dlp.YoutubeDL(tiktok_opts) as ydl:
                ydl.download([video_url])
            
            if os.path.exists(output_path) and os.path.getsize(output_path) > 1024:
                logger.info(f"✅ TikTok download successful (standard method)")
                return True, None
                
        except yt_dlp.utils.DownloadError as e:
            error_str = str(e)
            logger.warning(f"⚠️ TikTok attempt {attempt + 1} failed: Standard method blocked")
            
            # Check for specific errors that indicate we should stop trying
            if any(keyword in error_str.lower() for keyword in ['not found', '404', 'unavailable', 'private']):
                return False, "Video not found or unavailable"
            
            # For rate limiting, wait a bit before retry
            if "429" in error_str or "rate limit" in error_str.lower():
                if attempt < retries - 1:
                    time.sleep(2 ** attempt)  # Exponential backoff
                continue
            
        except Exception as e:
            logger.warning(f"⚠️ TikTok attempt {attempt + 1} unexpected error: {e}")
            
        # Small delay between retries
        if attempt < retries - 1:
            time.sleep(1)
    
    # Method 2: Try with different extractor args
    try:
        logger.info("🎵 TikTok fallback: Different extractor settings")
        
        fallback_opts = base_opts.copy()
        fallback_opts.update({
            'format': 'best',
            'http_headers': {
                'User-Agent': 'TikTok 26.2.0 rv:262018 (iPhone; iOS 14.4.2; en_US) Cronet',
                'Accept': '*/*',
            },
            'extractor_args': {
                'tiktok': {
                    'webpage_download': True,  # Force webpage extraction
                }
            }
        })
        
        with yt_dlp.YoutubeDL(fallback_opts) as ydl:
            ydl.download([video_url])
        
        if os.path.exists(output_path) and os.path.getsize(output_path) > 1024:
            logger.info("✅ TikTok download successful (fallback method)")
            return True, None
            
    except Exception as e:
        logger.warning(f"⚠️ TikTok fallback method failed: {e}")
    
    return False, "All TikTok download methods failed"


def format_tiktok_error(error: str) -> str:
    """Format TikTok-specific errors with helpful guidance"""
    if "not found" in error.lower() or "404" in error:
        return "🎵 TikTok video not found or may be private. Please check your link."
    elif "rate limit" in error.lower() or "429" in error:
        return "🎵 TikTok is temporarily limiting requests. Try again in a few minutes."
    elif "unavailable" in error.lower():
        return "🎵 TikTok video is unavailable in this region or has been removed."
    else:
        return f"🎵 TikTok download failed: {error}. Try using `/resyncmp4` as alternative."    


def find_downloaded_file(base_path):
    """Find the actual downloaded file when yt-dlp might have used a different extension"""
    import glob
    import os
    
    # Common video extensions yt-dlp might use
    possible_extensions = ['.mp4', '.webm', '.mkv', '.avi', '.mov', '.flv', '.m4v']
    
    # First check if the exact file exists
    if os.path.exists(base_path + '.mp4'):
        return base_path + '.mp4'
    
    # Check for files with different extensions
    for ext in possible_extensions:
        potential_path = base_path + ext
        if os.path.exists(potential_path):
            logger.info(f"📁 Found downloaded file: {potential_path}")
            return potential_path
    
    # Use glob to find any file starting with our base path
    pattern = base_path + '*'
    matches = glob.glob(pattern)
    
    if matches:
        # Filter out thumbnail files and other non-video files
        video_files = [f for f in matches if not any(skip in f for skip in ['.jpg', '.png', '.txt', '.info.json'])]
        if video_files:
            logger.info(f"📁 Found downloaded file via glob: {video_files[0]}")
            return video_files[0]
    
    logger.error(f"❌ No downloaded file found for base path: {base_path}")
    return None


def download_audio_high_quality(audio_url: str, audio_path: str, logger, cookiefile=None):
    """Download audio in the highest quality possible - no compression"""
    try:
        logger.info(f"🎵 HIGH QUALITY AUDIO DOWNLOAD: {audio_url}")
        
        if "spotify.com/track/" in audio_url:
            return download_spotify_track(audio_url, audio_path, logger)
        
        if 'youtube.com' in audio_url or 'youtu.be' in audio_url:
            audio_url = clean_youtube_url(audio_url)
        
        if audio_url.endswith(".mp3"):
            r = requests.get(audio_url)
            r.raise_for_status()
            with open(audio_path, "wb") as f:
                f.write(r.content)
            logger.info(f"[✅] Direct MP3 downloaded to {audio_path}")
            return True, ""
        else:
            # High-quality yt-dlp settings - best possible audio
            ydl_opts = {
                'format': 'bestaudio[ext=m4a]/bestaudio/best',  # Prefer M4A, then best audio
                'outtmpl': audio_path.replace(".mp3", ""),
                'postprocessors': [{
                    'key': 'FFmpegExtractAudio',
                    'preferredcodec': 'mp3',
                    'preferredquality': '0',  # 0 = highest quality, no compression
                }],
                'noplaylist': True,
                'quiet': True,
                'no_warnings': True,
            }
            
            if cookiefile:
                ydl_opts['cookiefile'] = cookiefile
                logger.info(f"🍪 Using cookies for high-quality audio download")
            
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([audio_url])
            
            # Find the actual downloaded file
            final_path = resolve_mp3_path(audio_path)
            if final_path and os.path.exists(final_path):
                if final_path != audio_path:
                    os.rename(final_path, audio_path)
                duration = get_duration(audio_path)
                if duration > 0:
                    logger.info(f"[✅] High-quality audio downloaded: {duration:.1f}s")
                    return True, ""
                else:
                    return False, "Invalid or corrupt audio file"
            return False, "High-quality audio download failed"
            
    except Exception as e:
        logger.warning(f"[⚠️] High-quality audio download failed: {e}")
        return False, format_user_error(e)


def sanitize_filename(title):
    """Clean up a title to be safe for use as a filename"""
    import re
    import unicodedata
    
    if not title:
        return "untitled"
    
    # Convert to ASCII, replacing non-ASCII chars
    # This will convert "на грани болевого порога" to something like "na_grani_bolevogo_poroga"
    title = unicodedata.normalize('NFKD', title)
    title = title.encode('ascii', 'ignore').decode('ascii')
    
    # Remove or replace problematic characters
    title = re.sub(r'[<>:"/\\|?*]', '_', title)
    
    # Replace multiple spaces/underscores with single underscore
    title = re.sub(r'[\s_]+', '_', title)
    
    # Remove leading/trailing whitespace and underscores
    title = title.strip('_').strip()
    
    # Ensure it's not empty after cleaning
    if not title or title in ['', '.', '..']:
        title = "untitled"
    
    # Limit length
    if len(title) > 100:
        title = title[:97] + "..."
    
    logger.info(f"🏷️ Sanitized filename: '{title}'")
    return title


def clean_soundcloud_url(url):
    """Clean SoundCloud URLs to remove problematic parameters"""
    try:
        parsed = urlparse(url)
        
        # For SoundCloud, we only want the base path without query parameters
        # This removes playlist info, tracking params, etc.
        cleaned_url = urlunparse((
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            '',  # Remove params
            '',  # Remove query
            ''   # Remove fragment
        ))
        
        return cleaned_url
    except Exception:
        # If URL parsing fails, return original
        return url


def parse_instagram_carousel_index(url):
    """
    Extract carousel/album index from Instagram URL
    
    Instagram posts can have multiple images/videos (carousels)
    URL format: instagram.com/p/ABC123/?img_index=2
    
    This function:
    1. Extracts the img_index parameter (which item in the carousel)
    2. Cleans the URL by removing that parameter
    3. Returns both for yt-dlp to download the specific item
    
    Example:
        Input: "instagram.com/p/ABC/?img_index=3"
        Output: ("instagram.com/p/ABC/", 3)
    """
    try:
        parsed = urlparse(url)
        query_params = parse_qs(parsed.query)
        
        # Look for img_index parameter
        if 'img_index' in query_params:
            carousel_index = int(query_params['img_index'][0])
            
            # Clean URL by removing img_index parameter
            clean_params = {k: v for k, v in query_params.items() if k != 'img_index'}
            clean_query = '&'.join([f"{k}={v[0]}" for k, v in clean_params.items()])
            
            clean_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
            if clean_query:
                clean_url += f"?{clean_query}"
                
            return clean_url, carousel_index
            
        return url, 1
        
    except Exception as e:
        logger.warning(f"Failed to parse Instagram carousel index: {e}")
        return url, 1


def download_instagram_fallback(url: str, output_path: str, logger=None) -> tuple[bool, str]:
    """
    Fallback method to download Instagram videos without login,
    by scraping the direct MP4 URL from the page source.
    """
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 15_2 like Mac OS X) "
                          "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/15.2 Mobile/15E148 Safari/604.1"
        }

        resp = requests.get(url, headers=headers)
        if resp.status_code != 200:
            return False, f"Failed to load Instagram page (status {resp.status_code})"

        # Attempt to extract video URL from source
        match = re.search(r'"video_url":"([^"]+)"', resp.text)
        if not match:
            return False, "Direct video URL not found in page"

        video_url = match.group(1).replace("\\u0026", "&").replace("\\", "")
        video_resp = requests.get(video_url, headers=headers)
        if video_resp.status_code != 200:
            return False, f"Failed to download Instagram video (status {video_resp.status_code})"

        with open(output_path, "wb") as f:
            f.write(video_resp.content)

        if logger:
            logger.info(f"[✅] Fallback: Downloaded Instagram video to {output_path}")
        return True, ""
    except Exception as e:
        if logger:
            logger.warning(f"[Fallback] Instagram download failed: {e}")
        return False, str(e)   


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


from backend.media.ffmpeg_ops import cleanup_tmp_files, safe_cleanup

def create_loop_embed(user_id: int, command_name: str, audio_source: str, loop_info: dict = None) -> discord.Embed:
    """Creates a Discord embed for loopaudio command results."""
    
    # Format audio source
    if audio_source.endswith(('.mp3', '.wav', '.m4a')):
        audio_info = f"🎵 Audio: `{audio_source}`"
    else:
        audio_info = f"🎵 Audio: `{audio_source}`"

    description = f"📽️ <@{user_id}> used `{command_name}`\n{audio_info}"
    
    # Add loop information if provided
    if loop_info:
        loop_count = loop_info.get("loop_count", 5)
        segment_duration = loop_info.get("segment_duration", 0)
        description += f"\n🔄 Looped {loop_count}x ({segment_duration:.1f}s segment)"

    return discord.Embed(
        description=description,
        color=discord.Color.green()
    )


def create_resync_embed(user_id: int, command_name: str, audio_link: str, audio_offset: float = None, loop_info: dict = None, video_url: str = None, show_promo: bool = False, watermark_failed: bool = False) -> discord.Embed:
    """
    Create Discord embed showing resync details
    
    EMBED CONTENTS:
    - User who ran the command
    - Song/audio source (with clickable link if available)
    - Audio offset timestamp (when provided by auto-sync)
    - Usage limits remaining (for free users)
    - Promo messages or tips
    
    SPECIAL FORMATTING:
    - SoundCloud: Uses clean display URLs (not API URLs)
    - Spotify: Shows "[song] by [artist]" format
    - Uploaded files: Shows filename only
    - Video URLs: Adds video link for YouTube videos
    """
    # Handle loopaudio command differently
    if command_name == "loopaudio":
        if audio_link.endswith(('.mp3', '.wav', '.m4a')):
            audio_info = f"🎵 Audio: `{audio_link}`"
        else:
            audio_info = f"🎵 Audio: `{audio_link}`"
        
        description = f"📽️ <@{user_id}> used `{command_name}`\n{audio_info}"
        
        if loop_info:
            loop_count = loop_info.get("loop_count", 5)
            segment_duration = loop_info.get("segment_duration", 0)
            description += f"\n🔄 Looped {loop_count}x ({segment_duration:.1f}s segment)"
            
        return discord.Embed(description=description, color=discord.Color.green())
    
    # Original logic for other commands
    if audio_link.startswith("[") and "](" in audio_link and audio_link.endswith(")"):
        song_info = f"🎵 {audio_link}"
    elif audio_link.startswith("http://") or audio_link.startswith("https://"):
        song_info = f"[🎵 Song](<{audio_link}>)"
    elif audio_link == "random database track" or audio_link == "track will be determined by API":
        song_info = "🎵 Song: `uploaded file`"
    else:
        filename = audio_link if audio_link.endswith(".mp3") else audio_link
        song_info = f"🎵 Song: `{filename}`"

    # Add clean timestamp if provided 
    if audio_offset is not None:
        total_seconds = int(round(audio_offset))
        minutes = total_seconds // 60
        seconds = total_seconds % 60
        timestamp = f"⏰ Audio starts at: `{minutes}:{seconds:02d}`"
        description = (
            f"📽️ <@{user_id}> used `{command_name}`\n"
            f"{song_info}\n"
            f"{timestamp}"
        )
    else:
        description = (
            f"📽️ <@{user_id}> used `{command_name}`\n"
            f"{song_info}"
        )
    manual_commands = ["resyncmedia", "resyncmp4", "resyncmp3"]
    if video_url and ("youtube.com" in video_url or "youtu.be" in video_url):
        description += f"\n🎥 [Video]({video_url})"
    if watermark_failed:
        description += f"\n\n*Note: Couldn't apply watermark due to technical issues, so here's your video without it!*"
    if show_promo:
        description += Config.SHOW_PROMO
    if command_name in manual_commands:
        description += f"\n\nUse /guide for a short guide on how to make the most out of manual resyncing!"
    description += f"\n\nEnjoying ResyncBot? Consider leaving a review [here](https://top.gg/bot/1372406004515475577#reviews) or donating using /donate!"
    return discord.Embed(description=description, color=discord.Color.blurple())


def format_resync_error(error: str) -> str:
    if "spotify" in error.lower() and "youtube" in error.lower():
        return f"{error}"
    if "sign in to confirm" in error.lower() or "cookies" in error.lower():
        return "Audio requires login — my SoundCloud/YouTube cookies may be expired. Try `/resyncmp3` instead."
    if "404" in error or "not found" in error.lower():
        return "Audio not found — the link may be invalid or removed."
    if "fallback_failed" in error:
        return "All audio download attempts failed — maybe you used the incorrect audio link?"
    return error


def save_progress_to_db(session_id: str, message: str):
    import psycopg
    try:
        conn = psycopg.connect(Config.DATABASE_URL)
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO progress_updates (session_id, message, updated_at)
            VALUES (%s, %s, NOW())
            ON CONFLICT (session_id)
            DO UPDATE SET message = EXCLUDED.message, updated_at = NOW();
        """, (session_id, message))
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        logger.warning(f"[PROGRESS_DB] Failed to save progress: {e}")


def edit_progress(token, app_id, message_id, content, session_id=None, progress_queues=None):
    global _last_progress_update
    if time.time() - _last_progress_update < Config.PROGRESS_UPDATE_INTERVAL:
        return  # Skip if last update was too recent
    _last_progress_update = time.time()

    url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}/messages/{message_id}"
    headers = {"Content-Type": "application/json"}
    data = {"content": content}
    try:
        r = requests.patch(url, headers=headers, json=data)
        logger.info(f"[PATCH] Status: {r.status_code} | Response: {r.text}")
        r.raise_for_status()
    except Exception as e:
        logger.warning(f"Failed to update progress message: {e}")


def edit_progress_web(message, session_id):
    logger.info(f"[WEB_PROGRESS] Updating: '{message}' for session '{session_id}'")
    save_progress_to_db(session_id, message)


def send_combined_video_response(video_path, audio_path, output_path, combine_with_ffmpeg, send_file, logger, extra_headers=None):
    """Combines video and audio, sends final video as Flask response."""
    try:
        combine_with_ffmpeg(video_path, audio_path, output_path)
        logger.info(f"[📤] Sending final video: {output_path}")
        
        headers = {"X-Temp-Path": output_path}
        if extra_headers:
            headers.update(extra_headers)
            
        return send_file(output_path, mimetype="video/mp4", as_attachment=True), 200, headers
    except ProcessingError:
        raise
    except Exception as e:
        raise ProcessingError(f"Failed to send video response: {e}", "❌ Failed to process final video")


async def post_to_resync_api(url, form: aiohttp.FormData, headers):
    logger.info(f"🌐 Sending request to Resync API: {url}")
    timeout = aiohttp.ClientTimeout(total=120)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        try:
            async with session.post(url, data=form, headers=headers) as response:
                logger.info(f"📩 API status: {response.status}")
                logger.info(f"📩 API headers: {dict(response.headers)}")

                if response.status != 200:
                    logger.info(f"[DEBUG] API returned status {response.status}")
                    # Always return 6-tuple
                    try:
                        error_json = await response.json()
                        return None, None, error_json.get("error", "Unknown error."), None, None, None
                    except Exception:
                        text = await response.text()
                        logger.error(f"❌ API error response body: {repr(text)}")
                        if "<html>" in text.lower():
                            return None, None, "⚠️ API Internal Server Error (500).", None, None, None
                        if not text.strip():
                            text = "No response body."
                        return None, None, f"Unexpected error: {text}", None, None, None

                output_bytes = await response.read()
                if not output_bytes:
                    return None, None, "API responded with empty content.", None, None, None

                temp_path = response.headers.get("X-Temp-Path")
                filename = response.headers.get("X-Filename")

                track_info = None
                audio_offset = None

                if response.headers.get("X-Selected-Song"):
                    track_info = {
                        "song": urllib.parse.unquote(response.headers.get("X-Selected-Song")),
                        "artist": urllib.parse.unquote(response.headers.get("X-Selected-Artist")),
                        "url": response.headers.get("X-Selected-URL"),
                        "platform": response.headers.get("X-Selected-Platform"),
                    }

                if response.headers.get("X-Audio-Offset"):
                    try:
                        audio_offset = float(response.headers.get("X-Audio-Offset"))
                    except Exception:
                        audio_offset = None

                logger.info(f"✅ Received {len(output_bytes)} bytes from API.")
                return output_bytes, temp_path, None, track_info, audio_offset, filename

        except asyncio.TimeoutError:
            logger.error("⏱️ Resync API request timed out.")
            return None, None, "Resync API request timed out. This sometimes happens when my memory gets overloaded, try the same command again!", None, None, None
        except Exception as e:
            logger.error(f"❌ Resync API request failed: {e}")
            return None, None, format_user_error(e), None, None, None


async def run_resync_job(bot, interaction, msg, form, api_endpoint, user_id, command_name, audio_source, video_source=None, show_promo=False, usage_type: str | None = None, headers: dict | None = None):
    temp_path = None
    try:
        logger.info(f"[DEBUG] ===== JOB START for user {user_id} =====")
        logger.info(f"[DEBUG] Command: {command_name}")
        logger.info(f"[DEBUG] API endpoint: {api_endpoint}")
        await msg.edit(content=f"🎬 Resync starting...")
        try:
            msg = await msg.channel.fetch_message(msg.id)
            logger.info(f"[DEBUG] Refetched message content: {msg.content}")
        except Exception as e:
            logger.error(f"[DEBUG] Could not refetch message: {e}")

        logger.info(f"[DEBUG] Message edited successfully")
        if usage_type:
            try:
                premium_manager.log_command_usage(user_id, usage_type)
            except Exception as e:
                logger.warning(f"Usage logging failed (non-fatal): {e}")

        output_bytes, temp_path, error, track_info, audio_offset, filename = await post_to_resync_api(api_endpoint, form, headers=headers)

        logger.info(f"[DEBUG] post_to_resync_api returned - error: '{error}'")
        logger.info(f"[DEBUG] error type: {type(error)}")
        if error:
            logger.info(f"[DEBUG] Raw error: {repr(error)}")  # Use repr() to see exact string
            logger.info(f"[DEBUG] Error starts with VIDEO_: {'VIDEO_' in error}")
            logger.info(f"[DEBUG] Error starts with 🔗: {'🔗' in error}")
            if 'cannot connect to host' in error.lower() or 'fly.dev' in error.lower():
                logger.info("[DEBUG] Ignoring transient connection error")
                error = None

            if error:  # Only show error if it wasn't cleared above
                # Video error
                if any(prefix in error for prefix in ['VIDEO_', '🔗', 'Instagram']):
                    await msg.edit(content=f"❌ {error}")
                else:
                    # Audio error
                    await msg.edit(content=f"❌ API Error: {format_resync_error(error)}")
                safe_log_command(
                    bot, interaction, command_name,
                    {
                        "video_source": video_source,
                        "audio_source": audio_source
                    },
                    status="fail",
                    error=error
                )
                return

        # If we got track info from the API (random track selection), use it
        if track_info:
            song = track_info.get('song', 'Unknown Song')
            artist = track_info.get('artist', 'Unknown Artist') 
            url = track_info.get('url')
            
            if url:
                if track_info.get('platform') == 'soundcloud':
                    display_url = get_soundcloud_display_url(url, song, artist)
                    if display_url:
                        if artist and artist.strip():
                            audio_source = f"[{song} by {artist}]({display_url})"
                        else:
                            audio_source = f"[{song}]({display_url})"
                    else:
                        if artist and artist.strip():
                            audio_source = f"{song} by {artist}"
                        else:
                            audio_source = f"{song}"
                else:
                    if artist and artist.strip():
                        audio_source = f"[{song} by {artist}]({url})"
                    else:
                        audio_source = f"[{song}]({url})"
            else:
                # No URL available
                if artist and artist.strip():
                    audio_source = f"🎵 {song} by {artist}"
                else:
                    audio_source = f"🎵 {song}"
                
            logger.info(f"🎵 Using selected track info: {audio_source}")   
        
        # Fetching the global watermark failed flag
        watermark_failed = getattr(sys.modules[__name__], 'watermark_failed_flag', False)
    
        embed = create_resync_embed(
            user_id=user_id,
            command_name=command_name,
            audio_link=audio_source,
            audio_offset=audio_offset,
            video_url=video_source,
            show_promo=show_promo,
            watermark_failed=watermark_failed
        )


        # Resetting watermark failed flag after use
        if hasattr(sys.modules[__name__], 'watermark_failed_flag'):
            delattr(sys.modules[__name__], 'watermark_failed_flag')     
        if temp_path and os.path.exists(temp_path):
            with open(temp_path, "rb") as f:
                file = discord.File(f, filename="resynced.mp4")
        else:
            file = discord.File(io.BytesIO(output_bytes), filename="resynced.mp4")

        manual_commands = {"resyncmp4", "resyncmp3", "resyncmedia"}
        random_commands = {"resyncrandomfile", "resyncrandommedia"}
        auto_commands   = {"autoresyncmp4"}

        if Config.PREMIUM_ENABLED:
            try:
                usage = premium_manager.get_user_usage_stats(user_id)
                is_premium = usage.get("is_premium", False)

                if command_name in manual_commands:
                    if not is_premium:
                        rr_used = usage.get("random_resync", 0)
                        ar_used = usage.get("auto_resync", 0)
                        rr_left = max(0, Config.RANDOM_LIMITS - rr_used)
                        ar_left = max(0, Config.AUTO_LIMITS - ar_used)
                        if rr_left > 0:
                            embed.add_field(
                                name="You have some random resyncs remaining!",
                                value=f"{rr_left} left today (used {rr_used}/{Config.RANDOM_LIMITS})",
                                inline=False
                            )
                        if ar_left > 0:
                            embed.add_field(
                                name="You have some auto resyncs remaining!",
                                value=f"{ar_left} left today (used {ar_used}/{Config.AUTO_LIMITS})",
                                inline=False
                            )
                elif command_name in random_commands and not is_premium:
                    rr_used = usage.get("random_resync", 0)
                    rr_left = max(0, Config.RANDOM_LIMITS - rr_used)
                    embed.add_field(
                        name="Random Resyncs Remaining:",
                        value=f"{rr_left} left today (used {rr_used}/{Config.RANDOM_LIMITS})",
                        inline=False
                    )
                    embed.set_footer(text="Limits reset daily at midnight UTC, you can use /vote to reset your limits, or upgrade to premium for unlimited resyncs!")

                elif command_name in auto_commands and not is_premium:
                    ar_used = usage.get("auto_resync", 0)
                    ar_left = max(0, Config.AUTO_LIMITS - ar_used)
                    embed.add_field(
                        name="Auto Resyncs Remaining:",
                        value=f"{ar_left} left today (used {ar_used}/{Config.AUTO_LIMITS})",
                        inline=False
                    )
                    embed.set_footer(text="Limits reset daily at midnight UTC, you can use /vote to reset your limits, or upgrade to premium for unlimited resyncs!")
                if is_premium:
                    embed.add_field(
                        name="You're a premium user! Thanks for supporting ResyncBot.",
                    )
            except Exception as _e:
                logger.warning(f"Could not append quota fields: {_e}")
            
        try:
            await msg.edit(
                content=f"<@{user_id}> ✅ Resync complete!",
                embed=embed,
                attachments=[file]
            )
        except discord.Forbidden as e:
            # Handle Discord permission errors specifically
            if hasattr(e, 'code') and e.code == 50013:
                # Missing permissions error
                try:
                    # Try to send without attachment first to see if we can at least send messages
                    await msg.edit(content="🚫 Whoops! Looks like I don't have permissions to send videos in this channel.")
                    
                    # Try to DM the user as fallback
                    try:
                        user = bot.get_user(user_id)
                        if user:
                            await user.send(
                                content="✅ Your resync completed! Here's your video (sent via DM due to channel permissions):",
                                embed=embed,
                                file=file
                            )
                            # Update the channel message to let them know
                            await msg.edit(content="🚫 Whoops! Looks like I don't have permissions to send videos in this channel. Check your DMs! 📨")
                        else:
                            await msg.edit(content="🚫 Whoops! Looks like I don't have permissions to send videos in this channel, and I couldn't DM you either. Please check the bot's permissions!")
                    except discord.Forbidden:
                        # Can't DM the user either
                        await msg.edit(content="🚫 Whoops! Looks like I don't have permissions to send videos in this channel, and I couldn't DM you either. Please ask a server admin to check the bot's permissions!")
                    except Exception as dm_error:
                        logger.error(f"Failed to send DM fallback: {dm_error}")
                        await msg.edit(content="🚫 Whoops! Looks like I don't have permissions to send videos in this channel. Please ask a server admin to give me 'Attach Files' permissions!")
                        
                except discord.Forbidden:
                    # Can't even edit messages - log this and try followup
                    logger.error(f"No message permissions in channel for user {user_id}")
                    try:
                        await interaction.followup.send(
                            content=f"<@{user_id}> 🚫 I don't have permissions to send messages or files in that channel. Please ask a server admin to check my permissions!",
                            ephemeral=True
                        )
                    except Exception as followup_error:
                        logger.error(f"Could not send followup either: {followup_error}")
            else:
                # Other Discord forbidden error
                await msg.edit(content="🚫 Discord permissions error. Please ask a server admin to check the bot's permissions!")
                
        except TypeError:
            # Handle the existing TypeError case (Discord.py version compatibility)
            await msg.edit(content="✅ Resync complete! Sending separately...")
            try:
                await interaction.followup.send(
                    content=f"<@{user_id}>",
                    embed=embed,
                    file=file
                )
            except discord.Forbidden:
                # Permission error on followup too
                try:
                    await interaction.followup.send(
                        content=f"<@{user_id}> ✅ Resync complete! But I don't have permissions to send the video file. Please ask a server admin to give me 'Attach Files' permissions!",
                        ephemeral=True
                    )
                except Exception:
                    logger.error("Could not send any response due to permissions")
            except Exception as followup_error:
                logger.error(f"Followup send failed: {followup_error}")
                await msg.edit(content=f"⚠️ Resync succeeded, but failed to upload: `{followup_error}`")
            
            try:
                await msg.delete()
            except Exception as e:
                logger.warning(f"⚠️ Could not delete queue message: {e}")
                
        except Exception as e:
            # Handle any other unexpected errors during upload
            logger.error(f"[❌ Upload Failed] {e}")
            error_msg = "⚠️ Resync succeeded, but failed to upload"
            
            # Check if it might be a permission issue even if not caught above
            if "403" in str(e) or "Forbidden" in str(e) or "permissions" in str(e).lower():
                error_msg = "🚫 Whoops! Looks like I don't have permissions to send videos in this channel. Please ask a server admin to give me 'Attach Files' permissions!"
            else:
                error_msg += f": `{e}`"
            
            await msg.edit(content=error_msg)

        safe_log_command(
            bot, interaction, command_name,
            {
                "video_source": video_source,
                "audio_source": audio_source
            },
            status="success",
            file=file
        )

    except Exception as e:
        logger.info(f"[DEBUG] ===== EXCEPTION CAUGHT =====")
        logger.info(f"[DEBUG] Exception type: {type(e).__name__}")
        logger.info(f"[DEBUG] Exception message: {str(e)}")
        logger.error(f"❌ Unexpected error in resync job: {e}")
        logger.error("🔍 Full stack trace:\n%s", traceback.format_exc())
        try:
            error_message = format_user_error(e)
            await msg.edit(content=error_message)
        except Exception as discord_err:
            logger.error(f"Could not send error to user: {discord_err}")

        safe_log_command(
            bot, interaction, command_name,
            {
                "video_source": video_source,
                "audio_source": audio_source
            },
            status="fail",
            error=str(e)
        )

    finally:
        if temp_path:
            # CRITICAL: Always cleanup temp files to prevent disk space issues
            # The /tmp/ directory can fill up fast with video files
            # Even if an error occurred, we must clean up
            safe_cleanup(temp_path)



from backend.legacy_routes.shared import *  # noqa: F403
from backend.legacy_routes.system import format_file_size, get_current_performance_stats, require_api_secret

@app.route("/loopaudio", methods=["POST"])
def loopaudio():
    """Handle audio looping for editing inspiration"""
    token = request.form.get("token", default='')
    app_id = request.form.get("application_id", default='')
    message_id = request.form.get("message_id", default='')

    audio_path = output_path = raw_audio_path = None

    try:
        # Validate inputs
        audio_file = request.files.get("audio_file")
        start_time = request.form.get("start_time", default='')
        end_time = request.form.get("end_time", default='')
        loop_count = int(request.form.get("loop_count", default='5'))

        if not audio_file:
            raise ValidationError("Missing required files", "Missing audio file")
        
        if not start_time or not end_time:
            raise ValidationError("Missing time parameters", "Missing start_time or end_time")

        # Validate and parse timestamps
        try:
            start_seconds = parse_timestamp(start_time)
            end_seconds = parse_timestamp(end_time)
        except ValueError as ve:
            raise ValidationError(f"Invalid timestamp: {ve}", f"Invalid timestamp format: {ve}")

        # Validate time logic
        if start_seconds >= end_seconds:
            raise ValidationError(
                "Invalid time range", 
                f"⏰ Start time ({start_seconds:.1f}s) must be before end time ({end_seconds:.1f}s)"
            )

        segment_duration = end_seconds - start_seconds
        if segment_duration > 30:  # Max 30 second segments
            raise ValidationError(
                "Segment too long",
                f"⏰ Audio segment too long ({segment_duration:.1f}s). Maximum 30 seconds per loop."
            )

        # Set up file paths
        audio_path = f"/tmp/{uuid.uuid4()}.mp3"
        output_path = f"/tmp/{uuid.uuid4()}_looped.mp3"
        raw_audio_path = f"/tmp/{uuid.uuid4()}_raw"

        # Update Discord message to show progress (prevents "bot not responding" errors)
        # This sends progress updates back to the Discord bot which edits the user's message
        edit_progress(token, app_id, message_id, "📥 Processing audio file... (20%)")

        # Save uploaded audio
        audio_bytes = audio_file.read()
        with open(raw_audio_path, "wb") as f:
            f.write(audio_bytes)

        # Check if audio file is actually a video and extract audio if needed
        is_video = is_valid_video_file(raw_audio_path, logger)
        
        if is_video:
            logger.info("🎥 Detected video file as audio source. Extracting audio...")
            if not extract_audio_from_video(raw_audio_path, audio_path):
                raise ProcessingError("Audio extraction failed", "❌ Failed to extract audio from the provided file.")
        else:
            # Copy raw audio to final path
            with open(audio_path, "wb") as f:
                f.write(audio_bytes)

        # Get audio duration for validation
        audio_duration = get_duration(audio_path)
        
        if audio_duration <= 0:
            raise ProcessingError("Invalid audio file", "❌ Invalid or corrupted audio file.")

        # Validate time ranges against actual audio duration
        if start_seconds >= audio_duration:
            raise ValidationError(
                f"Start time exceeds duration",
                f"📏 Start time ({start_seconds:.1f}s) exceeds audio length ({audio_duration:.1f}s)"
            )
        
        if end_seconds > audio_duration:
            end_seconds = audio_duration
            logger.info(f"Adjusted end time to audio duration: {end_seconds:.1f}s")

        edit_progress(token, app_id, message_id, f"🔄 Creating {loop_count}x loop... (60%)")

        # Create the looped audio using FFmpeg
        loop_audio_ffmpeg(audio_path, start_seconds, end_seconds, loop_count, output_path)

        edit_progress(token, app_id, message_id, "📤 Finalizing looped audio... (90%)")
        
        # Send the looped audio file
        logger.info(f"[📤] Sending looped audio: {output_path}")
        return send_file(output_path, mimetype="audio/mpeg", as_attachment=True, download_name="looped_audio.mp3"), 200, {
            "X-Temp-Path": output_path,
            "X-Loop-Count": str(loop_count),
            "X-Segment-Duration": str(end_seconds - start_seconds)
        }

    except (ValidationError, ProcessingError):
        raise
    except Exception as e:
        logger.exception("LoopAudio failed")
        raise ProcessingError(f"Unexpected processing error: {e}", format_user_error(e))
    finally:
        # CRITICAL: Always cleanup temporary files to prevent disk space issues
        # /tmp/ can fill up quickly with video files if not cleaned properly
        safe_cleanup(audio_path, output_path, raw_audio_path)


@app.route("/downloadaudio", methods=["POST"])
def downloadaudio():
    """Handle audio download requests"""
    try:
        if request.method == "OPTIONS":
            return ("", 200)
        
        require_api_secret()

        token = request.form.get("token", default='')
        app_id = request.form.get("application_id", default='')
        message_id = request.form.get("message_id", default='')
        user_id = request.form.get("user_id", default='')
        
        audio_path = trimmed_audio = None
        audio_title = "downloaded_audio"

        try:
            # Validate inputs
            audio_url = request.form.get("audio_url", default='')
            if not audio_url:
                raise ValidationError("Missing audio URL", "Missing audio_url")

            # Validate timestamps
            try:
                start_seconds = parse_timestamp(request.form.get("start_time", "0"))
                end_seconds = parse_timestamp(request.form.get("end_time", "0"))
            except ValueError as ve:
                raise ValidationError(f"Invalid timestamp: {ve}", f"Invalid timestamp format: {ve}")
            
            if not audio_url.endswith('.mp3') and not is_discord_cdn(audio_url):
                try:
                    info_opts = {
                        'quiet': True,
                        'no_warnings': True,
                        'extract_flat': False,
                        'skip_download': True,
                        'noplaylist': True,
                        'age_limit': 99,
                        'geo_bypass': True,
                        'geo_bypass_country': 'US',
                        'http_headers': {
                            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
                            'Accept-Language': 'en-US,en;q=0.9',
                        },
                        'youtube_include_dash_manifest': False,
                        'writesubtitles': False,
                        'writeautomaticsub': False,
                        'writedescription': False,
                        'writeinfojson': False,
                    }
                    
                    # Get cookies file for age-restricted or login-required videos
                    # Cookies are stored in data/cookies.txt and ignored by git
                    # Different platforms (YouTube, TikTok) may require different cookie files
                    cookiefile = None                    
                    if 'youtube.com' in audio_url or 'youtu.be' in audio_url:
                        cookiefile = get_cookiefile_for_url(audio_url)
                        if cookiefile:
                            info_opts['cookiefile'] = cookiefile
                    
                    logger.info(f"🔍 Getting audio info for URL: {audio_url[:50]}...")
                    with yt_dlp.YoutubeDL(info_opts) as ydl:
                        info = ydl.extract_info(audio_url, download=False)
                    
                    if info:
                        # Extract title here - ALWAYS, regardless of duration check
                        audio_title = info.get('title', 'downloaded_audio')
                        audio_title = sanitize_filename(audio_title)
                        logger.info(f"🎵 Audio title: {audio_title}")
                        
                        # THEN do duration check
                        audio_duration_total = info.get('duration', 0)
                        if audio_duration_total:
                            duration_minutes = audio_duration_total / 60
                            logger.info(f"🎵 Audio duration: {duration_minutes:.1f} minutes")
                            
                            # Block very long audio files (20 minutes)
                            max_audio_duration = 1200  # 20 minutes in seconds
                            if audio_duration_total > max_audio_duration:
                                raise ValidationError(
                                    f"Audio too long for download: {duration_minutes:.1f} minutes",
                                    f"🎵 This audio is {duration_minutes:.1f} minutes long. "
                                    f"Audio downloads are limited to 20 minutes to prevent server overload. "
                                    f"Please use a shorter audio file or trim it first."
                                )
                            
                            logger.info(f"✅ Audio duration OK for download: {duration_minutes:.1f} minutes")
                        else:
                            logger.info("🤷‍♂️ No duration found, continuing anyway")
                            
                except ValidationError:
                    raise  # Re-raise duration errors
                except Exception as e:
                    logger.warning(f"⚠️ Could not get audio info: {e}")
                    logger.info("🤷‍♂️ Continuing with generic filename")
            else:
                logger.info("⏭️ Using generic filename for direct MP3/Discord CDN")

            # Set up file paths
            audio_path = f"/tmp/{uuid.uuid4()}.mp3"
            
            # Update Discord message to show progress (prevents "bot not responding" errors)
            # This sends progress updates back to the Discord bot which edits the user's message
            edit_progress(token, app_id, message_id, "🎵 Downloading audio... (50%)")

            # Download audio with high quality settings
            cookiefile = None
            if 'youtube.com' in audio_url or 'youtu.be' in audio_url:
                cookiefile = get_cookiefile_for_url(audio_url)

            success, error_msg = download_audio_high_quality(audio_url, audio_path, logger, cookiefile)
            if not success:
                raise ProcessingError(f"Audio download failed: {error_msg}", format_resync_error(error_msg))

            # Trim audio if requested
            if start_seconds > 0 or end_seconds > 0:
                edit_progress(token, app_id, message_id, "✂️ Trimming audio... (80%)")
                
                audio_duration = get_duration(audio_path)
                if end_seconds == 0:
                    end_seconds = audio_duration
                
                # Validate time ranges
                if start_seconds >= audio_duration:
                    raise ValidationError(
                        f"Start time exceeds duration",
                        f"📏 Start time ({start_seconds:.1f}s) exceeds audio length ({audio_duration:.1f}s)"
                    )
                
                if end_seconds > audio_duration:
                    end_seconds = audio_duration
                    
                trimmed_audio = trim_audio_ffmpeg(audio_path, start_seconds, end_seconds - start_seconds)
                audio_path = trimmed_audio

            edit_progress(token, app_id, message_id, "📤 Finalizing... (95%)")
            
            # Send the audio file
            filename = f"{audio_title}.mp3"
            logger.info(f"[📤] Sending downloaded audio: {audio_path}")
            return send_file(audio_path, mimetype="audio/mpeg", as_attachment=True, download_name=filename), 200, {
                "X-Temp-Path": audio_path,
                "X-Filename": filename
            }

        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            logger.exception("DownloadAudio failed")
            raise ProcessingError(f"Unexpected processing error: {e}", format_user_error(e))
        finally:
            # CRITICAL: Always cleanup temporary files to prevent disk space issues
            # /tmp/ can fill up quickly with video files if not cleaned properly
            safe_cleanup(audio_path, trimmed_audio)
    except ProcessingError as e:
        logger.warning(f"[DOWNLOADAUDIO ERR] {e}")
        return jsonify({"error": e.user_message}), 400
    except Exception as e:
        logger.exception("[DOWNLOADAUDIO UNHANDLED ERROR]")
        return jsonify({"error": f"VIDEO_Internal server error: {e.user_message}"}), 500


@app.route("/downloadvideo", methods=["POST"])
def downloadvideo():
    """Handle video download requests"""
    try:
        if request.method == "OPTIONS":
            return ("", 200)
        
        require_api_secret()

        token = request.form.get("token", default='')
        app_id = request.form.get("application_id", default='')
        message_id = request.form.get("message_id", default='')
        user_id = request.form.get("user_id", default='')
        
        video_path = trimmed_video = None

        try:
            # Validate inputs
            video_url = request.form.get("video_url", default='')
            if not video_url:
                raise ValidationError("Missing video URL", "Missing video_url")

            quality = request.form.get("quality", "best")

            # Validate timestamps
            try:
                start_seconds = parse_timestamp(request.form.get("start_time", "0"))
                end_seconds = parse_timestamp(request.form.get("end_time", "0"))
            except ValueError as ve:
                raise ValidationError(f"Invalid timestamp: {ve}", f"Invalid timestamp format: {ve}")

            # Set up file paths - use a base name without extension
            base_path = f"/tmp/{uuid.uuid4()}"
            video_path = base_path + ".mp4"  # This is our target path
            
            video_title = "downloaded_video"

            # DURATION CHECK: Validate video length before downloading
            # This prevents users from submitting 2-hour videos that would timeout
            # Max duration is configured in Config.MAX_VIDEO_DURATION (usually 10 minutes)
            if not is_discord_cdn(video_url):
                try:
                    # Get video info without downloading (same logic as resyncmedia)
                    info_opts = {
                        'quiet': True,
                        'no_warnings': True,
                        'extract_flat': False,
                        'skip_download': True,
                        'noplaylist': True,

                        'age_limit': 99,
                        'geo_bypass': True,
                        'geo_bypass_country': 'US',

                        'http_headers': {
                            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
                            'Accept-Language': 'en-US,en;q=0.9',
                            'Accept-Encoding': 'gzip, deflate',
                            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                            'Connection': 'keep-alive',
                            'Upgrade-Insecure-Requests': '1',
                        },

                        'youtube_include_dash_manifest': False,
                        'extractor_args': {
                            'youtube': {
                                'skip': ['hls', 'dash'],
                            }
                        },

                        'writesubtitles': False,
                        'writeautomaticsub': False,
                        'writedescription': False,
                        'writeinfojson': False,
                    }
                    
                    # Get cookies file for age-restricted or login-required videos
                    # Cookies are stored in data/cookies.txt and ignored by git
                    # Different platforms (YouTube, TikTok) may require different cookie files
                    cookiefile = get_cookiefile_for_url(video_url)
                    if cookiefile:
                        info_opts['cookiefile'] = cookiefile
                    
                    logger.info(f"🔍 Getting video info for URL: {video_url[:50]}...")
                    with yt_dlp.YoutubeDL(info_opts) as ydl:
                        info = ydl.extract_info(video_url, download=False)
                    
                    if not info:
                        raise ProcessingError("No video info found", "🎥 Invalid video URL. Please check your link and try again.")
                    
                    video_title = info.get('title', 'downloaded_video')
                    video_title = sanitize_filename(video_title)[:50]
                    logger.info(f"📹 Video title: {video_title}")

                    video_duration_total = info.get('duration', 0)
                    
                    if 'instagram.com' not in video_url and video_duration_total:
                        duration_minutes = video_duration_total / 60
                        logger.info(f"Video duration: {duration_minutes:.1f} minutes")
                        
                        if video_duration_total > Config.MAX_DOWNLOAD_VIDEO_DURATION:
                            raise ValidationError(
                                f"Video too long: {duration_minutes:.1f} minutes",
                                f"📏 This video is {duration_minutes:.1f} minutes long. "
                                f"Videos longer than {Config.MAX_DOWNLOAD_VIDEO_DURATION // 60} minutes are not supported. "
                                f"Please use a shorter video or manually download and use `/autoresyncmp4`."
                            )
                    elif 'instagram.com' in video_url:
                        logger.info("Instagram video detected - skipping duration validation")
                    else:
                        # For non-Instagram videos without duration, still error
                        if video_duration_total == 0:
                            raise ProcessingError("Invalid video source", "Invalid video URL...")
                        
                except ValidationError:
                    # Re-raise validation errors to stop the function
                    raise
                except ProcessingError:
                    # Re-raise processing errors to stop the function
                    raise
                except yt_dlp.utils.DownloadError as e:
                    error_str = str(e).lower()
                    logger.info(f"🔍 DEBUG: Instagram check - video_url contains instagram: {'instagram.com' in video_url}")
                    logger.info(f"🔍 DEBUG: Error string: {error_str}")
                    logger.info(f"🔍 DEBUG: Contains rate-limit: {'rate-limit' in error_str}")
                    logger.info(f"🔍 DEBUG: Contains login required: {'login required' in error_str}")
                    if 'instagram.com' in video_url and any(keyword in error_str for keyword in ['rate-limit', 'login required', 'not available']):
                        raise ProcessingError(
                            "Instagram video failed",
                            "📸 Instagram is blocking my download requests right now. "
                            "This is expected with Instagram and happens sometimes, please upload the video using one of the file resync commands instead, or try a YouTube link."
                        )
                    if any(keyword in error_str for keyword in ['not found', '404', 'unavailable', 'private', 'removed']):
                        raise ProcessingError("VIDEO_NOT_FOUND", "🔗 Video not found or unavailable. Please check your video link.")
                    elif any(keyword in error_str for keyword in ['unsupported', 'no suitable formats']):
                        raise ProcessingError("VIDEO_UNSUPPORTED", "🔗 Unsupported video source or format. Please try a different video.")
                    elif any(keyword in error_str for keyword in ['bot', 'authentication', 'cookies']):
                        raise ProcessingError("COOKIES_ERROR", "⚠️ YouTube videos are temporarily unavailable due to authentication issues. Please try using a file upload or a different video source for now. We're working on a fix!")
                    else:
                        raise ProcessingError("VIDEO_ACCESS_FAILED", f"🔗 Could not access video: {str(e)}")
                except Exception as e:
                    logger.warning(f"⚠️ Duration check failed: {e}")
                    raise ProcessingError("VIDEO_VALIDATION_FAILED", "🎥 Invalid video URL or could not validate video. Please check your video link.")

            # Update Discord message to show progress (prevents "bot not responding" errors)
            # This sends progress updates back to the Discord bot which edits the user's message
            edit_progress(token, app_id, message_id, "🎥 Downloading video... (30%)")

            # Configure high-quality download options
            if quality == "best":
                format_selector = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"
            elif quality == "1080p":
                format_selector = "bestvideo[ext=mp4][height<=1080]+bestaudio[ext=m4a]/best[ext=mp4][height<=1080]/best[height<=1080]"
            elif quality == "720p":
                format_selector = "bestvideo[ext=mp4][height<=720]+bestaudio[ext=m4a]/best[ext=mp4][height<=720]/best[height<=720]"
            elif quality == "480p":
                format_selector = "bestvideo[ext=mp4][height<=480]+bestaudio[ext=m4a]/best[ext=mp4][height<=480]/best[height<=480]"
            else:
                format_selector = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"


            ydl_opts = {
                'format': format_selector,
                'outtmpl': base_path + ".%(ext)s",  # Let yt-dlp add the extension
                'merge_output_format': 'mp4',  # Force merge to MP4 when possible
                'noplaylist': True,
                'quiet': True,
                'no_warnings': True,
                'writesubtitles': False,
                'writeautomaticsub': False,
                'writedescription': False,
                'writeinfojson': False,
                'postprocessors': [{
                    'key': 'FFmpegVideoConvertor',
                    'preferedformat': 'mp4',
                }],
                'ffmpeg_location': shutil.which("ffmpeg") or "/usr/bin/ffmpeg",
            }

            cookiefile = get_cookiefile_for_url(video_url)
            if cookiefile:
                ydl_opts['cookiefile'] = cookiefile

            # Download video
            try:
                if is_discord_cdn(video_url):
                    r = requests.get(video_url)
                    r.raise_for_status()
                    with open(video_path, "wb") as f:
                        f.write(r.content)
                    logger.info(f"[✅] Downloaded Discord CDN video to {video_path}")
                elif 'tiktok.com' in video_url:
                    success, error_msg = download_tiktok_with_fallbacks(video_url, video_path)
                    if not success:
                        raise ProcessingError("TikTok download failed", format_tiktok_error(error_msg))
                else:
                    try:
                        download_video_with_retry(video_url, ydl_opts)
                    except RuntimeError as e:
                        if "Instagram" in str(e):
                            raise ProcessingError(
                                "Instagram video failed",
                                "📸 Instagram is blocking this download right now. "
                                "Please upload the video using `/resyncmp4` instead."
                            )
                        if "cookies_expired" in str(e):
                            raise ProcessingError(
                                "Cookies expired",
                                "Looks like my cookies have expired! Try using `/resyncmp4` or `/resyncmp3` until I update them."
                            )
                        raise ProcessingError("Video download failed", f"🔗 Failed to download video: {e}")
                    
                    if not is_valid_video_file(video_path, logger):
                        if 'instagram.com' in video_url:
                            raise ProcessingError("Instagram video unreadable", "🔗 This Instagram video couldn't be processed. Some Instagram carousel items can't be downloaded. Try a different video or use the direct video file upload instead.")
                        raise ProcessingError("Invalid video downloaded", "🔗 Invalid video URL or the video could not be downloaded. Please check your link.")
                    
                    # Find the actual downloaded file (yt-dlp might have added a different extension
                    actual_video_path = find_downloaded_file(base_path)
                    if not actual_video_path:
                        raise ProcessingError("Download failed", "🎥 Video download failed - no file was created.")
                    video_path = actual_video_path

                    # If the actual path is not a .mp4 file, convert it to .mp4
                    if not video_path.endswith(".mp4"):
                        mp4_path = base_path + ".mp4"
                        try:
                            result = subprocess.run([
                                "ffmpeg", "-y", "-i", video_path, "-c:v", "copy", "-c:a", "copy", mp4_path
                            ], stdout=subprocess.PIPE, stderr=subprocess.PIPE)

                            if result.returncode != 0:
                                raise ProcessingError("Video conversion failed", "🎥 Could not convert video to MP4 format.")
                            
                            video_path = mp4_path
                            logger.info(f"[✅] Converted video to MP4: {video_path}")
                        except Exception as e:
                            raise ProcessingError("Video conversion error", f"🎥 Video downloaded but couldn't be converted to MP4: {e}")
                    
                    logger.info(f"[✅] Downloaded video to {video_path}")
                    
                    if not is_valid_video_file(video_path, logger):
                        raise ProcessingError("Invalid video downloaded", "🎥 Invalid video URL or the video could not be downloaded.")

            except Exception as e:
                logger.exception("Video download error")
                raise ProcessingError(f"Video download error: {e}", f"🎥 Could not download video: {format_user_error(e)}")

            video_duration = get_duration(video_path)
            max_duration = Config.MAX_DOWNLOAD_VIDEO_DURATION

            if video_duration > max_duration:
                logger.info(f"📏 Video too long ({video_duration/60:.1f} min), trimming to 10 minutes")
                edit_progress(token, app_id, message_id, "✂️ Video longer than 10 min, trimming... (60%)")
                
                # Force trim to 10 minutes from start
                trimmed_video = trim_video_high_quality(video_path, 0, max_duration)
                video_path = trimmed_video
                
                logger.info(f"✅ Trimmed video to 10 minutes")
            
            # Trim video if requested
            if start_seconds > 0 or end_seconds > 0:
                edit_progress(token, app_id, message_id, "✂️ Trimming video... (70%)")
                
                video_duration = get_duration(video_path)
                if end_seconds == 0:
                    end_seconds = video_duration
                
                # Validate time ranges
                if start_seconds >= video_duration:
                    raise ValidationError(
                        f"Start time exceeds duration",
                        f"📏 Start time ({start_seconds:.1f}s) exceeds video length ({video_duration:.1f}s)"
                    )
                
                if end_seconds > video_duration:
                    end_seconds = video_duration

                # Use high-quality trimming (no compression)
                trimmed_video = trim_video_high_quality(video_path, start_seconds, end_seconds)
                video_path = trimmed_video

            edit_progress(token, app_id, message_id, "📤 Finalizing... (95%)")
            
            filename = f"{video_title}.mp4"
            # Send the video file
            logger.info(f"[📤] Sending downloaded video: {video_path}")
            return send_file(video_path, mimetype="video/mp4", as_attachment=True, download_name=filename), 200, {
                "X-Temp-Path": video_path,
                "X-Filename": filename
            }

        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            logger.exception("DownloadVideo failed")
            raise ProcessingError(f"Unexpected processing error: {e}", format_user_error(e))
        finally:
            # CRITICAL: Always cleanup temporary files to prevent disk space issues
            # /tmp/ can fill up quickly with video files if not cleaned properly
            safe_cleanup(video_path, trimmed_video)
    except ProcessingError as e:
        logger.warning(f"[DOWNLOADVID ERR] {e}")
        return jsonify({"error": e.user_message}), 400
    except Exception as e:
        logger.exception("[DOWNLOADVID UNHANDLED ERROR]")
        return jsonify({"error": f"VIDEO_Internal server error: {e.user_message}"}), 500



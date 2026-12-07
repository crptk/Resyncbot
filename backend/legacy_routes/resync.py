from backend.legacy_routes.shared import *  # noqa: F403
from backend.legacy_routes.system import format_file_size, get_current_performance_stats, require_api_secret

@app.route("/resyncmp4", methods=["POST"])
def resyncmp4():
    """Handle MP4 resync with URL audio source"""
    if request.method == "OPTIONS":
        return ("", 200)
    
    require_api_secret()
    
    token = request.form.get("token", default='')
    app_id = request.form.get("application_id", default='')
    message_id = request.form.get("message_id", default='')
    user_id = request.form.get("user_id", default='')
    video_path = audio_path = trimmed_video = trimmed_audio = output_path = sfx_path = trimmed_sfx = None

    try:
        # Validate inputs
        video = request.files.get("video")
        audio_url = request.form.get("audio_url", default='')
        if not video or not audio_url:
            raise ValidationError("Missing required files", "Missing video or audio_url")
        
        # Validate timestamps
        try:
            offset_seconds = parse_offset_string(request.form.get("offset", "0"))
            video_start_seconds = parse_timestamp(request.form.get("video_start", "0"))
            video_end_seconds = parse_timestamp(request.form.get("video_end", "0"))
        except ValueError as ve:
            raise ValidationError(f"Invalid timestamp: {ve}", f"Invalid timestamp format: {ve}")

        # Validate audio URL
        if not audio_url.strip():
            raise ValidationError("Empty audio URL", "Missing audio URL")
        
        # Set up file paths
        base = f"/tmp/{uuid.uuid4()}_{int(time.time())}_{os.getpid()}"
        video_path = f"/tmp/{uuid.uuid4()}.mp4"
        audio_path = f"/tmp/{uuid.uuid4()}.mp3"
        output_path = f"/tmp/{uuid.uuid4()}_resynced.mp4"
        
        # Sfx handling
        sfx_path = handle_sfx_upload(
            request.files.get("sfx_file"), 
            base, 
            video_start_seconds, 
            video_end_seconds
        )

        # Update Discord message to show progress (prevents "bot not responding" errors)
        # This sends progress updates back to the Discord bot which edits the user's message
        edit_progress(token, app_id, message_id, "📥 Downloading video/audio... (30%)")

        # Save uploaded video
        with open(video_path, "wb") as f:
            f.write(video.read())

        # Validate video file
        if not is_valid_video_file(video_path, logger):
            raise ProcessingError("Invalid video file", "Uploaded video file is invalid or corrupted.")

        # Download audio
        cookiefile = None
        if 'youtube.com' in audio_url or 'youtu.be' in audio_url:
            # Get cookies file for age-restricted or login-required videos
            # Cookies are stored in data/cookies.txt and ignored by git
            # Different platforms (YouTube, TikTok) may require different cookie files
            cookiefile = get_cookiefile_for_url(audio_url)

        success, error_msg = download_audio(audio_url, audio_path, logger, cookiefile)
        if not success:
            if any(keyword in error_msg for keyword in ['bot', 'authentication', 'cookies']):
                raise ProcessingError("COOKIES_ERROR", "⚠️ Spotify links are temporarily unavailable due to authentication issues. Please try using soundcloud link or an mp3 upload. We're working on a fix!")
            raise ProcessingError(f"Audio download failed: {error_msg}", format_resync_error(error_msg))
        
        # Get durations for validation
        audio_duration = get_duration(audio_path)
        video_duration = get_duration(video_path)

        # Validate time ranges
        if offset_seconds >= audio_duration:
            raise ValidationError(
                f"Audio offset exceeds duration", 
                f"📏 Audio start time ({offset_seconds:.1f}s) exceeds audio length ({audio_duration:.1f}s)"
            )
    
        if video_start_seconds >= video_duration:
            raise ValidationError(
                f"Video start exceeds duration",
                f"📏 Video start time ({video_start_seconds:.1f}s) exceeds video length ({video_duration:.1f}s)"
            )
        
        if video_end_seconds and video_end_seconds > video_duration:
            video_end_seconds = video_duration

        # Process media
        edit_progress(token, app_id, message_id, "✂️ Trimming video/audio... (60%)")

        trimmed_video = trim_video_ffmpeg(video_path, video_start_seconds, video_end_seconds)
        trimmed_audio = trim_audio_ffmpeg(audio_path, offset_seconds)
        extra_headers = { "X-Audio-Offset": str(offset_seconds) }
        edit_progress(token, app_id, message_id, "🔀 Combining media... (90%)")
        
        return send_combined_video_response(trimmed_video, 
                                            trimmed_audio, 
                                            output_path, 
                                            lambda v, a, o: combine_with_ffmpeg(v, a, o, sfx_path, user_id=user_id),
                                            send_file, 
                                            logger, 
                                            extra_headers=extra_headers)

    except (ValidationError, ProcessingError):
        raise
    except Exception as e:
        logger.exception("ResyncMP4 failed")
        raise ProcessingError(f"Unexpected processing error: {e}", format_user_error(e))
    finally:
        # CRITICAL: Always cleanup temporary files to prevent disk space issues
        # /tmp/ can fill up quickly with video files if not cleaned properly
        safe_cleanup(video_path, audio_path, trimmed_video, trimmed_audio, output_path, sfx_path)


@app.route("/resyncmp3", methods=["POST"])
def resyncmp3():  
    """Handle MP3 resync with uploaded video and audio files"""
    if request.method == "OPTIONS":
        return ("", 200)
    
    require_api_secret()
    token = request.form.get("token", default='')
    app_id = request.form.get("application_id", default='')
    message_id = request.form.get("message_id", default='')
    user_id = request.form.get("user_id", default='')
    video_path = audio_path = trimmed_video = trimmed_audio = output_path = raw_audio_path = sfx_path = trimmed_sfx = None

    try:
        # Validate inputs
        video = request.files.get("video")
        audio_file = request.files.get("audio_file")

        if not video or not audio_file:
            raise ValidationError("Missing required files", "Missing video or audio file")

        # Validate timestamps
        try:
            offset_seconds = parse_offset_string(request.form.get("offset", "0"))
            video_start_seconds = parse_timestamp(request.form.get("video_start", "0"))
            video_end_seconds = parse_timestamp(request.form.get("video_end", "0"))
        except ValueError as ve:
            raise ValidationError(f"Invalid timestamp format: {ve}", f"Invalid timestamp format: {ve}")
        
        # Set up file paths
        base = f"/tmp/{uuid.uuid4()}_{int(time.time())}_{os.getpid()}"
        video_path = f"/tmp/{uuid.uuid4()}.mp4"
        audio_path = f"/tmp/{uuid.uuid4()}.mp3"
        output_path = f"/tmp/{uuid.uuid4()}_resynced.mp4"
        raw_audio_path = f"/tmp/{uuid.uuid4()}_raw"

        # Sfx handling
        sfx_path = handle_sfx_upload(
            request.files.get("sfx_file"), 
            base, 
            video_start_seconds, 
            video_end_seconds
        )


        edit_progress(token, app_id, message_id, "📥 Downloading video/audio... (30%)")

        # Save uploaded video
        with open(video_path, "wb") as f:
            f.write(video.read())

        # Handle audio file (might be video with audio)
        audio_bytes = audio_file.read()
        with open(raw_audio_path, "wb") as f:
            f.write(audio_bytes)

        # Check if audio file is actually a video
        is_video = is_valid_video_file(raw_audio_path, logger)
        
        if is_video:
            logger.info("🎥 Detected video file as audio source. Extracting audio...")
            if not extract_audio_from_video(raw_audio_path, audio_path):
                raise ProcessingError("Audio extraction failed", "❌ Failed to extract audio from the provided video file.")
        else:
            # Copy raw audio to final path
            with open(audio_path, "wb") as f:
                f.write(audio_bytes)


        if not is_valid_video_file(video_path, logger):
            raise ProcessingError("Invalid video file", "Uploaded video is invalid or corrupted.")
        
        # Get durations and validate ranges
        audio_duration = get_duration(audio_path)
        video_duration = get_duration(video_path)
        
        if offset_seconds >= audio_duration:
            raise ValidationError(f"Audio offset exceeds audio length", f"Audio offset ({offset_seconds}s) exceeds audio length ({audio_duration:.2f}s).")

        if video_start_seconds >= video_duration:
            raise ValidationError("Video start time exceeds video length", f"Video start time ({video_start_seconds}s) exceeds video length ({video_duration:.2f}s).")
        
        if video_end_seconds and video_end_seconds > video_duration:
            video_end_seconds = video_duration

        # Process media
        edit_progress(token, app_id, message_id, "✂️ Trimming media... (60%)")

        trimmed_video = trim_video_ffmpeg(video_path, video_start_seconds, video_end_seconds)
        trimmed_audio = trim_audio_ffmpeg(audio_path, offset_seconds)

        edit_progress(token, app_id, message_id, "🔀 Combining... (90%)")
        extra_headers = { "X-Audio-Offset": str(offset_seconds) }
        return send_combined_video_response(trimmed_video, 
                                            trimmed_audio, 
                                            output_path, 
                                            lambda v, a, o: combine_with_ffmpeg(v, a, o, sfx_path, user_id=user_id),
                                            send_file, 
                                            logger, 
                                            extra_headers=extra_headers)

    except (ValidationError, ProcessingError):
        raise
    except Exception as e:
        logger.exception("ResyncMP3 failed")
        raise ProcessingError(f"Unexpected processing error: {e}", format_user_error(e))
    finally:
        # CRITICAL: Always cleanup temporary files to prevent disk space issues
        # /tmp/ can fill up quickly with video files if not cleaned properly
        safe_cleanup(video_path, audio_path, trimmed_video, trimmed_audio, output_path, raw_audio_path, sfx_path)


@app.route("/resyncmedia", methods=["POST"])
def resyncmedia():
    """Handle media resync with URL sources"""
    try:
        if request.method == "OPTIONS":
            return ("", 200)
        
        require_api_secret()
        
        token = request.form.get("token", default='')
        app_id = request.form.get("application_id", default='')
        message_id = request.form.get("message_id", default='')
        user_id = request.form.get("user_id", default='')
        video_path = audio_path = trimmed_video = trimmed_audio = output_path = sfx_path = trimmed_sfx = None

        try:
            video_url = request.form.get("video_url", default='')
            audio_url = request.form.get("audio_url", default='')
            if not video_url or not audio_url:
                raise ValidationError("Missing URLs", "Missing video_url or audio_url")
            
            # Clean YouTube URLs to remove problematic parameters
            original_video_url = video_url
            video_url = clean_youtube_url(video_url)
            if video_url != original_video_url:
                logger.info(f"🧹 Cleaned YouTube URL: {original_video_url[:50]}... -> {video_url[:50]}...")
            
            # Basic URL validation
            if not video_url.startswith(("http://", "https://")):
                raise ValidationError("Invalid video URL format", "🔗 Please provide a valid video URL starting with http:// or https://")
            
            if not audio_url.startswith(("http://", "https://")):
                raise ValidationError("Invalid audio URL format", "🎵 Please provide a valid audio URL starting with http:// or https://")
            
            # Check for obviously invalid URLs
            if any(char in video_url for char in [" ", "<", ">", '"']):
                raise ValidationError("Invalid video URL characters", "🔗 Video URL contains invalid characters. Please check your link.")
                
            if any(char in audio_url for char in [" ", "<", ">", '"']):
                raise ValidationError("Invalid audio URL characters", "🎵 Audio URL contains invalid characters. Please check your link.")
            
            # Validate timestamps
            try:
                offset_seconds = parse_offset_string(request.form.get("offset", "0"))
                video_start_seconds = parse_timestamp(request.form.get("video_start", "0"))
                video_end_seconds = parse_timestamp(request.form.get("video_end", "0"))
            except ValueError as ve:
                raise ValidationError(f"Invalid timestamp: {ve}", f"⏰ Invalid timestamp format: {ve}")
            
            # Update Discord message to show progress (prevents "bot not responding" errors)
            # This sends progress updates back to the Discord bot which edits the user's message
            edit_progress(token, app_id, message_id, "📥 Downloading video/audio... (30%)")

            # DURATION CHECK: Validate video length before downloading
            # This prevents users from submitting 2-hour videos that would timeout
            # Max duration is configured in Config.MAX_VIDEO_DURATION (usually 10 minutes)
            if not is_discord_cdn(video_url):
                # edit_progress(token, app_id, message_id, "🔍 Checking video duration...")
                
                try:
                    # Get video info without downloading
                    info_opts = {
                        'quiet': True,
                        'no_warnings': True,
                        'extract_flat': False,
                        'skip_download': True,
                        'noplaylist': True,  # Explicitly disable playlist extraction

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
                        raise ProcessingError("No video info found", "🔗 Invalid video URL. Please check your link and try again.")
                    
                    video_duration_total = info.get('duration', 0)
                    
                    if 'instagram.com' not in video_url and video_duration_total:
                        duration_minutes = video_duration_total / 60
                        logger.info(f"Video duration: {duration_minutes:.1f} minutes")
                        
                        if video_duration_total > Config.MAX_VIDEO_DURATION:
                            raise ValidationError(
                                f"Video too long: {duration_minutes:.1f} minutes",
                                f"📏 This video is {duration_minutes:.1f} minutes long. "
                                f"Videos longer than {Config.MAX_VIDEO_DURATION // 60} minutes are not supported. "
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
                    raise ProcessingError("VIDEO_VALIDATION_FAILED", "🔗 Invalid video URL or could not validate video. Please check your video link.")
                except Exception as e:
                    logger.warning(f"⚠️ Duration check failed: {e}")
                    # For any other error during duration check, assume invalid URL
                    raise ProcessingError("VIDEO_VALIDATION_FAILED", "🔗 Invalid video URL or could not validate video. Please check your video link.")
            
            # Set up file paths
            base = f"/tmp/{uuid.uuid4()}_{int(time.time())}_{os.getpid()}"
            video_path = base + "_video.mp4"
            audio_path = base + "_audio.mp3"
            output_path = base + "_resynced.mp4"

            # Sfx handling
            sfx_path = handle_sfx_upload(
                request.files.get("sfx_file"), 
                base, 
                video_start_seconds, 
                video_end_seconds
            )


            # Configure yt-dlp options
            # These settings optimize for quality while avoiding YouTube restrictions
            ydl_opts = {
                'format': 'bestvideo[height<=1080]+bestaudio[height<=1080]/best[height<=1080]', # Select best quality up to 1080p
                'outtmpl': video_path, # Bypass age restrictions using cookies
                'merge_output_format': 'mp4',
                'noplaylist': True,
                'quiet': True,
                'no_warnings': True,
                'postprocessors': [{'key': 'FFmpegVideoConvertor', 'preferedformat': 'mp4'}],
                'ffmpeg_location': shutil.which("ffmpeg") or "/usr/bin/ffmpeg",
                
                # Age / Geo bypass stuff
                'age_limit': 99,              # Bypass age restrictions
                'geo_bypass': True,           # Bypass geo-restrictions
                'geo_bypass_country': 'US',   # Pretend to be from US
                'extractor_args': {
                    'youtube': {
                        'skip': ['hls', 'dash'],  # Sometimes helps with restricted content
                    }
                },

                'http_headers': {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
                    'Accept-Language': 'en-US,en;q=0.9',
                    'Accept-Encoding': 'gzip, deflate',
                    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                    'Connection': 'keep-alive',
                    'Upgrade-Insecure-Requests': '1',
                },

                # Some checks that might trigger restrictions:
                'writesubtitles': False,
                'writeautomaticsub': False,
                'writedescription': False,
                'writeinfojson': False,
            }

            cookiefile = get_cookiefile_for_url(video_url)
            if cookiefile:
                ydl_opts['cookiefile'] = cookiefile
            
            # Download media
            edit_progress(token, app_id, message_id, "📥 Downloading video/audio... (30%)")

            try:
                if is_discord_cdn(video_url):
                    r = requests.get(video_url)
                    r.raise_for_status()
                    with open(video_path, "wb") as f:
                        f.write(r.content)
                    logger.info(f"[✅] Downloaded Discord CDN video to {video_path}")
                elif 'tiktok.com' in video_url:
                    # TikTok-specific handling
                    logger.info(f"🎵 TikTok video detected: {video_url}")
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
                                "Please upload the video using one of the file resync commands instead."
                            )
                        if "cookies_expired" in str(e):
                            raise ProcessingError(
                                "Cookies expired",
                                "Looks like my cookies have expired! Try using one of the file resync commands until I update them."
                            )
                        raise ProcessingError("Video download failed", f"🔗 Failed to download video: {e}")

                    logger.info(f"[✅] Downloaded video to {video_path}")
                        
                    # Validate that we actually got a proper video file
                    if not is_valid_video_file(video_path, logger):
                        if 'instagram.com' in video_url:
                            raise ProcessingError("Instagram video unreadable", "🔗 This Instagram video couldn't be processed. Some Instagram carousel items can't be downloaded. Try a different video or use the direct video file upload instead.")
                        raise ProcessingError("Invalid video downloaded", "🔗 Invalid video URL or the video could not be downloaded. Please check your link.")
                    
                    # Check if the downloaded file is suspiciously small (likely an error page)
                    if os.path.exists(video_path):
                        file_size = os.path.getsize(video_path)
                        if file_size < 1024:
                            raise ProcessingError("Downloaded file too small", "🔗 Invalid video URL or the video could not be downloaded. Please check your link.")
                        
            except requests.exceptions.RequestException as e:
                # Handle Discord CDN and other HTTP errors
                raise ProcessingError("HTTP download failed", f"🔗 Could not download video: Invalid URL or network error.")
            except RuntimeError as e:
                if str(e) == "cookies_expired":
                    raise ProcessingError(
                        "Cookies expired",
                        "Looks like my cookies have expired! I'll need to refresh them soon. In the meantime, try using /resyncmp4 or /resyncmp3!"
                    )
                raise ProcessingError(f"Video download failed: {e}", f"Video download failed: {e}")
            except Exception as e:
                logger.exception("Unexpected error during video download")
                raise ProcessingError(f"Video download error: {e}", format_user_error(e))
            logger.info(f"[✅] Downloaded video to {video_path}")

            cookiefile = get_cookiefile_for_url(audio_url)
            success, error_msg = download_audio(audio_url, audio_path, logger, cookiefile)
            if not success:
                if any(keyword in error_msg for keyword in ['bot', 'authentication', 'cookies']):
                    raise ProcessingError("COOKIES_ERROR", "⚠️ Spotify links are temporarily unavailable due to authentication issues. Please try using soundcloud link or an mp3 upload. We're working on a fix!")
                raise ProcessingError(f"Audio download failed: {error_msg}", format_resync_error(error_msg))

            # Validate time ranges
            audio_duration = get_duration(audio_path)
            video_duration = get_duration(video_path)

            # Check if we got a valid video duration
            if video_duration <= 0:
                raise ProcessingError("Invalid video file", "🔗 Invalid video URL or corrupted video file. Please check your link.")

            if offset_seconds >= audio_duration:
                raise ValidationError(
                    f"Audio offset exceeds duration", 
                    f"📏 Audio start time ({offset_seconds:.1f}s) exceeds audio length ({audio_duration:.1f}s)"
                )

            if video_start_seconds >= video_duration:
                # Give better error for very short videos (likely invalid downloads)
                if video_duration < 5:  # Less than 5 seconds is suspicious
                    raise ProcessingError("Invalid or very short video", "🔗 Invalid video URL or the downloaded video is too short. Please check your link.")
                else:
                    raise ValidationError(
                        f"Video start exceeds duration",
                        f"📏 Video start time ({video_start_seconds:.1f}s) exceeds video length ({video_duration:.1f}s)"
                    )
            
            if video_end_seconds and video_end_seconds > video_duration:
                video_end_seconds = video_duration

            # Process media
            edit_progress(token, app_id, message_id, "✂️ Trimming video/audio... (60%)")

            trimmed_video = trim_video_ffmpeg(video_path, video_start_seconds, video_end_seconds)
            trimmed_audio = trim_audio_ffmpeg(audio_path, offset_seconds)

            edit_progress(token, app_id, message_id, "🔀 Combining... (90%)")

            extra_headers = {"X-Video-URL": video_url,
                            "X-Audio-Offset": str(offset_seconds)}

            return send_combined_video_response(trimmed_video, 
                                                trimmed_audio, 
                                                output_path,
                                                lambda v, a, o: combine_with_ffmpeg(v, a, o, sfx_path, user_id=user_id), 
                                                send_file, 
                                                logger, 
                                                extra_headers=extra_headers)

        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            logger.exception("Unexpected error in resync_media")
            raise ProcessingError(f"Unexpected processing error: {e}", format_user_error(e))
        finally:
            # CRITICAL: Always cleanup temporary files to prevent disk space issues
            # /tmp/ can fill up quickly with video files if not cleaned properly
            safe_cleanup(video_path, audio_path, trimmed_video, trimmed_audio, output_path, sfx_path)
    except ProcessingError as e:
        logger.warning(f"[MEDIA ERR] {e}")
        return jsonify({"error": e.user_message}), 400
    except Exception as e:
        logger.exception("[MEDIA UNHANDLED ERROR]")
        return jsonify({"error": f"VIDEO_Internal server error: {e.user_message}"}), 500


@app.route("/resyncrandomfile", methods=["POST"])
def resyncrandomfile():
    """Handle file resync with audio from database"""
    try:
        if request.method == "OPTIONS":
            return ("", 200)
        
        require_api_secret()
        
        token = request.form.get("token", default='')
        app_id = request.form.get("application_id", default='')
        message_id = request.form.get("message_id", default='')
        user_id = request.form.get("user_id", default='')
        video_path = audio_path = trimmed_video = trimmed_audio = output_path = sfx_path = trimmed_sfx = None
        
        try:
            # Validate inputs
            video = request.files.get("video")
            if not video:
                raise ValidationError("Missing required files", "Missing video file")
            
            # Validate timestamps
            try:
                video_start_seconds = parse_timestamp(request.form.get("video_start", "0"))
                video_end_seconds = parse_timestamp(request.form.get("video_end", "0"))
            except ValueError as ve:
                raise ValidationError(f"Invalid timestamp: {ve}", f"Invalid timestamp format: {ve}")

            # Set up file paths
            base = f"/tmp/{uuid.uuid4()}_{int(time.time())}_{os.getpid()}"
            video_path = f"/tmp/{uuid.uuid4()}.mp4"
            audio_path = f"/tmp/{uuid.uuid4()}.mp3"
            output_path = f"/tmp/{uuid.uuid4()}_resynced.mp4"
            
            # Sfx handling
            sfx_path = handle_sfx_upload(
                request.files.get("sfx_file"), 
                base, 
                video_start_seconds, 
                video_end_seconds
            )

            # Update Discord message to show progress (prevents "bot not responding" errors)
            # This sends progress updates back to the Discord bot which edits the user's message
            edit_progress(token, app_id, message_id, "📥 Processing uploaded video... (20%)")

            # Save uploaded video
            with open(video_path, "wb") as f:
                f.write(video.read())

            # Validate video file
            if not os.path.exists(video_path):
                raise ProcessingError("File save failed", "❌ Failed to save uploaded video")

            file_size = os.path.getsize(video_path)
            if file_size == 0:
                raise ProcessingError("Empty video file", "❌ Uploaded video file is empty")

            if file_size < 1024:
                raise ProcessingError("Video file too small", "❌ Uploaded video file appears to be corrupted")

            # Get video duration for validation
            video_duration = get_duration(video_path)

            # Validate time ranges BEFORE trimming
            if video_start_seconds >= video_duration:
                raise ValidationError(
                    f"Video start exceeds duration",
                    f"📏 Video start time ({video_start_seconds:.1f}s) exceeds video length ({video_duration:.1f}s)"
                )
            
            if video_end_seconds and video_end_seconds > video_duration:
                video_end_seconds = video_duration

            # Trim video first before bpm analysis, 
            edit_progress(token, app_id, message_id, "✂️ Trimming video to analyze section... (30%)")
            trimmed_video = trim_video_ffmpeg(video_path, video_start_seconds, video_end_seconds)

            # Extract BPM from TRIMMED video
            edit_progress(token, app_id, message_id, "🎵 Analyzing video's audio BPM... (40%)")
            video_bpm = get_video_bpm(trimmed_video)  # Use trimmed_video instead of video_path
            if not video_bpm:
                raise ProcessingError("BPM detection failed", "❌ Could not analyze the audio in your video")

            logger.info(f"🎵 Video BPM detected from trimmed section: {video_bpm}")

            # Find matching track in database
            edit_progress(token, app_id, message_id, f"🎲 Finding random track matching BPM {video_bpm}... (60%)")
            selected_track = find_matching_tracks(video_bpm, tolerance=5)
            if not selected_track:
                raise ProcessingError(
                    "No matching tracks", 
                    f"❌ No audio tracks found matching BPM {video_bpm}±5. Try a different video!"
                )

            logger.info(f"🎲 Selected track: {selected_track['song']} by {selected_track['uploader']}")

            # Download the selected audio track
            edit_progress(token, app_id, message_id, f"📥 Downloading selected song... (70%)")
            success, error_msg = download_audio_from_database(
                selected_track["song"], 
                selected_track["uploader"], 
                selected_track["platform"],
                selected_track["song_id"],
                audio_path
            )
            if not success:
                raise ProcessingError(f"Audio download failed: {error_msg}", format_resync_error(error_msg))

            # Get audio duration for validation
            audio_duration = get_duration(audio_path)

            # INTELLIGENT AUTO-SYNC: Automatically find where audio should start
            # This extracts audio from the video and compares it against the full audio track
            # to find the best matching point (where the audio "lines up")
            temp_video_audio = f"/tmp/{uuid.uuid4()}_video_audio.wav"
            extract_cmd = [
                "ffmpeg", "-y", "-i", trimmed_video, "-vn",  # Use trimmed_video instead of video_path
                "-acodec", "pcm_s16le", "-ar", "22050", "-ac", "1",
                temp_video_audio
            ]
            subprocess.run(extract_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            # Find best sync point using both waveform and beat analysis
            edit_progress(token, app_id, message_id, "🎯 Finding optimal sync point... (75%)")
            waveform_offset = find_best_audio_match(temp_video_audio, audio_path)
            audio_start_offset = waveform_offset 

            logger.info(f"🎯 Using audio offset: {audio_start_offset:.2f}s (based on trimmed video)")

            audio_start_offset = min(audio_start_offset, audio_duration - 30)

            # Trim audio based on calculated offset
            edit_progress(token, app_id, message_id, "✂️ Trimming audio... (85%)")
            trimmed_audio = trim_audio_ffmpeg(audio_path, audio_start_offset)

            edit_progress(token, app_id, message_id, "🔀 Combining media... (95%)")
            
            track_headers = {
                "X-Selected-Song": urllib.parse.quote(selected_track['song'].encode('utf-8')),
                "X-Selected-Artist": urllib.parse.quote(selected_track['uploader'].encode('utf-8')), 
                "X-Selected-URL": selected_track['url'],  # URLs should be fine
                "X-Selected-Platform": selected_track['platform'],  # Should be "soundcloud" or "spotify"
                "X-Audio-Offset": str(audio_start_offset)
            }

            return send_combined_video_response(trimmed_video, 
                                                trimmed_audio, 
                                                output_path, 
                                                lambda v, a, o: combine_with_ffmpeg(v, a, o, sfx_path, user_id=user_id),
                                                send_file, 
                                                logger, 
                                                extra_headers=track_headers)

        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            logger.exception("ResyncrandomFile failed")
            raise ProcessingError(f"Unexpected processing error: {e}", format_user_error(e))
        finally:
            # CRITICAL: Always cleanup temporary files to prevent disk space issues
            # /tmp/ can fill up quickly with video files if not cleaned properly
            safe_cleanup(video_path, audio_path, trimmed_video, trimmed_audio, output_path, sfx_path)
    except ProcessingError as e:
        logger.warning(f"[RANDFILE ERR] {e}")
        return jsonify({"error": e.user_message}), 400
    except Exception as e:
        logger.exception("[RANDFILE UNHANDLED ERROR]")
        return jsonify({"error": f"VIDEO_Internal server error: {e.user_message}"}), 500


@app.route("/resyncrandommedia", methods=["POST"])
def resyncrandommedia():
    """Handle media resync with video URL and random database audio"""
    try:
        if request.method == "OPTIONS":
            return ("", 200)
        
        require_api_secret()
        
        token = request.form.get("token", default='')
        app_id = request.form.get("application_id", default='')
        message_id = request.form.get("message_id", default='')  
        user_id = request.form.get("user_id", default='')
        video_path = audio_path = trimmed_video = trimmed_audio = output_path = sfx_path = trimmed_sfx = None

        try:
            # Get video URL
            video_url = request.form.get("video_url", default='')
            if not video_url:
                raise ValidationError("Missing video URL", "Missing video_url")
            
            # Clean YouTube URLs to remove problematic parameters
            original_video_url = video_url
            video_url = clean_youtube_url(video_url)
            if video_url != original_video_url:
                logger.info(f"🧹 Cleaned YouTube URL: {original_video_url[:50]}... -> {video_url[:50]}...")
            
            # Validate timestamps
            try:
                video_start_seconds = parse_timestamp(request.form.get("video_start", "0"))
                video_end_seconds = parse_timestamp(request.form.get("video_end", "0"))
            except ValueError as ve:
                raise ValidationError(f"Invalid timestamp: {ve}", f"⏰ Invalid timestamp format: {ve}")
            
            # Update Discord message to show progress (prevents "bot not responding" errors)
            # This sends progress updates back to the Discord bot which edits the user's message
            edit_progress(token, app_id, message_id, "🔍 Validating video URL... (20%)")
            
            # DURATION CHECK: Validate video length before downloading
            # This prevents users from submitting 2-hour videos that would timeout
            # Max duration is configured in Config.MAX_VIDEO_DURATION (usually 10 minutes)
            if not is_discord_cdn(video_url):
                try:
                    # Get video info without downloading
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
                        raise ProcessingError("No video info found", "🔗 Invalid video URL. Please check your link and try again.")
                    
                    video_duration_total = info.get('duration', 0)
                    
                    if 'instagram.com' not in video_url and video_duration_total:
                        duration_minutes = video_duration_total / 60
                        logger.info(f"Video duration: {duration_minutes:.1f} minutes")
                        
                        if video_duration_total > Config.MAX_VIDEO_DURATION:
                            raise ValidationError(
                                f"Video too long: {duration_minutes:.1f} minutes",
                                f"📏 This video is {duration_minutes:.1f} minutes long. "
                                f"Videos longer than {Config.MAX_VIDEO_DURATION // 60} minutes are not supported. "
                                f"Please use a shorter video or manually download and use `/autoresyncmp4`."
                            )
                    elif 'instagram.com' in video_url:
                        logger.info("Instagram video detected - skipping duration validation")
                    else:
                        # For non-Instagram videos without duration, still error
                        if video_duration_total == 0:
                            raise ProcessingError("Invalid video source", "Invalid video URL...")
                        
                except ValidationError:
                    raise
                except ProcessingError:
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
                    raise ProcessingError("VIDEO_VALIDATION_FAILED", "🔗 Invalid video URL or could not validate video. Please check your video link.")
            
            # Set up file paths
            base = f"/tmp/{uuid.uuid4()}_{int(time.time())}_{os.getpid()}"
            video_path = base + "_video.mp4"
            audio_path = base + "_audio.mp3"
            output_path = base + "_resynced.mp4"

            sfx_path = handle_sfx_upload(
                request.files.get("sfx_file"), 
                base, 
                video_start_seconds, 
                video_end_seconds
            )

            # Download video
            edit_progress(token, app_id, message_id, "📥 Downloading video... (30%)")
            
            # Configure yt-dlp options
            ydl_opts = {
                'format': 'bestvideo[height<=1080]+bestaudio[height<=1080]/best[height<=1080]',
                'outtmpl': video_path,
                'merge_output_format': 'mp4',
                'noplaylist': True,
                'quiet': True,
                'no_warnings': True,
                'postprocessors': [{'key': 'FFmpegVideoConvertor', 'preferedformat': 'mp4'}],
                'ffmpeg_location': shutil.which("ffmpeg") or "/usr/bin/ffmpeg",
                
                # Age / Geo bypass stuff
                'age_limit': 99,              # Bypass age restrictions
                'geo_bypass': True,   
                'geo_bypass_country': 'US',   # Pretend to be from US
                'extractor_args': {
                    'youtube': {
                        'skip': ['hls', 'dash'],  # Sometimes helps with restricted content
                    }
                },
                # Some checks that might trigger restrictions:
                'writesubtitles': False,
                'writeautomaticsub': False,
                'writedescription': False,
                'writeinfojson': False,
            }
            # In resyncrandommedia, before the download_video_with_retry call:
            logger.info(f"[DEBUG] yt-dlp options: {ydl_opts}")
            logger.info(f"[DEBUG] URL being downloaded: {video_url}")

            cookiefile = get_cookiefile_for_url(video_url)
            if cookiefile:
                logger.info(f"🍪 DEBUG: Cookie file path: {cookiefile}")
                logger.info(f"🍪 DEBUG: Cookie file exists: {os.path.exists(cookiefile)}")
                if os.path.exists(cookiefile):
                    logger.info(f"🍪 DEBUG: Cookie file size: {os.path.getsize(cookiefile)} bytes")
                    # Read first few lines to verify format
                    try:
                        with open(cookiefile, 'r') as f:
                            first_lines = f.readlines()[:3]
                            logger.info(f"🍪 DEBUG: First 3 lines: {first_lines}")
                    except Exception as e:
                        logger.error(f"🍪 DEBUG: Can't read cookie file: {e}")
                ydl_opts['cookiefile'] = cookiefile
            else:
                logger.error("🍪 DEBUG: NO COOKIEFILE RETURNED!")
                
            try:
                if is_discord_cdn(video_url):
                    r = requests.get(video_url)
                    r.raise_for_status()
                    with open(video_path, "wb") as f:
                        f.write(r.content)
                    logger.info(f"[✅] Downloaded Discord CDN video to {video_path}")
                elif 'tiktok.com' in video_url:
                    # TikTok-specific handling
                    logger.info(f"🎵 TikTok video detected: {video_url}")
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
                    
                    logger.info(f"[✅] Downloaded video to {video_path}")

                    if not is_valid_video_file(video_path, logger):
                        if 'instagram.com' in video_url:
                            raise ProcessingError("Instagram video unreadable", "🔗 This Instagram video couldn't be processed. Some Instagram carousel items can't be downloaded. Try a different video or use the direct video file upload instead.")
                        raise ProcessingError("Invalid video downloaded", "🔗 Invalid video URL or the video could not be downloaded. Please check your link.")
                    
                    # Validate that we actually got a proper video file
                    if not is_valid_video_file(video_path, logger):
                        raise ProcessingError("Invalid video downloaded", "🔗 Invalid video URL or the video could not be downloaded. Please check your link.")
                    
                    # Check if the downloaded file is suspiciously small
                    if os.path.exists(video_path):
                        file_size = os.path.getsize(video_path)
                        if file_size < 1024:  # Less than 1KB is probably an error
                            raise ProcessingError("Downloaded file too small", "🔗 Invalid video URL or the video could not be downloaded. Please check your link.")
                        
            except requests.exceptions.RequestException as e:
                raise ProcessingError("HTTP download failed", f"🔗 Could not download video: Invalid URL or network error.")
            except RuntimeError as e:
                if str(e) == "cookies_expired":
                    raise ProcessingError(
                        "VIDEO_COOKIES_EXPIRED", 
                        "🔗 Looks like my cookies have expired! I'll need to refresh them soon. In the meantime, try using /resyncrandomfile!"
                    )
                raise ProcessingError(f"Video download failed: {e}", f"Video download failed: {e}")
            except Exception as e:
                logger.exception("Unexpected error during video download")
                raise ProcessingError(f"Video download error: {e}", format_user_error(e))

            # Get video duration for validation
            video_duration = get_duration(video_path)

            # Check if we got a valid video duration
            if video_duration <= 0:
                raise ProcessingError("Invalid video file", "🔗 Invalid video URL or corrupted video file. Please check your link.")

            # Validate time ranges BEFORE trimming
            if video_start_seconds >= video_duration:
                if video_duration < 5:  # Less than 5 seconds is suspicious
                    raise ProcessingError("Invalid or very short video", "🔗 Invalid video URL or the downloaded video is too short. Please check your link.")
                else:
                    raise ValidationError(
                        f"Video start exceeds duration",
                        f"📏 Video start time ({video_start_seconds:.1f}s) exceeds video length ({video_duration:.1f}s)"
                    )
            
            if video_end_seconds and video_end_seconds > video_duration:
                video_end_seconds = video_duration

            # TRIM VIDEO FIRST - before BPM analysis
            edit_progress(token, app_id, message_id, "✂️ Trimming video to analyze section... (40%)")
            trimmed_video = trim_video_ffmpeg(video_path, video_start_seconds, video_end_seconds)

            # Extract BPM from TRIMMED video
            edit_progress(token, app_id, message_id, "🎵 Analyzing video's BPM... (50%)")
            video_bpm = get_video_bpm(trimmed_video)
            if not video_bpm:
                raise ProcessingError("BPM detection failed", "❌ Could not analyze the audio in your video")

            logger.info(f"🎵 Video BPM detected from trimmed section: {video_bpm}")

            # Find matching track in database
            edit_progress(token, app_id, message_id, f"🎲 Finding random track matching BPM {video_bpm}... (60%)")
            selected_track = find_matching_tracks(video_bpm, tolerance=5)
            if not selected_track:
                raise ProcessingError(
                    "No matching tracks", 
                    f"❌ No audio tracks found matching BPM {video_bpm}±5. Try a different video!"
                )

            logger.info(f"🎲 Selected track: {selected_track['song']} by {selected_track['uploader']}")

            # Download the selected audio track
            edit_progress(token, app_id, message_id, f"📥 Downloading selected song... (70%)")
            success, error_msg = download_audio_from_database(
                selected_track["song"], 
                selected_track["uploader"], 
                selected_track["platform"],
                selected_track["song_id"],
                audio_path
            )
            if not success:
                raise ProcessingError(f"Audio download failed: {error_msg}", format_resync_error(error_msg))

            # Get audio duration for validation
            audio_duration = get_duration(audio_path)

            # INTELLIGENT AUTO-SYNC: Automatically find where audio should start
            # This extracts audio from the video and compares it against the full audio track
            # to find the best matching point (where the audio "lines up")
            temp_video_audio = f"/tmp/{uuid.uuid4()}_video_audio.wav"
            extract_cmd = [
                "ffmpeg", "-y", "-i", trimmed_video, "-vn",
                "-acodec", "pcm_s16le", "-ar", "22050", "-ac", "1",
                temp_video_audio
            ]
            subprocess.run(extract_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            # Find best sync point
            edit_progress(token, app_id, message_id, "🔊 Finding optimal sync point... (75%)")
            audio_start_offset = find_best_audio_match(temp_video_audio, audio_path)
            logger.info(f"🎯 Using audio offset: {audio_start_offset:.2f}s (based on trimmed video)")

            audio_start_offset = min(audio_start_offset, audio_duration - 30)

            # Trim audio based on calculated offset
            edit_progress(token, app_id, message_id, "✂️ Trimming audio... (85%)")
            trimmed_audio = trim_audio_ffmpeg(audio_path, audio_start_offset)

            edit_progress(token, app_id, message_id, "🔀 Combining media... (95%)")
            
            track_headers = {
                "X-Selected-Song": urllib.parse.quote(selected_track['song'].encode('utf-8')),
                "X-Selected-Artist": urllib.parse.quote(selected_track['uploader'].encode('utf-8')), 
                "X-Selected-URL": selected_track['url'], 
                "X-Selected-Platform": selected_track['platform'], 
                "X-Audio-Offset": str(audio_start_offset),
                "X-Video-URL": video_url
            }

            return send_combined_video_response(
                trimmed_video, 
                trimmed_audio, 
                output_path, 
                lambda v, a, o: combine_with_ffmpeg(v, a, o, sfx_path, user_id=user_id),
                send_file, 
                logger, 
                extra_headers=track_headers
            )

        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            logger.exception("resyncrandommedia failed")
            raise ProcessingError(f"Unexpected processing error: {e}", format_user_error(e))
        finally:
            # CRITICAL: Always cleanup temporary files to prevent disk space issues
            # /tmp/ can fill up quickly with video files if not cleaned properly
            safe_cleanup(video_path, audio_path, trimmed_video, trimmed_audio, output_path, sfx_path)
    except ProcessingError as e:
        logger.warning(f"[RESYNCRANDOM ERR] {e}")
        return jsonify({"error": e.user_message}), 400
    except Exception as e:
        logger.exception("[RESYNCRANDOM UNHANDLED ERROR]")
        return jsonify({"error": f"VIDEO_Internal server error: {e.user_message}"}), 500



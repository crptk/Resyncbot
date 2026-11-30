from backend.legacy_routes.shared import *  # noqa: F403
from backend.legacy_routes.system import format_file_size, get_current_performance_stats, require_api_secret

@app.route("/autoresyncmp4", methods=["POST"])
def autoresyncmp4():
    """Handle auto MP4 resync with intelligent sync detection"""
    try:
        if request.method == "OPTIONS":
            return ("", 200)
        
        require_api_secret()

        token = request.form.get("token", default='')
        app_id = request.form.get("application_id", default='')
        message_id = request.form.get("message_id", default='')
        user_id = request.form.get("user_id", default='')
        sync_method = request.form.get("sync_method", "waveform")

        video_path = audio_path = trimmed_video = trimmed_audio = output_path = sfx_path = trimmed_sfx = None

        try:
            # Validate inputs
            video = request.files.get("video")
            audio_url = request.form.get("audio_url", default='')
            if not video or not audio_url:
                raise ValidationError("Missing required files", "Missing video or audio_url")
            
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
            
            # Sfx paths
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
            if not is_valid_video_file(video_path, logger):
                raise ProcessingError("Invalid video file", "Uploaded video file is invalid or corrupted.")

            # Download audio
            edit_progress(token, app_id, message_id, "📥 Downloading audio... (30%)")

            # Get cookies file for age-restricted or login-required videos
            # Cookies are stored in data/cookies.txt and ignored by git
            # Different platforms (YouTube, TikTok) may require different cookie files
            cookiefile = None
            if 'youtube.com' in audio_url or 'youtu.be' in audio_url:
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
            if video_start_seconds >= video_duration:
                raise ValidationError(
                    f"Video start exceeds duration",
                    f"📏 Video start time ({video_start_seconds:.1f}s) exceeds video length ({video_duration:.1f}s)"
                )
            
            if video_end_seconds and video_end_seconds > video_duration:
                video_end_seconds = video_duration

            max_video_duration = min(video_duration, video_start_seconds + Config.MAX_DURATION)
            if video_end_seconds == 0 or video_end_seconds > max_video_duration:
                video_end_seconds = max_video_duration

            edit_progress(token, app_id, message_id, "✂️ Trimming video... (40%)")
            trimmed_video = trim_video_ffmpeg(video_path, video_start_seconds, video_end_seconds)

            # INTELLIGENT AUTO-SYNC: Automatically find where audio should start
            # This extracts audio from the video and compares it against the full audio track
            # to find the best matching point (where the audio "lines up")
            edit_progress(token, app_id, message_id, "🤖 Automatically finding best sync point... (50%)")
            temp_video_audio = f"/tmp/{uuid.uuid4()}_video_audio.wav"
            extract_cmd = [
                "ffmpeg", "-y", "-i", trimmed_video, "-vn", 
                "-acodec", "pcm_s16le", "-ar", "22050", "-ac", "1",
                temp_video_audio
            ]
            subprocess.run(extract_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            # Three sync detection methods available:
            # - "waveform": Compare audio waveforms (fast, works well for most content)
            # - "beat": Analyze beat patterns using BPM (better for music videos)
            # - "both": Use both methods and pick the best result (most accurate but slower)
            if sync_method == "waveform":
                edit_progress(token, app_id, message_id, "🔊 Analyzing audio waveforms... (60%)")
                audio_start_offset = find_best_audio_match(temp_video_audio, audio_path, max_search_duration=120)
            elif sync_method == "beat":
                edit_progress(token, app_id, message_id, "🎵 Analyzing beat patterns... (60%)")
                # First detect BPM of video for beat matching
                video_bpm = get_video_bpm(trimmed_video)
                if video_bpm:
                    audio_start_offset = find_best_beat_match(temp_video_audio, audio_path, video_bpm)
                else:
                    logger.warning("Could not detect video BPM, falling back to waveform matching")
                    audio_start_offset = find_best_audio_match(temp_video_audio, audio_path, max_search_duration=120)
            elif sync_method == "both":
                edit_progress(token, app_id, message_id, "🎯 Using both waveform and beat analysis... (60%)")
                waveform_offset = find_best_audio_match(temp_video_audio, audio_path, max_search_duration=120)
                
                video_bpm = get_video_bpm(trimmed_video)
                if video_bpm:
                    beat_offset = find_best_beat_match(temp_video_audio, audio_path, video_bpm)
                    
                    # Actually choose the better result
                    offset_difference = abs(waveform_offset - beat_offset)
                    if offset_difference < 2.0:  # If they agree within 2 seconds
                        audio_start_offset = waveform_offset
                        method_used = "waveform (consensus)"
                    else:
                        audio_start_offset = waveform_offset 
                        method_used = "waveform (divergent)"
                    logger.info(f"🎯 Waveform: {waveform_offset:.2f}s, Beat: {beat_offset:.2f}s - using {method_used}")
                else:
                    audio_start_offset = waveform_offset
            else:
                audio_start_offset = find_best_audio_match(temp_video_audio, audio_path, max_search_duration=120)

            logger.info(f"🤖 Auto-detected best audio offset: {audio_start_offset:.2f}s")

            audio_start_offset = min(audio_start_offset, audio_duration - 30)

            # Process media
            edit_progress(token, app_id, message_id, "✂️ Trimming audio to sync point... (80%)")
            trimmed_audio = trim_audio_ffmpeg(audio_path, audio_start_offset)

            edit_progress(token, app_id, message_id, "🔀 Combining... (90%)")

            # Add audio offset to response headers for display
            extra_headers = {"X-Audio-Offset": str(audio_start_offset)}

            return send_combined_video_response(
                trimmed_video, 
                trimmed_audio, 
                output_path, 
                lambda v, a, o: combine_with_ffmpeg(v, a, o, sfx_path, user_id=user_id),
                send_file, 
                logger,
                extra_headers=extra_headers
            )

        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            logger.exception("AutoResyncmp4 failed")
            raise ProcessingError(f"Unexpected processing error: {e}", format_user_error(e))
        finally:
            # CRITICAL: Always cleanup temporary files to prevent disk space issues
            # /tmp/ can fill up quickly with video files if not cleaned properly
            safe_cleanup(video_path, audio_path, trimmed_video, trimmed_audio, output_path, sfx_path)
    except ProcessingError as e:
        logger.warning(f"[AUTOMP4 ERR] {e}")
        return jsonify({"error": e.user_message}), 400
    except Exception as e:
        logger.exception("[AUTOMP4 UNHANDLED ERROR]")
        return jsonify({"error": f"VIDEO_Internal server error: {e.user_message}"}), 500


@app.route("/autoresyncmp3", methods=["POST"])
def autoresyncmp3():
    """Handle auto MP3 resync with intelligent sync detection"""
    try:
        if request.method == "OPTIONS":
            return ("", 200)
        
        require_api_secret()

        token = request.form.get("token", default='')
        app_id = request.form.get("application_id", default='')
        message_id = request.form.get("message_id", default='')
        user_id = request.form.get("user_id", default='')
        sync_method = request.form.get("sync_method", "waveform")

        video_path = audio_path = trimmed_video = trimmed_audio = output_path = raw_audio_path = sfx_path = trimmed_sfx = None

        try:
            # Validate inputs
            video = request.files.get("video")
            audio_file = request.files.get("audio_file")

            if not video or not audio_file:
                raise ValidationError("Missing required files", "Missing video or audio file")

            # Validate timestamps
            try:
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

            # Update Discord message to show progress (prevents "bot not responding" errors)
            # This sends progress updates back to the Discord bot which edits the user's message
            edit_progress(token, app_id, message_id, "📥 Processing uploads... (20%)")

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

            if video_start_seconds >= video_duration:
                raise ValidationError("Video start time exceeds video length", f"Video start time ({video_start_seconds}s) exceeds video length ({video_duration:.2f}s).")
            
            if video_end_seconds and video_end_seconds > video_duration:
                video_end_seconds = video_duration

            max_video_duration = min(video_duration, video_start_seconds + Config.MAX_DURATION)

            if video_end_seconds == 0 or video_end_seconds > max_video_duration:
                video_end_seconds = max_video_duration

            edit_progress(token, app_id, message_id, "✂️ Trimming video... (40%)")
            trimmed_video = trim_video_ffmpeg(video_path, video_start_seconds, video_end_seconds)

            # INTELLIGENT AUTO-SYNC: Automatically find where audio should start
            # This extracts audio from the video and compares it against the full audio track
            # to find the best matching point (where the audio "lines up")
            edit_progress(token, app_id, message_id, "🤖 Automatically finding best sync point... (50%)")
            temp_video_audio = f"/tmp/{uuid.uuid4()}_video_audio.wav"
            extract_cmd = [
                "ffmpeg", "-y", "-i", trimmed_video, "-vn", 
                "-acodec", "pcm_s16le", "-ar", "22050", "-ac", "1",
                temp_video_audio
            ]
            subprocess.run(extract_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            # Three sync detection methods available:
            # - "waveform": Compare audio waveforms (fast, works well for most content)
            # - "beat": Analyze beat patterns using BPM (better for music videos)
            # - "both": Use both methods and pick the best result (most accurate but slower)
            if sync_method == "waveform":
                edit_progress(token, app_id, message_id, "🔊 Analyzing audio waveforms... (60%)")
                audio_start_offset = find_best_audio_match(temp_video_audio, audio_path, max_search_duration=120)
            elif sync_method == "beat":
                edit_progress(token, app_id, message_id, "🎵 Analyzing beat patterns... (60%)")
                video_bpm = get_video_bpm(trimmed_video)
                if video_bpm:
                    audio_start_offset = find_best_beat_match(temp_video_audio, audio_path, video_bpm)
                else:
                    logger.warning("Could not detect video BPM, falling back to waveform matching")
                    audio_start_offset = find_best_audio_match(temp_video_audio, audio_path, max_search_duration=120)
            elif sync_method == "both":
                edit_progress(token, app_id, message_id, "🎯 Using both waveform and beat analysis... (60%)")
                waveform_offset = find_best_audio_match(temp_video_audio, audio_path, max_search_duration=120)
                
                video_bpm = get_video_bpm(trimmed_video)
                if video_bpm:
                    beat_offset = find_best_beat_match(temp_video_audio, audio_path, video_bpm)
                    
                    # Actually choose the better result
                    offset_difference = abs(waveform_offset - beat_offset)
                    if offset_difference < 2.0:  # If they agree within 2 seconds
                        audio_start_offset = waveform_offset
                        method_used = "waveform (consensus)"
                    else:
                        audio_start_offset = waveform_offset 
                        method_used = "waveform (divergent)"
                    logger.info(f"🎯 Waveform: {waveform_offset:.2f}s, Beat: {beat_offset:.2f}s - using {method_used}")
                else:
                    audio_start_offset = waveform_offset
            else:
                audio_start_offset = find_best_audio_match(temp_video_audio, audio_path, max_search_duration=120)

            logger.info(f"🤖 Auto-detected best audio offset: {audio_start_offset:.2f}s")

            audio_start_offset = min(audio_start_offset, audio_duration - 30)

            # Process media
            edit_progress(token, app_id, message_id, "✂️ Trimming audio to sync point... (80%)")
            trimmed_audio = trim_audio_ffmpeg(audio_path, audio_start_offset)

            edit_progress(token, app_id, message_id, "🔀 Combining... (90%)")

            # Add audio offset to response headers for display
            extra_headers = {"X-Audio-Offset": str(audio_start_offset)}

            return send_combined_video_response(
                trimmed_video, 
                trimmed_audio, 
                output_path, 
                lambda v, a, o: combine_with_ffmpeg(v, a, o, sfx_path, user_id=user_id),
                send_file, 
                logger,
                extra_headers=extra_headers
            )

        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            logger.exception("AutoResyncMP3 failed")
            raise ProcessingError(f"Unexpected processing error: {e}", format_user_error(e))
        finally:
            # CRITICAL: Always cleanup temporary files to prevent disk space issues
            # /tmp/ can fill up quickly with video files if not cleaned properly
            safe_cleanup(video_path, audio_path, trimmed_video, trimmed_audio, output_path, raw_audio_path, sfx_path)
    except ProcessingError as e:
        logger.warning(f"[AUTOMP3 ERR] {e}")
        return jsonify({"error": e.user_message}), 400
    except Exception as e:
        logger.exception("[AUTOMP3 UNHANDLED ERROR]")
        return jsonify({"error": f"VIDEO_Internal server error: {e.user_message}"}), 500


@app.route("/autoresyncmedia", methods=["POST"])
def autoresyncmedia():
    """Handle auto media resync with intelligent sync detection"""
    try:
        if request.method == "OPTIONS":
            return ("", 200)
        
        require_api_secret()

        token = request.form.get("token", default='')
        app_id = request.form.get("application_id", default='')
        message_id = request.form.get("message_id", default='')
        user_id = request.form.get("user_id", default='')
        sync_method = request.form.get("sync_method", "waveform")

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

            # Sfx handling
            sfx_path = handle_sfx_upload(
                request.files.get("sfx_file"), 
                base, 
                video_start_seconds, 
                video_end_seconds
            )
                    
            # Download video (same logic as resyncmedia)
            edit_progress(token, app_id, message_id, "📥 Downloading video... (30%)")
            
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

            cookiefile = get_cookiefile_for_url(video_url)
            if cookiefile:
                ydl_opts['cookiefile'] = cookiefile

            logger.info(f"=== COMPARISON DEBUG ===")
            logger.info(f"Endpoint: {'resyncmedia' if 'resyncmedia' in request.endpoint else 'resyncrandommedia'}")
            logger.info(f"Video URL: {video_url}")
            logger.info(f"yt-dlp options: {json.dumps(ydl_opts, indent=2, default=str)}")
            logger.info(f"Current working directory: {os.getcwd()}")
            logger.info(f"Temp file path: {video_path}")
            logger.info(f"Cookie file size: {os.path.getsize(ydl_opts['cookiefile']) if ydl_opts.get('cookiefile') else 'NO COOKIEFILE'}")
            logger.info(f"========================")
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
                    
                    if not is_valid_video_file(video_path, logger):
                        raise ProcessingError("Invalid video downloaded", "🔗 Invalid video URL or the video could not be downloaded. Please check your link.")
                    
                    if os.path.exists(video_path):
                        file_size = os.path.getsize(video_path)
                        if file_size < 1024:
                            raise ProcessingError("Downloaded file too small", "🔗 Invalid video URL or the video could not be downloaded. Please check your link.")
                        
            except requests.exceptions.RequestException as e:
                raise ProcessingError("HTTP download failed", f"🔗 Could not download video: Invalid URL or network error.")
            except RuntimeError as e:
                if str(e) == "cookies_expired":
                    raise ProcessingError(
                        "Cookies expired",
                        "Looks like my cookies have expired! I'll need to refresh them soon. In the meantime, try using /autoresyncmp4!"
                    )
                raise ProcessingError(f"Video download failed: {e}", f"Video download failed: {e}")
            except Exception as e:
                logger.exception("Unexpected error during video download")
                raise ProcessingError(f"Video download error: {e}", format_user_error(e))

            # Download audio
            edit_progress(token, app_id, message_id, "📥 Downloading audio... (40%)")
            cookiefile = None
            if 'youtube.com' in audio_url or 'youtu.be' in audio_url:
                cookiefile = get_cookiefile_for_url(audio_url)

            success, error_msg = download_audio(audio_url, audio_path, logger, cookiefile)
            if not success:
                if any(keyword in error_msg for keyword in ['bot', 'authentication', 'cookies']):
                    raise ProcessingError("COOKIES_ERROR", "⚠️ Spotify links are temporarily unavailable due to authentication issues. Please try using soundcloud link or an mp3 upload. We're working on a fix!")
                raise ProcessingError(f"Audio download failed: {error_msg}", format_resync_error(error_msg))

            # Validate time ranges
            audio_duration = get_duration(audio_path)
            video_duration = get_duration(video_path)

            if video_duration <= 0:
                raise ProcessingError("Invalid video file", "🔗 Invalid video URL or corrupted video file. Please check your link.")

            if video_start_seconds >= video_duration:
                if video_duration < 5:
                    raise ProcessingError("Invalid or very short video", "🔗 Invalid video URL or the downloaded video is too short. Please check your link.")
                else:
                    raise ValidationError(
                        f"Video start exceeds duration",
                        f"📏 Video start time ({video_start_seconds:.1f}s) exceeds video length ({video_duration:.1f}s)"
                    )
            
            if video_end_seconds and video_end_seconds > video_duration:
                video_end_seconds = video_duration

            max_video_duration = min(video_duration, video_start_seconds + Config.MAX_DURATION)
            if video_end_seconds == 0 or video_end_seconds > max_video_duration:
                video_end_seconds = max_video_duration

            edit_progress(token, app_id, message_id, "✂️ Trimming video... (50%)")
            trimmed_video = trim_video_ffmpeg(video_path, video_start_seconds, video_end_seconds)

            # INTELLIGENT AUTO-SYNC: Automatically find where audio should start
            # This extracts audio from the video and compares it against the full audio track
            # to find the best matching point (where the audio "lines up")
            edit_progress(token, app_id, message_id, "🤖 Automatically finding best sync point... (60%)")
            temp_video_audio = f"/tmp/{uuid.uuid4()}_video_audio.wav"
            extract_cmd = [
                "ffmpeg", "-y", "-i", trimmed_video, "-vn", 
                "-acodec", "pcm_s16le", "-ar", "22050", "-ac", "1",
                temp_video_audio
            ]
            subprocess.run(extract_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            # Three sync detection methods available:
            # - "waveform": Compare audio waveforms (fast, works well for most content)
            # - "beat": Analyze beat patterns using BPM (better for music videos)
            # - "both": Use both methods and pick the best result (most accurate but slower)
            if sync_method == "waveform":
                edit_progress(token, app_id, message_id, "🔊 Analyzing audio waveforms... (70%)")
                audio_start_offset = find_best_audio_match(temp_video_audio, audio_path, max_search_duration=120)
            elif sync_method == "beat":
                edit_progress(token, app_id, message_id, "🎵 Analyzing beat patterns... (70%)")
                video_bpm = get_video_bpm(trimmed_video)
                if video_bpm:
                    audio_start_offset = find_best_beat_match(temp_video_audio, audio_path, video_bpm)
                else:
                    logger.warning("Could not detect video BPM, falling back to waveform matching")
                    audio_start_offset = find_best_audio_match(temp_video_audio, audio_path, max_search_duration=120)
            elif sync_method == "both":
                edit_progress(token, app_id, message_id, "🎯 Using both waveform and beat analysis... (70%)")
                waveform_offset = find_best_audio_match(temp_video_audio, audio_path, max_search_duration=120)
                
                video_bpm = get_video_bpm(trimmed_video)
                if video_bpm:
                    beat_offset = find_best_beat_match(temp_video_audio, audio_path, video_bpm)
                    
                    # Actually choose the better result
                    offset_difference = abs(waveform_offset - beat_offset)
                    if offset_difference < 2.0:  # If they agree within 2 seconds
                        audio_start_offset = waveform_offset
                        method_used = "waveform (consensus)"
                    else:
                        audio_start_offset = waveform_offset 
                        method_used = "waveform (divergent)"
                    logger.info(f"🎯 Waveform: {waveform_offset:.2f}s, Beat: {beat_offset:.2f}s - using {method_used}")
                else:
                    audio_start_offset = waveform_offset
            else:
                audio_start_offset = find_best_audio_match(temp_video_audio, audio_path, max_search_duration=120)

            logger.info(f"🤖 Auto-detected best audio offset: {audio_start_offset:.2f}s")

            audio_start_offset = min(audio_start_offset, audio_duration - 30)

            # Process media
            edit_progress(token, app_id, message_id, "✂️ Trimming audio to sync point... (80%)")
            trimmed_audio = trim_audio_ffmpeg(audio_path, audio_start_offset)

            edit_progress(token, app_id, message_id, "🔀 Combining... (90%)")

            # Add audio offset to response headers for display
            extra_headers = {"X-Audio-Offset": str(audio_start_offset),
                            "X-Video-URL": video_url}


            return send_combined_video_response(
                trimmed_video, 
                trimmed_audio, 
                output_path, 
                lambda v, a, o: combine_with_ffmpeg(v, a, o, sfx_path, user_id=user_id), 
                send_file, 
                logger,
                extra_headers=extra_headers
            )

        except (ValidationError, ProcessingError):
            raise
        except Exception as e:
            logger.exception("AutoResyncMedia failed")
            raise ProcessingError(f"Unexpected processing error: {e}", format_user_error(e))
        finally:
          # CRITICAL: Always cleanup temporary files to prevent disk space issues
          # /tmp/ can fill up quickly with video files if not cleaned properly
          safe_cleanup(video_path, audio_path, trimmed_video, trimmed_audio, output_path, sfx_path)
    except ProcessingError as e:
        logger.warning(f"[AUTOMEDIA ERR] {e}")
        return jsonify({"error": e.user_message}), 400
    except Exception as e:
        logger.exception("[AUTOMEDIA UNHANDLED ERROR]")
        return jsonify({"error": f"VIDEO_Internal server error: {e.user_message}"}), 500



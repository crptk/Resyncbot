from backend.legacy_routes.shared import *  # noqa: F403
from backend.legacy_routes.system import format_file_size, get_current_performance_stats, require_api_secret

@app.route("/demo/random-resync", methods=["POST"])
def demo_random_resync():
    """Handle demo random resync with hardcoded video"""
    try:
        data = request.get_json()
        session_id = data.get("session_id", None)
        edit_progress_web("Downloading Video.. (25%)", session_id=session_id)
        DEMO_VIDEO_PATH = os.path.join(os.path.dirname(__file__), "demo_assets", "demo_edit_purple.mp4")
        
        if not os.path.exists(DEMO_VIDEO_PATH):
            return jsonify({"error": "Demo video not found"}), 500
        
        base = f"/tmp/demo_{uuid.uuid4()}_{int(time.time())}"
        audio_path = f"{base}_audio.mp3"
        trimmed_video = f"{base}_video_trimmed.mp4"
        trimmed_audio = f"{base}_audio_trimmed.mp3"
        output_path = f"{base}_resynced.mp4"
        
        try:
            shutil.copy2(DEMO_VIDEO_PATH, trimmed_video)
            
            video_bpm = get_video_bpm(trimmed_video)
            if not video_bpm:
                return jsonify({"error": "Could not analyze demo video audio"}), 500
            
            logger.info(f"Demo video BPM: {video_bpm}")
            
            # Find matching track in database
            selected_track = find_matching_tracks(video_bpm, tolerance=5)
            if not selected_track:
                return jsonify({"error": f"No audio tracks found matching BPM {video_bpm}"}), 500
            
            logger.info(f"Selected demo track: {selected_track['song']} by {selected_track['uploader']}")

            edit_progress_web("Fetching a random matching audio... (40%)", session_id=session_id)

            # Download the selected audio track
            success, error_msg = download_audio_from_database(
                selected_track["song"],
                selected_track["uploader"], 
                selected_track["platform"],
                selected_track["song_id"],
                audio_path
            )
            
            if not success:
                return jsonify({"error": f"Audio download failed: {error_msg}"}), 500
            
            # Get audio duration
            audio_duration = get_duration(audio_path)
            
            # Extract audio from demo video for sync analysis
            temp_video_audio = f"{base}_demo_audio.wav"
            extract_cmd = [
                "ffmpeg", "-y", "-i", trimmed_video, "-vn",
                "-acodec", "pcm_s16le", "-ar", "22050", "-ac", "1",
                temp_video_audio
            ]
            subprocess.run(extract_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            
            # Find best sync point
            edit_progress_web("Finding the best resync... (70%)", session_id=session_id)
            audio_start_offset = find_best_audio_match(temp_video_audio, audio_path)
            logger.info(f"Demo auto-detected audio offset: {audio_start_offset:.2f}s")
            
            audio_start_offset = min(audio_start_offset, audio_duration - 30)
            
            # Trim audio based on calculated offset
            trimmed_audio = trim_audio_ffmpeg(audio_path, audio_start_offset)

            edit_progress_web("Processing and sending resync... (80%)", session_id=session_id)
            # Combine video and audio
            combine_with_ffmpeg(trimmed_video, trimmed_audio, output_path, user_id="demo")
            
            # Return the video file
            track_info = {
                "song": selected_track['song'],
                "artist": selected_track['uploader'],
                "url": selected_track['url'],
                "platform": selected_track['platform'],
                "audio_offset": audio_start_offset
            }
            
            return send_file(output_path, mimetype="video/mp4", as_attachment=True), 200, {
                "X-Track-Info": json.dumps(track_info),
                "X-Audio-Offset": str(audio_start_offset)
            }
            
        except Exception as e:
            logger.exception("Demo random resync failed")
            return jsonify({"error": format_user_error(e)}), 500
            
        finally:
            safe_cleanup(audio_path, trimmed_video, trimmed_audio, output_path)
            
    except Exception as e:
        logger.exception("Demo random resync endpoint failed")
        return jsonify({"error": "Internal server error"}), 500


@app.route("/demo/custom-resync", methods=["POST"])
def demo_custom_resync():
    """Handle demo custom resync with hardcoded video and user audio URL"""
    try:
        data = request.get_json()
        session_id = data.get("session_id", None)
        
        edit_progress_web("Downloading Video.. (25%)", session_id=session_id)
        if not data or 'audio_url' not in data:
            return jsonify({"error": "Missing audio_url in request"}), 400

        audio_url = data['audio_url'].strip()
        if not audio_url.startswith(("http://", "https://")):
            return jsonify({"error": "Invalid audio URL format"}), 400
        
        DEMO_VIDEO_PATH = os.path.join(os.path.dirname(__file__), "demo_assets", "demo_edit_green.mp4")
        if not os.path.exists(DEMO_VIDEO_PATH):
            return jsonify({"error": "Demo video not found"}), 500

        # DURATION CHECK: Validate video length before downloading
        # This prevents users from submitting 2-hour videos that would timeout
        # Max duration is configured in Config.MAX_VIDEO_DURATION (usually 10 minutes)
        if not is_discord_cdn(audio_url) and not audio_url.endswith(".mp3"):
            try:
                info_opts = {
                    "quiet": True,
                    "no_warnings": True,
                    "extract_flat": False,
                    "skip_download": True,
                    "noplaylist": True,
                    "age_limit": 99,
                    "geo_bypass": True,
                    "geo_bypass_country": "US",
                }
                # Get cookies file for age-restricted or login-required videos
                # Cookies are stored in data/cookies.txt and ignored by git
                # Different platforms (YouTube, TikTok) may require different cookie files
                cookiefile = get_cookiefile_for_url(audio_url)
                if cookiefile:
                    info_opts["cookiefile"] = cookiefile

                with yt_dlp.YoutubeDL(info_opts) as ydl:
                    info = ydl.extract_info(audio_url, download=False)
                    dur = info.get("duration", 0)
                    if dur > 7 * 60:
                        return jsonify({
                            "error": f"Audio too long: {dur / 60:.1f} minutes. Max allowed is 7 minutes."
                        }), 400
            except Exception as e:
                logger.warning(f"Could not pre-check audio duration via yt_dlp: {e}")

        base = f"/tmp/demo_{uuid.uuid4()}_{int(time.time())}"
        audio_path = f"{base}_audio.mp3"
        trimmed_video = f"{base}_video_trimmed.mp4"
        trimmed_audio = f"{base}_audio_trimmed.mp3"
        output_path = f"{base}_resynced.mp4"

        try:
            shutil.copy2(DEMO_VIDEO_PATH, trimmed_video)

            cookiefile = get_cookiefile_for_url(audio_url) if 'youtube.com' in audio_url or 'youtu.be' in audio_url else None
            success, error_msg = download_audio(audio_url, audio_path, logger, cookiefile)
            if not success:
                return jsonify({"error": f"Audio download failed: {format_resync_error(error_msg)}"}), 500
            
            temp_video_audio = f"{base}_demo_audio.wav"
            extract_cmd = [
                "ffmpeg", "-y", "-i", trimmed_video, "-vn",
                "-acodec", "pcm_s16le", "-ar", "22050", "-ac", "1",
                temp_video_audio
            ]
            subprocess.run(extract_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            # Find best offset
            edit_progress_web("Finding the best sync..(50%)", session_id=session_id)
            audio_start_offset = find_best_audio_match(temp_video_audio, audio_path, max_search_duration=120)
            logger.info(f"Demo custom resync audio offset: {audio_start_offset:.2f}s")

            audio_duration = get_duration(audio_path)
            audio_start_offset = min(audio_start_offset, max(audio_duration - 30, 0))

            trimmed_audio = trim_audio_ffmpeg(audio_path, audio_start_offset)

            edit_progress_web("Processing and sending resync... (80%)", session_id=session_id)
            combine_with_ffmpeg(trimmed_video, trimmed_audio, output_path, user_id="demo")

            edit_progress_web("Resync complete! Downloading... (100%)", session_id=session_id)
            return send_file(output_path, mimetype="video/mp4", as_attachment=True), 200, {
                "X-Audio-URL": audio_url,
                "X-Audio-Offset": str(audio_start_offset)
            }

        except Exception as e:
            logger.exception("Demo custom resync failed")
            return jsonify({"error": format_user_error(e)}), 500

        finally:
            safe_cleanup(audio_path, trimmed_video, trimmed_audio, output_path)

    except Exception as e:
        logger.exception("Demo custom resync endpoint failed")
        return jsonify({"error": "Internal server error"}), 500


@app.route("/demo/video_green", methods=["GET"])
def get_demo_video_green():
    try:
        DEMO_VIDEO_PATH = os.path.join(os.path.dirname(__file__), "demo_assets", "demo_edit_green.mp4")
        
        if not os.path.exists(DEMO_VIDEO_PATH):
            return jsonify({"error": "Demo video not found"}), 404
        
        # Add headers to discourage downloading
        response = send_file(
            DEMO_VIDEO_PATH, 
            mimetype="video/mp4",
            as_attachment=False
        )
        
        # Add cache control and security headers
        response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        
        return response
        
    except Exception as e:
        logger.error(f"Error serving demo video: {e}")
        return jsonify({"error": "Could not load demo video"}), 500


@app.route("/demo/video_purple", methods=["GET"])
def get_demo_video_purple():
    try:
        DEMO_VIDEO_PATH = os.path.join(os.path.dirname(__file__), "demo_assets", "demo_edit_purple.mp4")
        
        if not os.path.exists(DEMO_VIDEO_PATH):
            return jsonify({"error": "Demo video not found"}), 404
        
        # Add headers to discourage downloading
        response = send_file(
            DEMO_VIDEO_PATH, 
            mimetype="video/mp4",
            as_attachment=False
        )
        
        # Add cache control and security headers
        response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        
        return response
        
    except Exception as e:
        logger.error(f"Error serving demo video: {e}")
        return jsonify({"error": "Could not load demo video"}), 500


@app.route("/demo/analyze-bpm", methods=["POST"])
def demo_analyze_bpm():
    """Analyze BPM of user-provided audio URL"""
    audio_path = None
    
    try:
        data = request.get_json()
        
        if not data or 'audio_url' not in data:
            return jsonify({"error": "Missing audio_url in request"}), 400
        
        audio_url = data['audio_url']
        
        # Basic URL validation
        if not audio_url.startswith(("http://", "https://")):
            return jsonify({"error": "Invalid audio URL format"}), 400
        
        # Add duration check before download (same logic as your other endpoints)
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
                }
                
                cookiefile = get_cookiefile_for_url(audio_url)
                if cookiefile:
                    info_opts['cookiefile'] = cookiefile
                
                with yt_dlp.YoutubeDL(info_opts) as ydl:
                    info = ydl.extract_info(audio_url, download=False)
                
                if info:
                    audio_duration_total = info.get('duration', 0)
                    if audio_duration_total:
                        duration_minutes = audio_duration_total / 60
                        MAX_DURATION = 7 * 60
                        if audio_duration_total > MAX_DURATION:
                            return jsonify({
                                "error": f"Audio too long for bpm analysis: {duration_minutes:.1f} minutes. Please use audio shorter than 5 minutes."
                            }), 400
                        
            except Exception as e:
                logger.warning(f"Could not check audio duration: {e}")
        
        # Set up temporary file path
        audio_path = f"/tmp/bpm_analysis_{uuid.uuid4()}.mp3"
        
        # Download audio
        cookiefile = None
        if 'youtube.com' in audio_url or 'youtu.be' in audio_url:
            cookiefile = get_cookiefile_for_url(audio_url)
        
        success, error_msg = download_audio(audio_url, audio_path, logger, cookiefile)
        if not success:
            return jsonify({"error": f"Audio download failed: {format_resync_error(error_msg)}"}), 500
        
        # Additional duration check after download
        audio_duration = get_duration(audio_path)
        if audio_duration > 300:  # 5 minutes
            return jsonify({
                "error": f"Audio too long for bpm analysis: {audio_duration/60:.1f} minutes. Please use audio shorter than 5 minutes."
            }), 400
        
        # Analyze BPM using your existing function
        detected_bpm = get_video_bpm(audio_path)
        
        if not detected_bpm:
            return jsonify({"error": "Could not detect BPM from this audio"}), 500
        
        logger.info(f"Demo BPM analysis: {detected_bpm} BPM for {audio_url}")
        
        # Return the BPM value
        return jsonify({
            "bpm": detected_bpm,
            "audio_url": audio_url
        }), 200
        
    except Exception as e:
        logger.exception("Demo BPM analysis failed")
        return jsonify({"error": format_user_error(e)}), 500
        
    finally:
        safe_cleanup(audio_path)


@app.route("/demo/preview-media", methods=["POST", "OPTIONS"])
def preview_media():
    try:
        if request.method == "OPTIONS":
            return ("", 200)

        data = request.get_json(silent=True) or {}
        url = (data.get("url") or "").strip()

        if not url or not url.startswith(("http://", "https://")):
            return jsonify({"error": "Provide a valid media URL"}), 400

        # Determine media type based on URL
        lower_url = url.lower()
        is_audio = any(x in lower_url for x in ("soundcloud.com", "spotify.com", "audio", ".mp3", ".m4a", ".ogg"))
        media_kind = "audio" if is_audio else "video"

        def add_headers(resp, filename):
            resp.headers['Content-Disposition'] = f'inline; filename="{filename}"'
            resp.headers['Cache-Control'] = 'no-store'
            resp.headers['X-Content-Type-Options'] = 'nosniff'
            resp.headers['Accept-Ranges'] = 'none'
            return resp

        # DURATION CHECK: Validate video length before downloading
        # This prevents users from submitting 2-hour videos that would timeout
        # Max duration is configured in Config.MAX_VIDEO_DURATION (usually 10 minutes)
        if not is_discord_cdn(url):
            try:
                info_opts = {
                    "quiet": True,
                    "no_warnings": True,
                    "extract_flat": False,
                    "skip_download": True,
                    "noplaylist": True,
                    "age_limit": 99,
                    "geo_bypass": True,
                    "geo_bypass_country": "US",
                }
                cookiefile = get_cookiefile_for_url(url)
                if cookiefile:
                    info_opts["cookiefile"] = cookiefile

                with yt_dlp.YoutubeDL(info_opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                    if info:
                        dur = info.get("duration", 0)
                        if media_kind == "audio" and dur > 20 * 60:
                            return jsonify({
                                "error": f"Audio too long: {dur/60:.1f} minutes. Max 20 minutes."
                            }), 400
                        elif media_kind == "video" and dur > 10 * 60:
                            return jsonify({
                                "error": f"Video too long: {dur/60:.1f} minutes. Max 10 minutes."
                            }), 400
            except Exception as e:
                logger.warning(f"Could not fetch duration via yt_dlp: {e}")

        if media_kind == "audio":
            base = f"/tmp/preview_{uuid.uuid4()}"
            audio_path = f"{base}.mp3"
            cookiefile = get_cookiefile_for_url(url)

            ok, err = download_audio_high_quality(url, audio_path, logger, cookiefile=cookiefile)
            final_path = resolve_mp3_path(audio_path) or audio_path

            if not ok or not os.path.exists(final_path):
                return jsonify({"error": f"Audio download failed: {format_resync_error(err or '')}"}), 500

            resp = send_file(final_path, mimetype="audio/mpeg", as_attachment=False, conditional=False)
            return add_headers(resp, "preview.mp3")

        else:  # video
            import mimetypes
            base = f"/tmp/preview_{uuid.uuid4()}"
            outtmpl = base
            ydl_opts = {
                'outtmpl': outtmpl,
                'merge_output_format': 'mp4',
                'quiet': True,
                'no_warnings': True,
            }
            cookiefile = get_cookiefile_for_url(url)
            if cookiefile:
                ydl_opts['cookiefile'] = cookiefile

            try:
                download_video_with_retry(url, ydl_opts, retries=2)
            except Exception as e:
                return jsonify({"error": format_user_error(e)}), 500

            file_path = find_downloaded_file(base)
            if not file_path or not os.path.exists(file_path):
                return jsonify({"error": "Could not locate downloaded preview"}), 500

            if not file_path.endswith(".mp4"):
                remux = f"{base}_remux.mp4"
                try:
                    subprocess.run(
                        ["ffmpeg", "-y", "-i", file_path, "-c", "copy", "-movflags", "+faststart", remux],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        timeout=120
                    )
                    if os.path.exists(remux):
                        file_path = remux
                except Exception:
                    pass

            mime = "video/mp4" if file_path.endswith(".mp4") else (
                mimetypes.guess_type(file_path)[0] or "video/mp4"
            )

            resp = send_file(file_path, mimetype=mime, as_attachment=False, conditional=False)
            return add_headers(resp, os.path.basename(file_path))

    except Exception as e:
        logger.exception("preview-media failed")
        return jsonify({"error": format_user_error(e)}), 500



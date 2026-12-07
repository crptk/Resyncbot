from backend.legacy_routes.shared import *  # noqa: F403

@app.errorhandler(ValidationError)
def handle_validation_error(e):
    """Handle validation errors in API"""
    logger.warning(f"Validation error: {e}")
    return jsonify({"error": e.user_message}), 400


@app.errorhandler(ProcessingError)
def handle_processing_error(e):
    """Handle processing errors in API"""
    logger.error(f"Processing error: {e}")
    return jsonify({"error": e.user_message}), 500


@app.errorhandler(Exception)
def handle_unexpected_error(e):
    """Handle unexpected errors in API"""
    if isinstance(e, (ValidationError, ProcessingError)):
        raise e  # Let the specific handlers deal with it
    logger.exception("Unexpected API error ({type(e).__name__})")
    return jsonify({"error": format_user_error(e)}), 500


def format_file_size(size_bytes):
    """Convert bytes to human readable format"""
    if size_bytes >= 1024 * 1024 * 1024:  # GB
        return f"{size_bytes / (1024 * 1024 * 1024):.1f}GB"
    elif size_bytes >= 1024 * 1024:  # MB
        return f"{size_bytes / (1024 * 1024):.1f}MB"
    elif size_bytes >= 1024:  # KB
        return f"{size_bytes / 1024:.1f}KB"
    else:
        return f"{size_bytes} bytes"


@app.errorhandler(RequestEntityTooLarge)
def handle_large_file(e):
    max_mb = Config.MAX_FILE_SIZE // (1024 * 1024)
    
    try:
        content_length = request.content_length
        if content_length:
            actual_size = format_file_size(content_length)
            return jsonify({
                "error": f"🚫 Video file too large: {actual_size}. Max upload size is {max_mb}MB. Try compressing your video or use a video URL instead."
            }), 413
    except:
        pass
    
    # Fallback if we can't get the actual size
    return jsonify({
        "error": f"🚫 Video file too large. Max upload size is {max_mb}MB. Try compressing your video or use a video URL instead."
    }), 413


def require_api_secret():
    """
    Verify the request has valid API secret in X-Resync-Secret header.
    This prevents unauthorized access to processing endpoints.
    Called at the start of every non-public endpoint.
    """
    secret = request.headers.get("X-Resync-Secret")
    logger.info(f"[DEBUG] Incoming X-Resync-Secret: {secret}")
    logger.info(f"[DEBUG] Expected RESYNC_API_SECRET: {Config.RESYNC_API_SECRET}")
    if not Config.RESYNC_API_SECRET or str(secret).strip() != str(Config.RESYNC_API_SECRET).strip():
        abort(401, description="Unauthorized: Invalid API Secret")


def get_current_performance_stats():
    """Get current performance stats directly using psutil"""
    if not PSUTIL_AVAILABLE:
        return {
            "health": "❌ psutil not installed",
            "metrics": {
                "cpu_percent": 0,
                "memory_percent": 0,
                "disk_usage": 0,
                "active_connections": 0,
                "uptime": int(time.time() - START_TIME)
            }
        }
    
    try:
        # Get current stats
        cpu_percent = psutil.cpu_percent(interval=0.1)  # Quick sample
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage('/')
        
        try:
            connections = len(psutil.net_connections())
        except psutil.AccessDenied:
            connections = 0  # Fallback if permission denied
        
        # Determine health status
        if cpu_percent > 90 or memory.percent > 95 or (disk.used / disk.total) * 100 > 95:
            health = "🔴 Critical"
        elif cpu_percent > 70 or memory.percent > 80 or (disk.used / disk.total) * 100 > 85:
            health = "🟡 Warning"
        else:
            health = "🟢 Healthy"
        
        return {
            "health": health,
            "metrics": {
                "cpu_percent": round(cpu_percent, 1),
                "memory_percent": round(memory.percent, 1),
                "disk_usage": round((disk.used / disk.total) * 100, 1),
                "active_connections": connections,
                "uptime": int(time.time() - START_TIME)
            }
        }
    except Exception as e:
        logger.error(f"Error getting performance stats: {e}")
        return {
            "health": "❌ Error",
            "metrics": {
                "cpu_percent": 0,
                "memory_percent": 0,
                "disk_usage": 0,
                "active_connections": 0,
                "uptime": int(time.time() - START_TIME)
            }
        }


@app.route("/")
def health_check():
    return "Resync API is live!"


@app.route("/stats")
def stats():
    token = request.args.get("token", "")
    if token != Config.ADMIN_TOKEN:
        return jsonify({"error": "Unauthorized"}), 403

    try:
        from bot.bot import bot
        server_count = len(bot.guilds)
    except Exception:
        server_count = "Unknown"

    # Get performance stats
    perf_stats = get_current_performance_stats()

    return jsonify({
        "status": "🟢 running",
        "workers": Config.NUM_WORKERS,
        "queue_size": job_queue.qsize(),
        "uptime_seconds": int(time.time() - START_TIME),
        "server_count": server_count,
        
        # Performance metrics
        "performance": {
            "health": perf_stats["health"],
            "cpu_percent": perf_stats["metrics"]["cpu_percent"],
            "memory_percent": perf_stats["metrics"]["memory_percent"],
            "disk_usage": perf_stats["metrics"]["disk_usage"],
            "active_connections": perf_stats["metrics"]["active_connections"],
            "system_uptime": perf_stats["metrics"]["uptime"]
        }
    })


@app.route("/progress/status", methods=["GET"])
def get_progress_status():
    session_id = request.args.get("session_id")
    if not session_id:
        return jsonify({"error": "Missing session_id"}), 400

    try:
        conn = psycopg2.connect(Config.DATABASE_URL)
        cur = conn.cursor()
        cur.execute("SELECT message FROM progress_updates WHERE session_id = %s", (session_id,))
        row = cur.fetchone()
        cur.close()
        conn.close()

        if row:
            return jsonify({"message": row[0]}), 200
        else:
            return jsonify({"message": "🔄 Starting..."}), 200

    except Exception as e:
        logger.warning(f"[PROGRESS_DB] Failed to fetch progress: {e}")
        return jsonify({"message": "⚠️ Error getting progress"}), 500


@app.route("/progress/<session_id>")
def progress_stream(session_id):
    def event_stream(q: queue.Queue):
        while True:
            message = q.get()
            yield f"data: {message}\n\n"

    q = progress_queues.setdefault(session_id, queue.Queue())
    return Response(stream_with_context(event_stream(q)), mimetype="text/event-stream")


@app.route("/metrics/servers", methods=["GET"])
def metrics_servers():
    try:
        conn = psycopg2.connect(Config.DATABASE_URL)
        cursor = conn.cursor()
        
        # Get server count from tracked_servers table
        cursor.execute("SELECT COUNT(*) FROM tracked_servers")
        total_servers = cursor.fetchone()[0]
        
        # Get total members
        cursor.execute("SELECT SUM(member_count) FROM tracked_servers")
        total_members = cursor.fetchone()[0] or 0
        
        cursor.close()
        conn.close()

        return jsonify({
            "total_servers": total_servers,
            "total_members": total_members
        }), 200

    except Exception as e:
        logger.exception("metrics_servers failed")
        # Return empty instead of crashing
        return jsonify({
            "total_servers": 0,
            "total_members": 0
        }), 200



from collections import deque
from datetime import UTC, datetime, timedelta

# Bounded in-memory buffer to track recent commands
RECENT_COMMANDS: deque[dict] = deque(maxlen=5000)


def log_recent_command(user_id: int, channel_id: int) -> None:
    """Log a new command usage."""
    RECENT_COMMANDS.append(
        {
            "user_id": user_id,
            "channel_id": channel_id,
            "timestamp": datetime.now(UTC),
        }
    )


def get_recent_commands(minutes: int = 5) -> list[dict]:
    """Get all recent command logs within the last `minutes`."""
    cutoff = datetime.now(UTC) - timedelta(minutes=minutes)
    return [entry for entry in RECENT_COMMANDS if entry["timestamp"] >= cutoff]


def prune_old_commands(minutes: int = 10) -> None:
    """Clean out command entries older than `minutes`."""
    cutoff = datetime.now(UTC) - timedelta(minutes=minutes)
    kept = [entry for entry in RECENT_COMMANDS if entry["timestamp"] >= cutoff]
    RECENT_COMMANDS.clear()
    RECENT_COMMANDS.extend(kept)

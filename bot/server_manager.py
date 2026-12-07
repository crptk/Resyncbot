import logging

from discord import Guild

from backend.db import get_connection
from config import Config

logger = logging.getLogger("ResyncBot")


class ServerManager:
    def __init__(self) -> None:
        self._table_ready = False

    def _ensure_table_exists(self) -> None:
        if self._table_ready or not Config.DATABASE_URL:
            return
        try:
            with get_connection() as conn, conn.cursor() as cursor:
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS tracked_servers (
                        id BIGINT PRIMARY KEY,
                        name TEXT NOT NULL,
                        member_count INTEGER NOT NULL,
                        joined_at TIMESTAMPTZ
                    )
                    """
                )
                conn.commit()
            self._table_ready = True
            logger.debug("Ensured tracked_servers table exists")
        except Exception as e:
            logger.error("Error creating tracked_servers table: %s", e)

    def save_guild_objects(self, guilds: list[Guild]) -> None:
        self._ensure_table_exists()
        data = []
        for g in guilds:
            try:
                data.append(
                    (
                        g.id,
                        g.name,
                        g.member_count or 0,
                        g.me.joined_at if g.me and g.me.joined_at else None,
                    )
                )
            except Exception as e:
                logger.warning("Error serializing guild %s: %s", g.id, e)

        if not data:
            return

        try:
            with get_connection() as conn, conn.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO tracked_servers (id, name, member_count, joined_at)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        name = EXCLUDED.name,
                        member_count = EXCLUDED.member_count,
                        joined_at = EXCLUDED.joined_at
                    """,
                    data,
                )
                conn.commit()
            logger.debug("Saved %d guilds to DB", len(data))
        except Exception as e:
            logger.error("Failed to bulk insert guilds: %s", e)

    def add_server(self, guild: Guild) -> None:
        self._ensure_table_exists()
        try:
            with get_connection() as conn, conn.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO tracked_servers (id, name, member_count, joined_at)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        name = EXCLUDED.name,
                        member_count = EXCLUDED.member_count,
                        joined_at = EXCLUDED.joined_at
                    """,
                    (
                        guild.id,
                        guild.name,
                        guild.member_count or 0,
                        guild.me.joined_at if guild.me and guild.me.joined_at else None,
                    ),
                )
                conn.commit()
            logger.debug("Added/updated server %s", guild.id)
        except Exception as e:
            logger.error("Failed to add server %s: %s", guild.id, e)

    def remove_server(self, guild: Guild) -> None:
        self._ensure_table_exists()
        try:
            with get_connection() as conn, conn.cursor() as cursor:
                cursor.execute("DELETE FROM tracked_servers WHERE id = %s", (guild.id,))
                conn.commit()
            logger.debug("Removed server %s from DB", guild.id)
        except Exception as e:
            logger.error("Failed to remove server %s: %s", guild.id, e)

    def get_all_servers(self) -> list[dict]:
        self._ensure_table_exists()
        try:
            with get_connection() as conn, conn.cursor() as cursor:
                cursor.execute("SELECT id, name, member_count, joined_at FROM tracked_servers")
                rows = cursor.fetchall()
                return [
                    {
                        "id": row[0],
                        "name": row[1],
                        "member_count": row[2],
                        "joined_at": row[3].isoformat() if row[3] else None,
                    }
                    for row in rows
                ]
        except Exception as e:
            logger.error("Failed to fetch server list: %s", e)
            return []

    def update_server_list(self) -> None:
        """Re-save all current bot guilds into the DB."""
        try:
            from bot.bot import bot

            guilds = bot.guilds
            self.save_guild_objects(guilds)
            logger.info("Server list refreshed (%d servers).", len(guilds))
        except Exception as e:
            logger.error("Failed to update server list: %s", e)


server_manager = ServerManager()

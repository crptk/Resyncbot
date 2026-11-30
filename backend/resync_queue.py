"""
DUAL QUEUE SYSTEM - Smart Job Distribution for Premium Users

Maintains two separate job queues, each with its own asyncio worker pool:
1. Regular Queue (Free + Premium overflow)
2. Priority Queue (Premium users)
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from backend.premium_utils import premium_manager
from config import Config

logger = logging.getLogger("ResyncBot")


@dataclass
class QueuedJob:
    """A job in the queue."""

    job_func: Callable[[], Awaitable[None]]
    user_id: int
    job_id: str
    is_premium: bool
    queued_at: float = field(default_factory=time.time)


class DualQueueSystem:
    """Dual queue system with regular and priority worker pools."""

    def __init__(self) -> None:
        self.regular_queue: asyncio.Queue[QueuedJob] = asyncio.Queue()
        self.priority_queue: asyncio.Queue[QueuedJob] = asyncio.Queue()
        self.regular_workers: list[asyncio.Task] = []
        self.priority_workers: list[asyncio.Task] = []
        self.active_regular_jobs: dict[int, dict] = {}
        self.active_priority_jobs: dict[int, dict] = {}

    async def put(
        self,
        job_func: Callable[[], Awaitable[None]],
        user_id: int,
        job_id: str | None = None,
    ) -> None:
        """Add a job to the appropriate queue."""
        is_premium = await asyncio.to_thread(premium_manager.is_premium_user, user_id)
        loop = asyncio.get_running_loop()

        queued_job = QueuedJob(
            job_func=job_func,
            user_id=user_id,
            job_id=job_id or f"job_{user_id}_{loop.time()}",
            is_premium=is_premium,
        )

        if is_premium:
            regular_size = self.regular_queue.qsize()
            priority_size = self.priority_queue.qsize()

            if priority_size <= regular_size:
                await self.priority_queue.put(queued_job)
                logger.info(
                    "Premium user %s -> Priority queue (size: %s)",
                    user_id,
                    priority_size + 1,
                )
            else:
                await self.regular_queue.put(queued_job)
                logger.info(
                    "Premium user %s -> Regular queue (shorter, size: %s)",
                    user_id,
                    regular_size + 1,
                )
        else:
            await self.regular_queue.put(queued_job)
            logger.info(
                "Free user %s -> Regular queue (size: %s)",
                user_id,
                self.regular_queue.qsize(),
            )

    async def start_workers(self) -> None:
        """Start both worker pools."""
        logger.info(
            "Starting dual queue system: %s regular, %s priority workers",
            Config.NUM_WORKERS,
            Config.NUM_WORKERS,
        )
        for i in range(Config.NUM_WORKERS):
            self.regular_workers.append(asyncio.create_task(self._regular_worker(i + 1)))
        for i in range(Config.NUM_WORKERS):
            self.priority_workers.append(asyncio.create_task(self._priority_worker(i + 1)))

    async def _run_worker(
        self,
        worker_id: int,
        label: str,
        queue: asyncio.Queue[QueuedJob],
        active_map: dict[int, dict],
    ) -> None:
        logger.info("%s Worker %s started", label, worker_id)
        while True:
            queued_job: QueuedJob | None = None
            try:
                queued_job = await queue.get()
                user_type = "Premium" if queued_job.is_premium else "Free"
                active_map[worker_id] = {
                    "job_id": queued_job.job_id,
                    "user_id": queued_job.user_id,
                    "is_premium": queued_job.is_premium,
                    "started_at": time.time(),
                    "queued_at": queued_job.queued_at,
                }
                logger.info(
                    "%s Worker %s processing %s job for user %s",
                    label,
                    worker_id,
                    user_type,
                    queued_job.user_id,
                )
                await queued_job.job_func()
                logger.info("%s Worker %s finished %s job", label, worker_id, user_type)
            except asyncio.CancelledError:
                logger.info("%s Worker %s cancelled", label, worker_id)
                break
            except Exception as e:
                logger.error("%s Worker %s job failed: %s", label, worker_id, e)
            finally:
                active_map.pop(worker_id, None)
                if queued_job is not None:
                    queue.task_done()

    async def _regular_worker(self, worker_id: int) -> None:
        await self._run_worker(worker_id, "Regular", self.regular_queue, self.active_regular_jobs)

    async def _priority_worker(self, worker_id: int) -> None:
        await self._run_worker(
            worker_id, "Priority", self.priority_queue, self.active_priority_jobs
        )

    def get_queue_stats(self) -> dict:
        """Get detailed queue statistics including active jobs."""
        return {
            "regular_queue_size": self.regular_queue.qsize(),
            "priority_queue_size": self.priority_queue.qsize(),
            "regular_active_jobs": len(self.active_regular_jobs),
            "priority_active_jobs": len(self.active_priority_jobs),
            "total_queued": self.regular_queue.qsize() + self.priority_queue.qsize(),
            "total_active": len(self.active_regular_jobs) + len(self.active_priority_jobs),
            "regular_workers": len(self.regular_workers),
            "priority_workers": len(self.priority_workers),
            "active_regular_jobs": self.active_regular_jobs,
            "active_priority_jobs": self.active_priority_jobs,
        }

    def qsize(self) -> int:
        return self.regular_queue.qsize() + self.priority_queue.qsize()


job_queue = DualQueueSystem()


async def start_worker_pool() -> None:
    await job_queue.start_workers()


def get_queue_size() -> int:
    return job_queue.qsize()


def get_queue_stats() -> dict:
    return job_queue.get_queue_stats()

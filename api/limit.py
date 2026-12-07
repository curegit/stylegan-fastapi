import os
import math
import time
import glob
import asyncio
import sqlite3
import aiosqlite
import filelock
from pathlib import Path
from contextlib import closing
from itertools import chain
from api import config, logger
from api.exceptions.client import BlockTimeoutException, RateLimitException
from api.exceptions.server import OverloadedException
from api.utils import mkdirp, resolve_path


# Delay the execution of a block for at least some seconds
class SpeedLimit:

    def __init__(self, delay: float = config.server.limit.min_delay) -> None:
        self.delay = delay

    async def __aenter__(self) -> None:
        self.entry_time = time.monotonic()

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        exit_time = time.monotonic()
        wait = self.delay - (exit_time - self.entry_time)
        if wait > 0:
            await asyncio.sleep(wait)


# Locking mechanisms to prevent simultaneous requests from the same client
class SignallingBlock:

    dir_path: Path = resolve_path(config.server.tmp_dir).joinpath("block")

    def __init__(self, id: str, timeout: float = config.server.limit.block.timeout) -> None:
        self.id = id
        self.timeout = timeout
        self.lock_path = self.dir_path.joinpath(f"{id}.lock")

    async def __aenter__(self) -> None:
        start = time.monotonic()
        self.lock = filelock.UnixFileLock(self.lock_path)
        while True:
            try:
                self.lock.acquire(blocking=False)
                return
            except filelock.Timeout:
                t = time.monotonic() - start
                if t >= self.timeout:
                    raise BlockTimeoutException()
                await asyncio.sleep(config.server.limit.block.poll)

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        self.lock.release()


# Crude, file-based concurrency control to limit computing power usage.
# Failed lock acquisition (TOCTTOU) still allows the request to proceed; this loose
# guarantee is an intentional trade-off to keep the implementation simple.
class ConcurrencyLimiter:

    lock_dir_path: Path = resolve_path(config.server.tmp_dir).joinpath("lock")

    queue_dir_path: Path = resolve_path(config.server.tmp_dir).joinpath("queue")

    def __init__(self, timeout: float = config.server.limit.concurrency.timeout) -> None:
        self.timeout = timeout

    async def __aenter__(self) -> None:
        start = time.monotonic()
        start_ns = time.monotonic_ns()
        self.lock = filelock.SoftFileLock(self.lock_dir_path.joinpath(f"{start_ns}.lock"))
        self.queue_lock = None

        # When it has spare power, just go
        runnings = glob.glob("*.lock", root_dir=self.lock_dir_path)
        semaphore = config.server.limit.concurrency.max_concurrency - len(runnings)
        if semaphore > 0:
            try:
                self.lock.acquire(blocking=False)
            except filelock.Timeout:
                pass
            return

        # If it is busy unluckily, join the queue and wait
        join_time = start_ns
        self.clean()
        try:
            # Quit when the queue is too long
            waitings = glob.glob("*.lock", root_dir=self.queue_dir_path)
            queue_length = len(waitings)
            if queue_length >= config.server.limit.concurrency.max_queue:
                raise OverloadedException()
            # Join the queue
            while time.monotonic() - start < self.timeout:
                self.queue_lock = filelock.SoftFileLock(self.queue_dir_path.joinpath(f"{join_time}.lock"))
                try:
                    self.queue_lock.acquire(blocking=False)
                    break
                except filelock.Timeout:
                    join_time = time.monotonic_ns()
            else:
                raise OverloadedException()
            # Wait for your turn
            while True:
                await asyncio.sleep(config.server.limit.concurrency.poll)
                runnings = glob.glob("*.lock", root_dir=self.lock_dir_path)
                semaphore = config.server.limit.concurrency.max_concurrency - len(runnings)
                waitings = glob.glob("*.lock", root_dir=self.queue_dir_path)
                rivals = [p for p in (int(Path(w).stem) for w in waitings) if p < join_time]
                if semaphore - len(rivals) > 0:
                    try:
                        self.lock.acquire(blocking=False)
                    except filelock.Timeout:
                        pass
                    return
                t = time.monotonic() - start
                if t >= self.timeout:
                    raise OverloadedException()
        except OverloadedException:
            logger.warning("Returned 503 Service Unavailable")
            raise
        finally:
            if self.queue_lock is not None:
                self.queue_lock.release()

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        self.lock.release()

    # Failsafe to avoid deadlocks due to process crashes
    @classmethod
    def clean(cls) -> None:
        runs = [(cls.lock_dir_path.joinpath(f), int(Path(f).stem)) for f in glob.glob("*.lock", root_dir=cls.lock_dir_path)]
        waits = [(cls.queue_dir_path.joinpath(f), int(Path(f).stem)) for f in glob.glob("*.lock", root_dir=cls.queue_dir_path)]
        now_ns = time.monotonic_ns()
        # This threshold is heuristic.
        dt_threshold = 3 * config.server.limit.concurrency.timeout + 10 * config.server.limit.concurrency.poll
        for filepath, time_ns in chain(runs, waits):
            try:
                dt = (now_ns - time_ns) / 10**9
                # A marker from before a system reboot can appear to be from the future.
                if dt < 0 or dt > dt_threshold:
                    logger.warning("Deadlock detected")
                    os.remove(filepath)
            except Exception:
                pass


# Fixed window-based rate limiter with intentionally approximate accounting.
# Rare overlapping checks may read the same count and overwrite an increment,
# or race to insert the first row and proceed without charging every request.
# This is accepted for compute throttling: strict atomic admission would add
# complexity disproportionate to the risk. This is not a hard quota guarantee.
class RateLimiter:

    dir_path: Path = resolve_path(config.server.tmp_dir)

    db_path: Path = dir_path.joinpath("client.sqlite3")

    def __init__(self, id: str) -> None:
        self.id = id

    async def check(self, timeout=3.0) -> None:
        now = time.time()
        async with aiosqlite.connect(self.db_path, isolation_level="EXCLUSIVE", timeout=timeout) as connection:
            connection.row_factory = aiosqlite.Row
            try:
                hit = False
                async with connection.execute("SELECT * FROM request WHERE id = ?", (self.id,)) as cursor:
                    async for row in cursor:
                        hit = True
                        count = int(row["count"])
                        window_start = float(row["time"])
                if hit:
                    elapsed = now - window_start
                    if elapsed >= config.server.limit.rate.window:
                        await connection.execute("UPDATE request SET time = ?, count = 1 WHERE id = ?", (now, self.id))
                    else:
                        if count >= config.server.limit.rate.max_request:
                            retry_after = max(1, math.ceil(config.server.limit.rate.window - elapsed))
                            raise RateLimitException(retry_after)
                        else:
                            await connection.execute("UPDATE request SET count = ? WHERE id = ?", (count + 1, self.id))
                else:
                    try:
                        await connection.execute("INSERT INTO request(id, time, count) VALUES(?, ?, ?)", (self.id, now, 1))
                    except sqlite3.IntegrityError:
                        # Loser proceeds without incrementing; allows raced first-insert
                        pass
            except RateLimitException:
                await connection.commit()
                raise
            except:
                await connection.rollback()
                raise
            else:
                await connection.commit()


def initialize_limiters() -> None:
    # Each worker may run this independently. Never reset shared state here.
    limits = config.server.limit
    if limits.block.enabled:
        mkdirp(SignallingBlock.dir_path)
    if limits.concurrency.enabled:
        mkdirp(ConcurrencyLimiter.lock_dir_path)
        mkdirp(ConcurrencyLimiter.queue_dir_path)
    if limits.rate.enabled:
        with closing(sqlite3.connect(RateLimiter.db_path, autocommit=True)) as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS request(id TEXT NOT NULL PRIMARY KEY, time REAL NOT NULL, count INTEGER NOT NULL DEFAULT 0, CHECK(time >= 0.0 AND count >= 0))")

from __future__ import annotations

import asyncio
import threading
from abc import ABC, abstractmethod
from collections.abc import Coroutine
from typing import Any


class ProtocolDriver(ABC):
    @abstractmethod
    def open(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def alive(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError


class AsyncLoop:
    _lock = threading.Lock()
    _loop: asyncio.AbstractEventLoop | None = None
    _thread: threading.Thread | None = None

    @classmethod
    def loop(cls) -> asyncio.AbstractEventLoop:
        with cls._lock:
            if cls._loop is not None and not cls._loop.is_closed():
                return cls._loop
            ready = threading.Event()
            box: dict[str, asyncio.AbstractEventLoop] = {}

            def runner() -> None:
                ev = asyncio.new_event_loop()
                asyncio.set_event_loop(ev)
                box["loop"] = ev
                ready.set()
                ev.run_forever()

            thread = threading.Thread(target=runner, name="remctl-async-loop", daemon=True)
            thread.start()
            ready.wait()
            cls._loop = box["loop"]
            cls._thread = thread
            return cls._loop

    @classmethod
    def run(cls, coro: Coroutine[Any, Any, Any], timeout: float | None = None) -> Any:
        future = asyncio.run_coroutine_threadsafe(coro, cls.loop())
        return future.result(timeout=timeout)

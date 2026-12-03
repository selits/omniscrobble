"""Clock and async-delay dependencies shared by an application's services."""

import asyncio
import time
from collections.abc import Awaitable, Callable

Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]


def system_time() -> float:
    return time.time()


def resolve_clock(clock: Clock | None) -> Clock:
    return system_time if clock is None else clock


async def system_sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


def resolve_sleep(sleep: Sleep | None) -> Sleep:
    return system_sleep if sleep is None else sleep


async def wait_for_event(event: asyncio.Event, seconds: float, sleep: Sleep) -> bool:
    """Race a configuration signal against an owned delay and drain both tasks."""

    async def wait_delay() -> None:
        await sleep(seconds)

    signal = asyncio.create_task(event.wait())
    delay = asyncio.create_task(wait_delay())
    try:
        done, _ = await asyncio.wait((signal, delay), return_when=asyncio.FIRST_COMPLETED)
        if signal in done:
            return signal.result()
        await delay
        return False
    finally:
        signal.cancel()
        delay.cancel()
        await asyncio.gather(signal, delay, return_exceptions=True)

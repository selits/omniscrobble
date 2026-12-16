"""In-process bounded Server-Sent Events (SSE) broadcaster with scoped delivery."""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass
from typing import Any, Literal

StreamRole = Literal["public", "member", "admin"]
StreamAudience = Literal["all", "authenticated", "member", "admin"]


class StreamCapacityError(RuntimeError):
    """Raised when the concurrent SSE subscriber limit has been reached."""


@dataclass(frozen=True)
class StreamScope:
    """Authorization scope attached to a connected SSE subscriber."""

    role: StreamRole
    username: str | None = None
    privacy_owner_id: str | None = None


@dataclass(frozen=True)
class StreamEvent:
    """Single immutable event dispatched to SSE subscribers."""

    id: int
    event: str
    data: dict[str, Any]


@dataclass(eq=False)
class StreamSubscriber:
    """Bounded per-subscriber queue bound to the loop that owns the HTTP stream."""

    scope: StreamScope
    queue: asyncio.Queue[StreamEvent | None]
    loop: asyncio.AbstractEventLoop


def format_sse(event: StreamEvent) -> str:
    """Encode a StreamEvent as an RFC 8895 / HTML5 Server-Sent Events frame."""
    return f"id: {event.id}\nevent: {event.event}\ndata: {json.dumps(event.data, separators=(',', ':'))}\n\n"


class EventBus:
    """Thread-safe, bounded in-process pub/sub hub for real-time dashboard streams."""

    def __init__(self, *, max_queue_size: int = 32, max_subscribers: int = 64) -> None:
        self.max_queue_size = max(1, max_queue_size)
        self.max_subscribers = max(1, max_subscribers)
        self._lock = threading.Lock()
        self._subscribers: set[StreamSubscriber] = set()
        self._seq = 0
        self._dropped = 0
        self._closed = False

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    @property
    def dropped_count(self) -> int:
        with self._lock:
            return self._dropped

    @property
    def is_closed(self) -> bool:
        with self._lock:
            return self._closed

    def subscribe(self, scope: StreamScope) -> StreamSubscriber:
        """Register an active subscriber on the current asyncio event loop."""
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._closed:
                raise RuntimeError("Event bus is closed")
            if len(self._subscribers) >= self.max_subscribers:
                raise StreamCapacityError("Too many active event streams")
            subscriber = StreamSubscriber(
                scope=scope,
                queue=asyncio.Queue(maxsize=self.max_queue_size),
                loop=loop,
            )
            self._subscribers.add(subscriber)
            return subscriber

    def unsubscribe(self, subscriber: StreamSubscriber) -> None:
        """Remove a subscriber from the bus."""
        with self._lock:
            self._subscribers.discard(subscriber)

    @staticmethod
    def _matches(
        scope: StreamScope,
        audience: StreamAudience,
        target_username: str | None,
        target_privacy_owner_id: str | None,
    ) -> bool:
        if audience == "admin":
            return scope.role == "admin"
        if audience == "member":
            if scope.role != "member":
                return False
            if target_privacy_owner_id is not None:
                return scope.privacy_owner_id == target_privacy_owner_id
            if target_username is not None:
                return scope.username == target_username
            return False
        if audience == "authenticated":
            if scope.role == "admin":
                return True
            if scope.role == "member":
                return target_username is None or scope.username == target_username
            return False
        # audience == "all"
        if scope.role == "admin":
            return True
        if scope.role == "member":
            return target_username is None or scope.username == target_username
        return True

    def _deliver_nowait(self, subscriber: StreamSubscriber, item: StreamEvent | None) -> None:
        try:
            subscriber.queue.put_nowait(item)
            return
        except asyncio.QueueFull:
            pass
        try:
            subscriber.queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
        else:
            if item is not None:
                with self._lock:
                    self._dropped += 1
        try:
            subscriber.queue.put_nowait(item)
        except asyncio.QueueFull:
            pass

    def _dispatch(self, subscriber: StreamSubscriber, item: StreamEvent | None) -> None:
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        if current_loop is subscriber.loop:
            self._deliver_nowait(subscriber, item)
            return
        try:
            subscriber.loop.call_soon_threadsafe(self._deliver_nowait, subscriber, item)
        except RuntimeError:
            # Subscriber's loop already closed.
            pass

    def publish(
        self,
        event_type: str,
        data: dict[str, Any] | None = None,
        *,
        audience: StreamAudience = "all",
        target_username: str | None = None,
        target_privacy_owner_id: str | None = None,
    ) -> int:
        """Broadcast an event to matching subscribers; returns matched subscriber count."""
        norm_user = target_username.strip().lower() if target_username and target_username.strip() else None
        with self._lock:
            if self._closed:
                return 0
            self._seq += 1
            event = StreamEvent(id=self._seq, event=event_type, data=dict(data or {}))
            targets = [
                sub
                for sub in self._subscribers
                if self._matches(sub.scope, audience, norm_user, target_privacy_owner_id)
            ]
        for sub in targets:
            self._dispatch(sub, event)
        return len(targets)

    def close(self) -> None:
        """Close the bus and unblock any active SSE generators."""
        with self._lock:
            self._closed = True
            subscribers = list(self._subscribers)
            self._subscribers.clear()
        for sub in subscribers:
            self._dispatch(sub, None)

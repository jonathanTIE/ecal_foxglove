"""eCAL topic discovery: list and subscribe to every Protobuf or string topic.

Typical use (eCAL must already be initialized by the caller):
    discovery = start_discover(interval=1.0, sink=my_sink)
    ...
    close_discover(discovery)
"""

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Protocol

import ecal.nanobind_core as ecal_core

log = logging.getLogger("ecal_foxglove.discovery")


def classify(encoding: str, type_name: str) -> str | None:
    """Map eCAL type info to "proto" / "string", or None if unsupported.

    The Python string publisher advertises encoding "utf-8"; the C++ one
    advertises encoding "base" with type "std::string".
    """
    if encoding == "proto":
        return "proto"
    if encoding == "utf-8" or (encoding == "base" and type_name in ("std::string", "string")):
        return "string"
    return None


@dataclass(frozen=True)
class TopicInfo:
    name: str
    type_name: str
    encoding: str  # normalized: "proto" or "string"
    descriptor: bytes


@dataclass(frozen=True)
class PublisherId:
    """The process that sent a message."""

    host_name: str
    process_id: int


class MessageSink(Protocol):
    """Receives discovered topics and their raw messages (e.g. a Foxglove publisher)."""

    def add_topic(self, info: TopicInfo) -> None:
        """Called once per new topic, before its first message."""

    def publish(
        self, info: TopicInfo, payload: bytes, timestamp_us: int, source: PublisherId
    ) -> None:
        """Called from an eCAL thread for every message; must be fast and not raise."""

    def remove_topic(self, info: TopicInfo) -> None:
        """Called once when a topic's publishers are gone, after its last message."""


class TopicSubscriber:
    """Subscribes to one topic and forwards raw payloads to a sink."""

    def __init__(self, info: TopicInfo, sink: MessageSink | None) -> None:
        self.info = info
        self._sink = sink
        # Empty DataTypeInformation = accept any publisher type on this topic.
        self._sub = ecal_core.Subscriber(info.name)
        self._sub.set_receive_callback(self._on_receive)

    def _on_receive(self, publisher_id: Any, _dtype: Any, data: Any) -> None:
        # Runs on an eCAL thread: keep it short and never raise.
        if self._sink is None:
            return
        # A publisher can send without a usable timestamp: fall back to the receive time.
        timestamp_us = data.send_timestamp
        if timestamp_us <= 0:
            timestamp_us = time.time_ns() // 1000
        try:
            entity = publisher_id.topic_id
            source = PublisherId(entity.host_name, entity.process_id)
            self._sink.publish(self.info, data.buffer, timestamp_us, source)
        except Exception as exc:  # noqa: BLE001 - a failing sink must not kill the callback
            log.warning("[%s] sink failed: %s", self.info.name, exc)

    def close(self) -> None:
        self._sub.remove_receive_callback()


def discover_topics() -> dict[str, TopicInfo]:
    """Return the currently registered publisher topics we know how to decode."""
    topics: dict[str, TopicInfo] = {}
    for topic_id in ecal_core.registration.get_publisher_ids() or []:
        dtype = ecal_core.registration.get_publisher_info(topic_id)
        if dtype is None:
            continue
        name = topic_id.topic_name
        kind = classify(dtype.encoding, dtype.name)
        if kind is None:
            log.debug("skip %s: unsupported encoding %r", name, dtype.encoding)
            continue
        topics.setdefault(name, TopicInfo(name, dtype.name, kind, bytes(dtype.descriptor)))
    return topics


@dataclass
class Discovery:
    """Handle returned by start_discover(); pass it to close_discover()."""

    thread: threading.Thread
    stop: threading.Event
    subscribers: dict[str, TopicSubscriber]


def start_discover(interval: float, sink: MessageSink | None = None) -> Discovery:
    """Start polling eCAL for topics and subscribe to each supported one.

    interval: discovery poll period in seconds.
    sink: optional receiver of every new topic and raw message.

    eCAL must already be initialized. Runs in a background thread; call
    close_discover() with the returned handle to stop it.
    """
    stop = threading.Event()
    subscribers: dict[str, TopicSubscriber] = {}

    def loop() -> None:
        while not stop.is_set():
            current = discover_topics()
            for name in [n for n in subscribers if n not in current]:
                log.info("topic gone: %s", name)
                gone = subscribers.pop(name)
                gone.close()  # stop callbacks first so nothing publishes to a removed topic
                if sink is not None:
                    sink.remove_topic(gone.info)
            for name, info in current.items():
                if name in subscribers:
                    continue
                log.info("new topic: %s (%s, %s)", name, info.encoding, info.type_name)
                try:
                    if sink is not None:
                        sink.add_topic(info)
                    subscribers[name] = TopicSubscriber(info, sink)
                except Exception:  # noqa: BLE001 - keep discovering other topics
                    log.exception("cannot subscribe to %s", name)
            stop.wait(interval)

    thread = threading.Thread(target=loop, name="ecal-discover", daemon=True)
    thread.start()
    return Discovery(thread, stop, subscribers)


def close_discover(discovery: Discovery) -> None:
    """Stop the discovery thread and release every subscriber."""
    discovery.stop.set()
    discovery.thread.join()
    for sub in discovery.subscribers.values():
        sub.close()
    discovery.subscribers.clear()

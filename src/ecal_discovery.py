"""eCAL topic discovery: list and subscribe to every Protobuf or string topic.

Typical use (eCAL must already be initialized by the caller):
    discovery = start_discover(max_chars=200, interval=1.0, sink=my_sink)
    ...
    close_discover(discovery)
"""

import logging
import threading
from dataclasses import dataclass
from typing import Any, Protocol

import ecal.nanobind_core as ecal_core
from ecal.msg.proto import helper as pb_helper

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


class MessageSink(Protocol):
    """Receives discovered topics and their raw messages (e.g. a Foxglove publisher)."""

    def add_topic(self, info: TopicInfo) -> None:
        """Called once per new topic, before its first message."""

    def publish(self, info: TopicInfo, payload: bytes, timestamp_us: int) -> None:
        """Called from an eCAL thread for every message; must be fast and not raise."""

    def remove_topic(self, info: TopicInfo) -> None:
        """Called once when a topic's publishers are gone, after its last message."""


class TopicSubscriber:
    """Subscribes to one topic, forwards raw payloads to a sink and optionally prints them."""

    def __init__(self, info: TopicInfo, max_chars: int, sink: MessageSink | None) -> None:
        self.info = info
        self._max_chars = max_chars
        self._sink = sink
        self._proto_cls: Any = None
        if max_chars > 0 and info.encoding == "proto":
            # Build the message class once from the descriptor published by eCAL.
            self._proto_cls = pb_helper.get_type_from_descriptor(info.type_name, info.descriptor)
        # Empty DataTypeInformation = accept any publisher type on this topic.
        self._sub = ecal_core.Subscriber(info.name)
        self._sub.set_receive_callback(self._on_receive)

    def _decode(self, payload: bytes) -> str:
        if self.info.encoding == "string":
            return payload.decode("utf-8", errors="replace")
        msg = self._proto_cls()
        msg.ParseFromString(payload)
        return str(msg).replace("\n", " ")

    def _on_receive(self, _topic_id: Any, _dtype: Any, data: Any) -> None:
        # Runs on an eCAL thread: keep it short and never raise.
        payload = bytes(data.buffer)
        if self._sink is not None:
            try:
                self._sink.publish(self.info, payload, data.send_timestamp)
            except Exception as exc:  # noqa: BLE001 - a failing sink must not kill the callback
                log.warning("[%s] sink failed: %s", self.info.name, exc)
        if self._max_chars <= 0:
            return  # printing disabled: skip the (expensive) decode
        try:
            text = self._decode(payload)
        except Exception as exc:  # noqa: BLE001 - a bad payload must not kill the callback
            log.warning("[%s] decode failed: %s", self.info.name, exc)
            return
        if len(text) > self._max_chars:
            text = text[: self._max_chars] + "..."
        log.info("[%s] t=%d %s", self.info.name, data.send_timestamp, text)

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


def start_discover(
    max_chars: int, interval: float, sink: MessageSink | None = None
) -> Discovery:
    """Start polling eCAL for topics and subscribe to each supported one.

    max_chars: truncate printed payloads to this length; 0 disables printing.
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
                    subscribers[name] = TopicSubscriber(info, max_chars, sink)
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

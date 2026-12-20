"""Publish eCAL topics to Foxglove through the Foxglove SDK WebSocket server.

Each eCAL topic becomes one Foxglove channel with the same name:
  - Protobuf topics: the eCAL payload is forwarded as-is (no decoding). The
    eCAL descriptor is already a serialized FileDescriptorSet, which is the
    schema format Foxglove expects for the "protobuf" encoding.
  - String topics: Foxglove has no raw-string schema, so they are sent as JSON
    ``{"data": "<text>"}`` with a matching JSON schema.

The server also advertises the Foxglove "time" capability and broadcasts the
newest message time (at most ~20 Hz). Foxglove then uses that as its live clock,
so the timeline freezes when no data flows (player paused or closed) instead of
following the computer's clock.

Usage (the object satisfies ecal_discovery.MessageSink):
    publisher = FoxglovePublisher(host="0.0.0.0", port=8765)
    ...
    publisher.close()
"""

import logging
import time

import foxglove

from ecal_discovery import TopicInfo

log = logging.getLogger("ecal_foxglove.publisher")

_TIME_BROADCAST_MIN_PERIOD_S = 0.05

_STRING_SCHEMA = {
    "type": "object",
    "properties": {"data": {"type": "string"}},
    "required": ["data"],
}


class FoxglovePublisher:
    """Foxglove WebSocket server plus one channel per eCAL topic."""

    def __init__(self, host: str, port: int, name: str = "ecal_foxglove") -> None:
        self._server = foxglove.start_server(
            name=name, host=host, port=port, capabilities=[foxglove.Capability.Time]
        )
        self._channels: dict[str, foxglove.Channel] = {}
        self._last_time_ns = 0
        self._last_time_sent_at = 0.0
        log.info("Foxglove server listening on ws://%s:%d", host, self._server.port)

    def add_topic(self, info: TopicInfo) -> None:
        """Advertise a channel for this topic. Safe to call twice for the same topic."""
        if info.name in self._channels:
            return
        if info.encoding == "proto":
            channel = foxglove.Channel(
                info.name,
                message_encoding="protobuf",
                schema=foxglove.Schema(
                    name=info.type_name, encoding="protobuf", data=info.descriptor
                ),
            )
        else:
            channel = foxglove.Channel(info.name, schema=_STRING_SCHEMA)
        self._channels[info.name] = channel
        log.info("advertised channel %s (%s)", info.name, info.type_name)

    def publish(self, info: TopicInfo, payload: bytes, timestamp_us: int) -> None:
        """Forward one eCAL message. Called from eCAL threads, so it must stay cheap.

        timestamp_us is the eCAL send time in microseconds; Foxglove wants nanoseconds.
        """
        channel = self._channels.get(info.name)
        if channel is None:
            return
        log_time = timestamp_us * 1000
        self._broadcast_time(log_time)
        if info.encoding == "proto":
            channel.log(payload, log_time=log_time)
        else:
            text = payload.decode("utf-8", errors="replace")
            channel.log({"data": text}, log_time=log_time)

    def _broadcast_time(self, time_ns: int) -> None:
        """Tell Foxglove the current data time; never goes backwards, rate-limited."""
        now = time.monotonic()
        too_soon = now - self._last_time_sent_at < _TIME_BROADCAST_MIN_PERIOD_S
        if time_ns <= self._last_time_ns or too_soon:
            return
        self._last_time_ns = time_ns
        self._last_time_sent_at = now
        self._server.broadcast_time(time_ns)

    def remove_topic(self, info: TopicInfo) -> None:
        """Stop advertising the channel of a topic whose publishers are gone."""
        channel = self._channels.pop(info.name, None)
        if channel is not None:
            channel.close()
            log.info("removed channel %s", info.name)

    def close(self) -> None:
        """Stop the server and release all channels."""
        self._server.stop()
        for channel in self._channels.values():
            channel.close()
        self._channels.clear()

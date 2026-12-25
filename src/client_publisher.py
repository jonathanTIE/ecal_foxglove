"""Publish to eCAL what Foxglove clients publish (e.g. with the Publish panel).

A client advertises a topic with an encoding ("json" or "protobuf") and a schema
name. The matching Protobuf type gives an eCAL publisher, and each client message
is sent on it as Protobuf.
"""

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import ecal.nanobind_core as ecal_core
from foxglove.websocket import Client, ClientChannel, ServerListener
from google.protobuf import json_format
from google.protobuf.message import Message

from proto_types import ProtoTypes

log = logging.getLogger("ecal_foxglove.client_publisher")

ENCODINGS = ["json", "protobuf"]


def _ecal_publisher(topic: str, type_name: str, descriptor: bytes) -> Any:
    data_type = ecal_core.DataTypeInformation(
        name=type_name, encoding="proto", descriptor=descriptor
    )
    return ecal_core.Publisher(topic, data_type)


@dataclass(frozen=True)
class _Route:
    topic: str
    encoding: str
    message_class: type[Message]
    publisher: Any


class ClientPublisher(ServerListener):
    """Foxglove server listener that forwards client messages to eCAL.

    topic_types maps a topic to a type name, used when the client gives no schema
    name we know.
    """

    def __init__(
        self,
        types: ProtoTypes,
        topic_types: Mapping[str, str],
        publisher_factory: Callable[[str, str, bytes], Any] = _ecal_publisher,
    ) -> None:
        self._types = types
        self._topic_types = dict(topic_types)
        self._publisher_factory = publisher_factory
        # Keyed by (client id, client channel id). The SDK calls us from its own threads.
        self._routes: dict[tuple[int, int], _Route] = {}
        self._lock = threading.Lock()

    def on_client_advertise(self, client: Client, channel: ClientChannel) -> None:
        if channel.encoding not in ENCODINGS:
            log.warning("[%s] cannot publish encoding %r", channel.topic, channel.encoding)
            return
        for type_name in (channel.schema_name, self._topic_types.get(channel.topic)):
            found = self._types.get(type_name) if type_name else None
            if found is not None:
                break
        else:
            log.warning("[%s] unknown type %r: not publishing", channel.topic, channel.schema_name)
            return
        message_class, descriptor = found
        try:
            publisher = self._publisher_factory(channel.topic, type_name, descriptor)
        except Exception:  # noqa: BLE001 - one bad topic must not break the server
            log.exception("[%s] cannot create the eCAL publisher", channel.topic)
            return
        with self._lock:
            self._routes[(client.id, channel.id)] = _Route(
                channel.topic, channel.encoding, message_class, publisher
            )
        log.info("client publishes %s (%s, %s)", channel.topic, type_name, channel.encoding)

    def on_message_data(self, client: Client, client_channel_id: int, data: bytes) -> None:
        with self._lock:
            route = self._routes.get((client.id, client_channel_id))
        if route is None:
            return  # refused at advertise time, already logged
        try:
            message = route.message_class()
            if route.encoding == "json":
                json_format.Parse(data.decode("utf-8"), message)  # rejects unknown fields
                payload = message.SerializeToString()
            else:
                message.ParseFromString(data)  # only to validate
                payload = data
            route.publisher.send(payload)
        except Exception as exc:  # noqa: BLE001 - a bad message must not break the server
            log.warning("[%s] message not published: %s", route.topic, exc)

    def on_client_unadvertise(self, client: Client, client_channel_id: int) -> None:
        with self._lock:
            route = self._routes.pop((client.id, client_channel_id), None)
        if route is not None:
            log.info("client stopped publishing %s", route.topic)

    def close(self) -> None:
        """Release every eCAL publisher."""
        with self._lock:
            self._routes.clear()

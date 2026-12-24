"""Unit tests for FoxglovePublisher. Run: .venv/bin/python -m unittest discover -s tests"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import foxglove_publisher  # noqa: E402
from ecal_discovery import TopicInfo  # noqa: E402
from foxglove_publisher import FoxglovePublisher  # noqa: E402

LIDAR = TopicInfo("lidar", "x.Y", "proto", b"descriptor")
NOTES = TopicInfo("notes", "std::string", "string", b"")


class PublisherTestCase(unittest.TestCase):
    """Replaces the Foxglove server and channels with mocks: no socket is opened."""

    def setUp(self) -> None:
        self.now = 100.0
        self.start_server = self._patch(foxglove_publisher.foxglove, "start_server")
        self.start_server.return_value.port = 8765
        self.channel_cls = self._patch(foxglove_publisher.foxglove, "Channel")
        self.channel_cls.side_effect = lambda *_, **__: mock.MagicMock()
        self._patch(foxglove_publisher.time, "monotonic").side_effect = lambda: self.now
        self.server = self.start_server.return_value
        self.publisher = FoxglovePublisher("127.0.0.1", 8765, message_backlog_size=7)

    def _patch(self, target: object, name: str) -> mock.MagicMock:
        patcher = mock.patch.object(target, name)
        patched = patcher.start()
        self.addCleanup(patcher.stop)
        return patched


class PublisherTest(PublisherTestCase):
    def test_backlog_size_reaches_the_server(self) -> None:
        self.assertEqual(self.start_server.call_args.kwargs["message_backlog_size"], 7)

    def test_proto_channel_uses_the_ecal_descriptor(self) -> None:
        self.publisher.add_topic(LIDAR)
        args = self.channel_cls.call_args
        schema = args.kwargs["schema"]
        self.assertEqual(args.args, ("lidar",))
        self.assertEqual(args.kwargs["message_encoding"], "protobuf")
        self.assertEqual(
            (schema.name, schema.encoding, schema.data), ("x.Y", "protobuf", b"descriptor")
        )

    def test_string_channel_uses_a_json_schema(self) -> None:
        self.publisher.add_topic(NOTES)
        schema = self.channel_cls.call_args.kwargs["schema"]
        self.assertEqual(schema["properties"], {"data": {"type": "string"}})

    def test_adding_a_topic_twice_creates_one_channel(self) -> None:
        self.publisher.add_topic(LIDAR)
        self.publisher.add_topic(LIDAR)
        self.assertEqual(self.channel_cls.call_count, 1)

    def test_proto_payload_is_forwarded_with_nanosecond_time(self) -> None:
        self.publisher.add_topic(LIDAR)
        self.publisher.publish(LIDAR, b"raw", 42)
        channel = self.publisher._channels["lidar"]
        channel.log.assert_called_once_with(b"raw", log_time=42_000)

    def test_string_payload_is_wrapped_as_json(self) -> None:
        self.publisher.add_topic(NOTES)
        self.publisher.publish(NOTES, "héllo".encode(), 42)
        channel = self.publisher._channels["notes"]
        channel.log.assert_called_once_with({"data": "héllo"}, log_time=42_000)

    def test_unknown_topic_is_ignored(self) -> None:
        self.publisher.publish(LIDAR, b"raw", 42)
        self.server.broadcast_time.assert_not_called()

    def test_removed_topic_closes_its_channel(self) -> None:
        self.publisher.add_topic(LIDAR)
        channel = self.publisher._channels["lidar"]
        self.publisher.remove_topic(LIDAR)
        channel.close.assert_called_once_with()
        self.assertEqual(self.publisher._channels, {})


class TimeBroadcastTest(PublisherTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.publisher.add_topic(LIDAR)

    def send(self, data_time_s: float, after_s: float = 0.1) -> None:
        self.now += after_s
        self.publisher.publish(LIDAR, b"x", int(data_time_s * 1e6))

    def broadcast_times_s(self) -> list[float]:
        return [c.args[0] / 1e9 for c in self.server.broadcast_time.call_args_list]

    def test_broadcasts_are_rate_limited(self) -> None:
        self.send(10.0)
        self.send(10.01, after_s=0.01)
        self.send(10.1)
        self.assertEqual(self.broadcast_times_s(), [10.0, 10.1])

    def test_small_step_back_is_ignored(self) -> None:
        self.send(10.0)
        self.send(9.5)
        self.assertEqual(self.broadcast_times_s(), [10.0])

    def test_seek_back_is_followed(self) -> None:
        self.send(10.0)
        self.send(2.0)
        self.assertEqual(self.broadcast_times_s(), [10.0, 2.0])


if __name__ == "__main__":
    unittest.main()

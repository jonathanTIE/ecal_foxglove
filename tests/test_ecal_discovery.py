"""Unit tests for topic discovery. Run: .venv/bin/python -m unittest discover -s tests"""

import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import ecal_discovery  # noqa: E402
from ecal_discovery import PublisherId, TopicInfo, TopicSubscriber, classify  # noqa: E402

LIDAR = TopicInfo("lidar", "x.Y", "proto", b"")
NOTES = TopicInfo("notes", "std::string", "string", b"")
SENDER = SimpleNamespace(topic_id=SimpleNamespace(host_name="host", process_id=7))


class FakeSink:
    def __init__(self, failing: str = "") -> None:
        self.failing = failing
        self.added: list[str] = []
        self.removed: list[str] = []
        self.published: list[tuple[str, bytes, int]] = []
        self.sources: list[PublisherId] = []

    def add_topic(self, info: TopicInfo) -> None:
        if info.name == self.failing:
            raise RuntimeError("boom")
        self.added.append(info.name)

    def publish(
        self, info: TopicInfo, payload: bytes, timestamp_us: int, source: PublisherId
    ) -> None:
        if info.name == self.failing:
            raise RuntimeError("boom")
        self.published.append((info.name, payload, timestamp_us))
        self.sources.append(source)

    def remove_topic(self, info: TopicInfo) -> None:
        self.removed.append(info.name)


def message(payload: bytes, timestamp_us: int) -> SimpleNamespace:
    return SimpleNamespace(buffer=payload, send_timestamp=timestamp_us)


class ClassifyTest(unittest.TestCase):
    def test_supported_encodings(self) -> None:
        self.assertEqual(classify("proto", "x.Y"), "proto")
        self.assertEqual(classify("utf-8", "str"), "string")
        self.assertEqual(classify("base", "std::string"), "string")
        self.assertEqual(classify("base", "string"), "string")

    def test_unsupported_encodings(self) -> None:
        for encoding, type_name in [("base", "int"), ("flatb", "x.Y"), ("capnp", "x.Y"), ("", "")]:
            self.assertIsNone(classify(encoding, type_name), encoding)


class ReceiveCallbackTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(ecal_discovery.ecal_core, "Subscriber")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_forwards_payload_and_send_timestamp(self) -> None:
        sink = FakeSink()
        TopicSubscriber(LIDAR, sink)._on_receive(SENDER, None, message(b"abc", 42))
        self.assertEqual(sink.published, [("lidar", b"abc", 42)])
        self.assertEqual(sink.sources, [PublisherId("host", 7)])

    def test_missing_timestamp_falls_back_to_receive_time(self) -> None:
        sink = FakeSink()
        subscriber = TopicSubscriber(LIDAR, sink)
        with mock.patch.object(ecal_discovery.time, "time_ns", return_value=5_000_000):
            for sent in (0, -1):
                subscriber._on_receive(SENDER, None, message(b"abc", sent))
        self.assertEqual([t for _, _, t in sink.published], [5_000, 5_000])

    def test_failing_sink_is_logged_not_raised(self) -> None:
        subscriber = TopicSubscriber(LIDAR, FakeSink(failing="lidar"))
        with self.assertLogs("ecal_foxglove.discovery", "WARNING"):
            subscriber._on_receive(SENDER, None, message(b"abc", 42))


class DiscoveryLoopTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(ecal_discovery.ecal_core, "Subscriber")
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_polls(self, polls: list[dict[str, TopicInfo]], sink: FakeSink) -> list[str]:
        """Run the loop over the given registration snapshots; return what stays subscribed."""
        done = threading.Event()
        remaining = list(polls)

        def fake_discover() -> dict[str, TopicInfo]:
            if len(remaining) > 1:
                return remaining.pop(0)
            done.set()
            return remaining[0]

        with mock.patch.object(ecal_discovery, "discover_topics", fake_discover):
            discovery = ecal_discovery.start_discover(interval=0.001, sink=sink)
            self.assertTrue(done.wait(2.0))
            # Stop the thread before reading, so the last poll is fully processed.
            discovery.stop.set()
            discovery.thread.join()
            names = sorted(discovery.subscribers)
            ecal_discovery.close_discover(discovery)
        return names

    def test_topics_are_added_once_and_removed_when_gone(self) -> None:
        sink = FakeSink()
        both = {"lidar": LIDAR, "notes": NOTES}
        names = self.run_polls([both, both, {"notes": NOTES}], sink)
        self.assertEqual(sink.added, ["lidar", "notes"])
        self.assertEqual(sink.removed, ["lidar"])
        self.assertEqual(names, ["notes"])

    def test_one_failing_topic_does_not_stop_the_others(self) -> None:
        sink = FakeSink(failing="lidar")
        with self.assertLogs("ecal_foxglove.discovery", "ERROR"):
            names = self.run_polls([{"lidar": LIDAR, "notes": NOTES}], sink)
        self.assertEqual(names, ["notes"])


if __name__ == "__main__":
    unittest.main()

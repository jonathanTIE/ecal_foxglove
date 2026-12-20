"""Unit tests for PlayerGatedSink. Run: .venv/bin/python -m unittest discover -s tests"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from google.protobuf import descriptor_pb2  # noqa: E402

from ecal_discovery import TopicInfo  # noqa: E402
from ecal_player_gate import PLAYER_STATE_TOPIC, PlayerGatedSink  # noqa: E402
from ecal.msg.proto import helper as pb_helper  # noqa: E402


def _state_descriptor() -> bytes:
    """FileDescriptorSet for a minimal eCAL.pb.play.State with a bool `playing` field."""
    fds = descriptor_pb2.FileDescriptorSet()
    f = fds.file.add()
    f.name = "play_test.proto"
    f.package = "eCAL.pb.play"
    f.syntax = "proto3"
    m = f.message_type.add()
    m.name = "State"
    fld = m.field.add()
    fld.name, fld.number = "playing", 4
    fld.type = descriptor_pb2.FieldDescriptorProto.TYPE_BOOL
    fld.label = descriptor_pb2.FieldDescriptorProto.LABEL_OPTIONAL
    return fds.SerializeToString()


DESCRIPTOR = _state_descriptor()
STATE_INFO = TopicInfo(PLAYER_STATE_TOPIC, "eCAL.pb.play.State", "proto", DESCRIPTOR)
DATA_INFO = TopicInfo("lidar", "x.Y", "proto", b"")
STATE_CLS = pb_helper.get_type_from_descriptor("eCAL.pb.play.State", DESCRIPTOR)


def state_bytes(playing: bool) -> bytes:
    msg = STATE_CLS()
    msg.playing = playing
    return msg.SerializeToString()


class FakeSink:
    def __init__(self) -> None:
        self.topics: list[str] = []
        self.published: list[str] = []

    def add_topic(self, info: TopicInfo) -> None:
        self.topics.append(info.name)

    def publish(self, info: TopicInfo, payload: bytes, timestamp_us: int) -> None:
        self.published.append(info.name)

    def remove_topic(self, info: TopicInfo) -> None:
        self.topics.remove(info.name)


class PlayerGateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 100.0
        self.inner = FakeSink()
        self.gate = PlayerGatedSink(self.inner, stale_after_s=3.0, clock=lambda: self.now)
        self.gate.add_topic(STATE_INFO)
        self.gate.add_topic(DATA_INFO)

    def test_forwards_before_any_state(self) -> None:
        self.gate.publish(DATA_INFO, b"x", 1)
        self.assertEqual(self.inner.published, ["lidar"])

    def test_drops_data_but_keeps_state_when_not_playing(self) -> None:
        self.gate.publish(STATE_INFO, state_bytes(False), 1)
        self.gate.publish(DATA_INFO, b"x", 2)
        self.assertEqual(self.inner.published, [PLAYER_STATE_TOPIC])

    def test_repeated_paused_state_is_dropped_but_first_is_forwarded(self) -> None:
        for t in range(3):
            self.gate.publish(STATE_INFO, state_bytes(False), t)
        self.assertEqual(self.inner.published, [PLAYER_STATE_TOPIC])

    def test_repeated_paused_state_forwarded_when_enabled(self) -> None:
        gate = PlayerGatedSink(
            self.inner, stale_after_s=3.0, forward_state_while_paused=True, clock=lambda: self.now
        )
        gate.add_topic(STATE_INFO)
        for t in range(3):
            gate.publish(STATE_INFO, state_bytes(False), t)
        self.assertEqual(self.inner.published, [PLAYER_STATE_TOPIC] * 3)

    def test_state_change_to_playing_is_forwarded_after_pause(self) -> None:
        for t in range(3):
            self.gate.publish(STATE_INFO, state_bytes(False), t)
        self.gate.publish(STATE_INFO, state_bytes(True), 4)
        self.assertEqual(self.inner.published, [PLAYER_STATE_TOPIC] * 2)

    def test_forwards_when_playing(self) -> None:
        self.gate.publish(STATE_INFO, state_bytes(True), 1)
        self.gate.publish(DATA_INFO, b"x", 2)
        self.assertEqual(self.inner.published, [PLAYER_STATE_TOPIC, "lidar"])

    def test_resumes_after_pause(self) -> None:
        self.gate.publish(STATE_INFO, state_bytes(False), 1)
        self.gate.publish(DATA_INFO, b"x", 2)
        self.gate.publish(STATE_INFO, state_bytes(True), 3)
        self.gate.publish(DATA_INFO, b"x", 4)
        self.assertEqual(self.inner.published.count("lidar"), 1)

    def test_stale_state_means_player_gone(self) -> None:
        self.gate.publish(STATE_INFO, state_bytes(False), 1)
        self.now += 3.5
        self.gate.publish(DATA_INFO, b"x", 2)
        self.assertEqual(self.inner.published, [PLAYER_STATE_TOPIC, "lidar"])

    def test_bad_state_payload_keeps_previous_state(self) -> None:
        self.gate.publish(STATE_INFO, state_bytes(False), 1)
        self.gate.publish(STATE_INFO, b"\xff\xff\xff", 2)
        self.assertTrue(self.gate.is_paused())

    def test_remove_topic_is_delegated(self) -> None:
        self.gate.remove_topic(DATA_INFO)
        self.assertEqual(self.inner.topics, [PLAYER_STATE_TOPIC])

    def test_topics_are_always_advertised(self) -> None:
        self.assertEqual(self.inner.topics, [PLAYER_STATE_TOPIC, "lidar"])


if __name__ == "__main__":
    unittest.main()

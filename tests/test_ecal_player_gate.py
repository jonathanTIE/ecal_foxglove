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
    """FileDescriptorSet for a minimal eCAL.pb.play.State (field names as in eCAL)."""
    t = descriptor_pb2.FieldDescriptorProto
    fds = descriptor_pb2.FileDescriptorSet()
    f = fds.file.add()
    f.name = "play_test.proto"
    f.package = "eCAL.pb.play"
    f.syntax = "proto3"
    state = f.message_type.add()
    state.name = "State"
    info = state.nested_type.add()
    info.name = "MeasurementInfo"

    def add(msg: "descriptor_pb2.DescriptorProto", name: str, number: int, ftype: int,
            type_name: str = "") -> None:
        fld = msg.field.add()
        fld.name, fld.number, fld.type, fld.label = name, number, ftype, t.LABEL_OPTIONAL
        if type_name:
            fld.type_name = type_name

    add(info, "first_timestamp_nsecs", 3, t.TYPE_INT64)
    add(info, "last_timestamp_nsecs", 4, t.TYPE_INT64)
    add(state, "playing", 13, t.TYPE_BOOL)
    add(state, "measurement_loaded", 14, t.TYPE_BOOL)
    add(state, "measurement_info", 15, t.TYPE_MESSAGE, ".eCAL.pb.play.State.MeasurementInfo")
    add(state, "actual_speed", 17, t.TYPE_DOUBLE)
    add(state, "current_measurement_timestamp_nsecs", 19, t.TYPE_INT64)
    return fds.SerializeToString()


DESCRIPTOR = _state_descriptor()
STATE_INFO = TopicInfo(PLAYER_STATE_TOPIC, "eCAL.pb.play.State", "proto", DESCRIPTOR)
DATA_INFO = TopicInfo("lidar", "x.Y", "proto", b"")
STATE_CLS = pb_helper.get_type_from_descriptor("eCAL.pb.play.State", DESCRIPTOR)


FIRST_NS = 1_732_632_528_019_609_000
LAST_NS = FIRST_NS + 29_133_677_000  # ~29 s measurement


def state_bytes(
    playing: bool, loaded: bool = False, position_s: float = 0.0, speed: float = 1.0
) -> bytes:
    msg = STATE_CLS()
    msg.playing = playing
    msg.measurement_loaded = loaded
    if loaded:
        msg.measurement_info.first_timestamp_nsecs = FIRST_NS
        msg.measurement_info.last_timestamp_nsecs = LAST_NS
        msg.current_measurement_timestamp_nsecs = FIRST_NS + int(position_s * 1e9)
        msg.actual_speed = speed
    return msg.SerializeToString()


class FakeSink:
    def __init__(self) -> None:
        self.topics: list[str] = []
        self.published: list[str] = []
        self.timestamps: list[int] = []

    def add_topic(self, info: TopicInfo) -> None:
        self.topics.append(info.name)

    def publish(self, info: TopicInfo, payload: bytes, timestamp_us: int) -> None:
        self.published.append(info.name)
        self.timestamps.append(timestamp_us)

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

    def test_measurement_stamped_message_is_rebased(self) -> None:
        self.gate.publish(STATE_INFO, state_bytes(True, loaded=True, position_s=1.0), 5)
        ts_us = (FIRST_NS + 2_000_000_000) // 1000
        self.gate.publish(DATA_INFO, b"x", ts_us)
        self.assertEqual(self.inner.timestamps[-1], 2_000_000)

    def test_wall_clock_message_uses_player_position(self) -> None:
        self.gate.publish(STATE_INFO, state_bytes(True, loaded=True, position_s=3.0), 5)
        self.now += 0.5  # half a second after the state arrived
        self.gate.publish(DATA_INFO, b"x", 1_797_000_000_000_000)  # wall clock, 2026
        self.assertEqual(self.inner.timestamps[-1], 3_500_000)

    def test_speed_scales_the_interpolation(self) -> None:
        self.gate.publish(STATE_INFO, state_bytes(True, loaded=True, position_s=1.0, speed=2.0), 5)
        self.now += 0.5
        self.gate.publish(DATA_INFO, b"x", 1_797_000_000_000_000)
        self.assertEqual(self.inner.timestamps[-1], 2_000_000)

    def test_state_message_itself_is_rebased_to_position(self) -> None:
        self.gate.publish(STATE_INFO, state_bytes(False, loaded=True, position_s=4.0), 1_797_000_000_000_000)
        self.assertEqual(self.inner.timestamps[-1], 4_000_000)

    def test_position_is_clamped_to_measurement_span(self) -> None:
        gate = PlayerGatedSink(self.inner, stale_after_s=60.0, clock=lambda: self.now)
        gate.add_topic(STATE_INFO)
        gate.publish(STATE_INFO, state_bytes(True, loaded=True, position_s=29.0), 5)
        self.now += 10.0  # interpolation would run past the end of the measurement
        gate.publish(DATA_INFO, b"x", 1_797_000_000_000_000)
        self.assertEqual(self.inner.timestamps[-1], (LAST_NS - FIRST_NS) // 1000)

    def test_no_rebase_without_measurement(self) -> None:
        self.gate.publish(STATE_INFO, state_bytes(True, loaded=False), 5)
        self.gate.publish(DATA_INFO, b"x", 1234)
        self.assertEqual(self.inner.timestamps[-1], 1234)

    def test_no_rebase_when_disabled(self) -> None:
        gate = PlayerGatedSink(self.inner, stale_after_s=3.0, zero_based_time=False,
                               clock=lambda: self.now)
        gate.add_topic(STATE_INFO)
        gate.publish(STATE_INFO, state_bytes(True, loaded=True, position_s=1.0), 5)
        gate.publish(DATA_INFO, b"x", 1234)
        self.assertEqual(self.inner.timestamps[-1], 1234)

    def test_pause_can_be_disabled_independently(self) -> None:
        gate = PlayerGatedSink(self.inner, stale_after_s=3.0, pause_when_not_playing=False,
                               zero_based_time=False, clock=lambda: self.now)
        gate.add_topic(STATE_INFO)
        gate.publish(STATE_INFO, state_bytes(False), 1)
        gate.publish(DATA_INFO, b"x", 2)
        self.assertEqual(self.inner.published, [PLAYER_STATE_TOPIC, "lidar"])

    def test_stale_state_stops_rebasing(self) -> None:
        self.gate.publish(STATE_INFO, state_bytes(True, loaded=True, position_s=1.0), 5)
        self.now += 3.5
        self.gate.publish(DATA_INFO, b"x", 1234)
        self.assertEqual(self.inner.timestamps[-1], 1234)

    def test_topics_are_always_advertised(self) -> None:
        self.assertEqual(self.inner.topics, [PLAYER_STATE_TOPIC, "lidar"])


if __name__ == "__main__":
    unittest.main()

"""Unit tests for publishing from Foxglove to eCAL. Needs protoc.

Run: .venv/bin/python -m unittest discover -s tests
"""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from google.protobuf import descriptor_pb2  # noqa: E402

from client_publisher import ClientPublisher  # noqa: E402
from proto_types import load_proto_types  # noqa: E402

COMMON = """
syntax = "proto3";
package t;
message Position { float x = 1; float y = 2; float theta = 3; }
"""
PATH = """
syntax = "proto3";
package t;
import "common.proto";
message Path { repeated Position pos = 1; }
"""
CLIENT = SimpleNamespace(id=1)


def setUpModule() -> None:
    global TYPES
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "common.proto").write_text(COMMON)
        (Path(tmp) / "path.proto").write_text(PATH)
        TYPES = load_proto_types(Path(tmp))


def channel(schema_name: str = "t.Position", encoding: str = "json", topic: str = "odom_pos"):
    return SimpleNamespace(id=5, topic=topic, encoding=encoding, schema_name=schema_name)


class ProtoTypesTest(unittest.TestCase):
    def test_descriptor_holds_the_type_and_its_imports(self) -> None:
        _, descriptor = TYPES.get("t.Path")
        files = descriptor_pb2.FileDescriptorSet.FromString(descriptor)
        self.assertEqual([f.name for f in files.file], ["common.proto", "path.proto"])

    def test_unknown_type(self) -> None:
        self.assertIsNone(TYPES.get("t.Nothing"))

    def test_empty_folder_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(FileNotFoundError):
            load_proto_types(Path(tmp))


class ClientPublisherTest(unittest.TestCase):
    def setUp(self) -> None:
        self.created: list[tuple[str, str]] = []
        self.sent: list[bytes] = []

        def factory(topic: str, type_name: str, _descriptor: bytes) -> SimpleNamespace:
            self.created.append((topic, type_name))
            return SimpleNamespace(send=self.sent.append)

        self.publisher = ClientPublisher(TYPES, {"odom_pos": "t.Position"}, factory)
        self.position_cls, _ = TYPES.get("t.Position")

    def test_json_message_is_sent_as_protobuf(self) -> None:
        self.publisher.on_client_advertise(CLIENT, channel())
        self.publisher.on_message_data(CLIENT, 5, b'{"x": 1.5, "y": -2, "theta": 0.5}')
        self.assertEqual(self.created, [("odom_pos", "t.Position")])
        self.assertEqual(
            self.position_cls.FromString(self.sent[0]), self.position_cls(x=1.5, y=-2, theta=0.5)
        )

    def test_protobuf_message_is_passed_through(self) -> None:
        payload = self.position_cls(x=1).SerializeToString()
        self.publisher.on_client_advertise(CLIENT, channel(encoding="protobuf"))
        self.publisher.on_message_data(CLIENT, 5, payload)
        self.assertEqual(self.sent, [payload])

    def test_configured_type_is_used_without_a_known_schema_name(self) -> None:
        for schema_name in ("", "geometry_msgs/Pose"):
            self.publisher.on_client_advertise(CLIENT, channel(schema_name))
        self.assertEqual(self.created, [("odom_pos", "t.Position")] * 2)

    def test_unknown_type_is_refused(self) -> None:
        with self.assertLogs("ecal_foxglove.client_publisher", "WARNING"):
            self.publisher.on_client_advertise(CLIENT, channel("t.Nothing", topic="other"))
        self.publisher.on_message_data(CLIENT, 5, b"{}")
        self.assertEqual((self.created, self.sent), ([], []))

    def test_unsupported_encoding_is_refused(self) -> None:
        with self.assertLogs("ecal_foxglove.client_publisher", "WARNING"):
            self.publisher.on_client_advertise(CLIENT, channel(encoding="cdr"))
        self.assertEqual(self.created, [])

    def test_bad_message_is_logged_not_sent(self) -> None:
        self.publisher.on_client_advertise(CLIENT, channel())
        for data in (b"not json", b'{"z": 1}', b'{"x": "left"}', b"\xff"):
            with self.assertLogs("ecal_foxglove.client_publisher", "WARNING"):
                self.publisher.on_message_data(CLIENT, 5, data)
        self.assertEqual(self.sent, [])

    def test_nothing_is_sent_after_unadvertise(self) -> None:
        self.publisher.on_client_advertise(CLIENT, channel())
        self.publisher.on_client_unadvertise(CLIENT, 5)
        self.publisher.on_message_data(CLIENT, 5, b"{}")
        self.assertEqual(self.sent, [])

    def test_clients_with_the_same_channel_id_are_separate(self) -> None:
        self.publisher.on_client_advertise(CLIENT, channel())
        self.publisher.on_message_data(SimpleNamespace(id=2), 5, b"{}")
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()

import math
import sys
import unittest
from pathlib import Path
from unittest import mock

from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from foxglove.messages import CompressedImage, ImageAnnotations  # noqa: E402

import convert  # noqa: E402


def decode(message_cls: type, payload: bytes):
    """Decode a payload using only the schema we advertise to Foxglove."""
    schema = message_cls.get_schema()
    pool = descriptor_pool.DescriptorPool()
    for file in descriptor_pb2.FileDescriptorSet.FromString(schema.data).file:
        pool.Add(file)
    cls = message_factory.GetMessageClass(pool.FindMessageTypeByName(schema.name))
    return cls.FromString(payload)


class EncodeImageTest(unittest.TestCase):
    def test_decodes_with_the_advertised_schema(self) -> None:
        msg = decode(CompressedImage, convert.encode_image(b"png-bytes", 3_000_000_005))

        self.assertEqual((msg.timestamp.seconds, msg.timestamp.nanos), (3, 5))
        self.assertEqual(msg.frame_id, convert.FRAME_ID)
        self.assertEqual(msg.format, "png")
        self.assertEqual(msg.data, b"png-bytes")


class RobotDrawingTest(unittest.TestCase):
    """Uses the default settings: meters, radians, origin bottom-left."""

    def assert_point(self, actual, expected) -> None:
        self.assertAlmostEqual(actual[0], expected[0], places=6)
        self.assertAlmostEqual(actual[1], expected[1], places=6)

    def test_position_is_scaled_and_y_points_up(self) -> None:
        self.assert_point(convert.robot_to_pixel(0, 0, 0, 0, 0), (0, 1000))
        self.assert_point(convert.robot_to_pixel(1.5, 0.5, 0, 0, 0), (750, 750))

    def test_heading_turns_counterclockwise(self) -> None:
        self.assert_point(convert.robot_to_pixel(1.5, 1, 0, 100, 0), (800, 500))
        self.assert_point(convert.robot_to_pixel(1.5, 1, math.pi / 2, 100, 0), (750, 450))

    def test_flipped_axis_mirrors_the_heading(self) -> None:
        with mock.patch.multiple(convert, X_AXIS_SIGN=-1.0, ORIGIN_X_MM=3000.0):
            self.assert_point(convert.robot_to_pixel(0.5, 1, 0, 100, 0), (1200, 500))

    def test_annotations_have_rectangle_and_dot(self) -> None:
        msg = decode(ImageAnnotations, convert.encode_annotations(1.5, 1.0, 0.0, 2_000_000_001))

        (body,), (dot,) = msg.points, msg.circles
        self.assertEqual(
            [(p.x, p.y) for p in body.points],
            [(825, 425), (675, 425), (675, 575), (825, 575)],
        )
        self.assertEqual((dot.position.x, dot.position.y), (800, 500))
        self.assertEqual((body.timestamp.seconds, body.timestamp.nanos), (2, 1))


if __name__ == "__main__":
    unittest.main()

import math
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from foxglove.messages import CompressedImage, ImageAnnotations  # noqa: E402

import convert  # noqa: E402

# The drawing tests pin every setting they depend on, so editing convert.py for
# another robot, table or unit does not break them.
SETTINGS = {
    "POSITION_UNIT": "m",
    "ANGLE_UNIT_TO_RAD": 1.0,  # radians
    "MAP_WIDTH_MM": 3000.0,
    "MAP_HEIGHT_MM": 2000.0,
    "MAP_WIDTH_PX": 1500,
    "MAP_HEIGHT_PX": 1000,
    "ORIGIN_X_MM": 0.0,  # bottom-left corner
    "ORIGIN_Y_MM": 0.0,
    "X_AXIS_SIGN": 1.0,
    "Y_AXIS_SIGN": 1.0,
    "THETA_OFFSET_RAD": 0.0,
    "ROBOT_LENGTH_MM": 200.0,  # differs from the width to catch a swap
    "ROBOT_WIDTH_MM": 100.0,
    "DOT_DISTANCE_MM": 60.0,
}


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
    """Checks the drawing math with the settings above."""

    def setUp(self) -> None:
        patcher = mock.patch.multiple(convert, **SETTINGS)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_point(self, actual, expected) -> None:
        self.assertAlmostEqual(actual[0], expected[0], places=6)
        self.assertAlmostEqual(actual[1], expected[1], places=6)

    def test_position_is_scaled_and_y_points_up(self) -> None:
        self.assert_point(convert.robot_to_pixel(0, 0, 0), (0, 1000))
        self.assert_point(convert.robot_to_pixel(1500, 500, 0), (750, 750))

    def test_position_is_converted_to_mm_on_reception(self) -> None:
        data_type = SimpleNamespace(name="Position")
        data = SimpleNamespace(buffer=b"", send_timestamp=7)
        for to_mm, received in ((1000.0, (1.5, 0.5)), (1.0, (1500.0, 500.0))):
            with self.subTest(to_mm=to_mm):
                publisher = mock.Mock()
                drawer = convert.PositionDrawer(publisher, to_mm)
                decoder = mock.Mock()
                decoder.FromString.return_value = SimpleNamespace(
                    x=received[0], y=received[1], theta=0.0
                )
                drawer._classes[data_type.name] = decoder

                drawer.on_position(None, data_type, data)

                publisher.send.assert_called_once_with(
                    convert.encode_annotations(1500, 500, 0.0, 7000), 7
                )

    def test_heading_turns_counterclockwise(self) -> None:
        self.assert_point(convert.robot_to_pixel(1500, 1000, 0, 100), (800, 500))
        self.assert_point(convert.robot_to_pixel(1500, 1000, math.pi / 2, 100), (750, 450))

    def test_flipped_axis_mirrors_the_heading(self) -> None:
        with mock.patch.multiple(convert, X_AXIS_SIGN=-1.0, ORIGIN_X_MM=3000.0):
            self.assert_point(convert.robot_to_pixel(500, 1000, 0, 100), (1200, 500))

    def test_annotations_have_rectangle_and_dot(self) -> None:
        msg = decode(ImageAnnotations, convert.encode_annotations(1500, 1000, 0.0, 2_000_000_001))

        (body,), (dot,) = msg.points, msg.circles
        self.assertEqual(
            [(p.x, p.y) for p in body.points],
            [(800, 475), (700, 475), (700, 525), (800, 525)],
        )
        self.assertEqual((dot.position.x, dot.position.y), (780, 500))
        self.assertEqual((body.timestamp.seconds, body.timestamp.nanos), (2, 1))


if __name__ == "__main__":
    unittest.main()

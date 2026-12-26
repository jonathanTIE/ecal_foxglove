"""eCAL publisher node: the table picture, the robot and the lidar amalgames, for Foxglove.

Publishes, as Protobuf Foxglove messages that the bridge forwards unchanged:
  - "table_image" (foxglove.CompressedImage): data/table_2027.png, repeated.
  - "robot_pos_annotation" (foxglove.ImageAnnotations): a rectangle for the robot
    and a dot for its heading, one message per position received.
  - "amalgames_annotation" (foxglove.ImageAnnotations): one circle per amalgame,
    one message per amalgames message received.
Annotations carry the timestamp of the message they were drawn from.

In Foxglove, open an Image panel on "table_image" and enable both annotation topics.

Run from the project root (next to src/main.py):
    .venv/bin/python src/convert.py                     # position unit: POSITION_UNIT
"""

import logging
import math
import signal
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import ecal.nanobind_core as ecal_core
from ecal.msg.proto import helper as pb_helper
from foxglove.messages import (
    CircleAnnotation,
    Color,
    CompressedImage,
    ImageAnnotations,
    Point2,
    PointsAnnotation,
    PointsAnnotationType,
    Timestamp,
)

# --- Topics -----------------------------------------------------------------
POSITION_TOPIC = "ekf_pos"  # input: Protobuf message with float x, y, theta
AMALGAMES_TOPIC = "amalgames"  # input: repeated float x, y, size (diameter)
IMAGE_TOPIC = "table_image"
ROBOT_ANNOTATION_TOPIC = "robot_pos_annotation"
AMALGAMES_ANNOTATION_TOPIC = "amalgames_annotation"

# --- Image ------------------------------------------------------------------
IMAGE_PATH = Path(__file__).resolve().parent.parent / "data" / "table_2027.png"
FRAME_ID = "table"
# The picture never changes; repeating it lets late subscribers receive it.
PUBLISH_PERIOD_S = 1.0

# --- Units and map ----------------------------------------------------------
POSITION_UNIT = "mm"  # unit of x, y: "m" or "mm".
UNIT_TO_MM = {"m": 1000.0, "mm": 1.0}
ANGLE_UNIT_TO_RAD = 1.0  # theta is in: radians = 1, degrees = math.pi / 180
MAP_WIDTH_MM = 3000.0  # real table size covered by the whole picture
MAP_HEIGHT_MM = 2000.0
MAP_WIDTH_PX = 1500  # picture size
MAP_HEIGHT_PX = 1000

# --- Position frame ---------------------------------------------------------
# Where the position (0, 0) is on the table, measured from the picture's
# bottom-left corner: x to the right, y up.
ORIGIN_X_MM = 0.0
ORIGIN_Y_MM = 0.0
X_AXIS_SIGN = 1.0  # 1 = +x points right, -1 = left
Y_AXIS_SIGN = 1.0  # 1 = +y points up, -1 = down
# theta = 0 points along +x and turns toward +y. This is added to theta (radians).
THETA_OFFSET_RAD = 0.0

# --- Amalgames --------------------------------------------------------------
AMALGAMES_UNIT = "mm"  # unit of x, y and size: "m" or "mm".
# "lidar": x, y are relative to the robot (lidar at its center, x forward, y left)
#          and are placed using the latest position from POSITION_TOPIC.
# "table": x, y are in the same frame as POSITION_TOPIC.
AMALGAMES_FRAME = "lidar"

# --- Drawing: robot ---------------------------------------------------------
ROBOT_LENGTH_MM = 200.0  # size along the heading
ROBOT_WIDTH_MM = 300.0  # size across the heading
ROBOT_OUTLINE_COLOR = (1.0, 0.0, 0.0, 1.0)  # red, green, blue, opacity: 0 to 1
ROBOT_FILL_COLOR = (1.0, 0.0, 0.0, 0.3)
ROBOT_OUTLINE_THICKNESS_PX = 4.0
ROBOT_DOT_DISTANCE_MM = 100.0  # from the robot center toward its front
ROBOT_DOT_DIAMETER_PX = 20.0
ROBOT_DOT_COLOR = (1.0, 1.0, 1.0, 1.0)
ROBOT_DOT_OUTLINE_COLOR = (0.0, 0.0, 0.0, 1.0)
ROBOT_DOT_OUTLINE_THICKNESS_PX = 3.0

# --- Drawing: amalgames -----------------------------------------------------
# The diameter is the amalgame's size. Smaller circles, including size 0, are
# drawn at this diameter so they stay visible. 0 = no minimum.
AMALGAMES_MIN_DIAMETER_PX = 8.0
AMALGAMES_OUTLINE_COLOR = (0.0, 1.0, 1.0, 1.0)  # red, green, blue, opacity
AMALGAMES_FILL_COLOR = (0.0, 1.0, 1.0, 0.3)
AMALGAMES_OUTLINE_THICKNESS_PX = 2.0
# ----------------------------------------------------------------------------

log = logging.getLogger("ecal_foxglove.convert")


def _timestamp(timestamp_ns: int) -> Timestamp:
    sec, nsec = divmod(timestamp_ns, 1_000_000_000)
    return Timestamp(sec, nsec)


def encode_image(png: bytes, timestamp_ns: int) -> bytes:
    """Serialize PNG bytes as a Protobuf foxglove.CompressedImage."""
    return CompressedImage(
        timestamp=_timestamp(timestamp_ns), frame_id=FRAME_ID, data=png, format="png"
    ).encode()


def robot_to_pixel(
    x_mm: float,
    y_mm: float,
    theta: float,
    forward_mm: float = 0.0,
    left_mm: float = 0.0,
) -> tuple[float, float]:
    """Pixel position of a point fixed on the robot.

    x_mm, y_mm: robot center in the position frame, already in millimeters.
    theta: heading as received (see ANGLE_UNIT_TO_RAD).
    forward_mm, left_mm: the point's offset from the robot center.
    """
    heading = theta * ANGLE_UNIT_TO_RAD + THETA_OFFSET_RAD
    # Offset and rotate in the position frame first, so that flipping an axis
    # mirrors the heading along with the position.
    px_mm = x_mm + forward_mm * math.cos(heading) - left_mm * math.sin(heading)
    py_mm = y_mm + forward_mm * math.sin(heading) + left_mm * math.cos(heading)
    table_x_mm = ORIGIN_X_MM + X_AXIS_SIGN * px_mm
    table_y_mm = ORIGIN_Y_MM + Y_AXIS_SIGN * py_mm
    # Image pixels start at the top-left corner, with v going down.
    u = table_x_mm * MAP_WIDTH_PX / MAP_WIDTH_MM
    v = MAP_HEIGHT_PX - table_y_mm * MAP_HEIGHT_PX / MAP_HEIGHT_MM
    return u, v


def _pixel_point(
    x_mm: float, y_mm: float, theta: float, forward_mm: float = 0.0, left_mm: float = 0.0
) -> Point2:
    u, v = robot_to_pixel(x_mm, y_mm, theta, forward_mm, left_mm)
    return Point2(x=u, y=v)


def encode_robot_annotation(x_mm: float, y_mm: float, theta: float, timestamp_ns: int) -> bytes:
    """Serialize the robot rectangle and heading dot as foxglove.ImageAnnotations."""
    half_length, half_width = ROBOT_LENGTH_MM / 2, ROBOT_WIDTH_MM / 2
    corners = [
        _pixel_point(x_mm, y_mm, theta, forward, left)
        for forward, left in (
            (half_length, half_width),
            (-half_length, half_width),
            (-half_length, -half_width),
            (half_length, -half_width),
        )
    ]
    stamp = _timestamp(timestamp_ns)
    body = PointsAnnotation(
        timestamp=stamp,
        type=PointsAnnotationType.LineLoop,
        points=corners,
        outline_color=Color(**dict(zip("rgba", ROBOT_OUTLINE_COLOR))),
        fill_color=Color(**dict(zip("rgba", ROBOT_FILL_COLOR))),
        thickness=ROBOT_OUTLINE_THICKNESS_PX,
    )
    dot = CircleAnnotation(
        timestamp=stamp,
        position=_pixel_point(x_mm, y_mm, theta, forward_mm=ROBOT_DOT_DISTANCE_MM),
        diameter=ROBOT_DOT_DIAMETER_PX,
        thickness=ROBOT_DOT_OUTLINE_THICKNESS_PX,
        fill_color=Color(**dict(zip("rgba", ROBOT_DOT_COLOR))),
        outline_color=Color(**dict(zip("rgba", ROBOT_DOT_OUTLINE_COLOR))),
    )
    return ImageAnnotations(points=[body], circles=[dot]).encode()


def encode_amalgames_annotation(
    amalgames: Iterable[tuple[float, float, float]],
    pose: tuple[float, float, float] | None,
    timestamp_ns: int,
) -> bytes:
    """Serialize one circle per amalgame as foxglove.ImageAnnotations.

    amalgames: (x, y, diameter) of each one, in millimeters.
    pose: robot (x_mm, y_mm, theta) if x, y are relative to the robot, or None
        if they are already in the position frame.
    """
    stamp = _timestamp(timestamp_ns)
    circles = []
    for x_mm, y_mm, size_mm in amalgames:
        if pose is None:
            center = _pixel_point(x_mm, y_mm, 0.0)
        else:
            center = _pixel_point(*pose, forward_mm=x_mm, left_mm=y_mm)
        diameter_px = size_mm * MAP_WIDTH_PX / MAP_WIDTH_MM
        circles.append(
            CircleAnnotation(
                timestamp=stamp,
                position=center,
                diameter=max(diameter_px, AMALGAMES_MIN_DIAMETER_PX),
                thickness=AMALGAMES_OUTLINE_THICKNESS_PX,
                fill_color=Color(**dict(zip("rgba", AMALGAMES_FILL_COLOR))),
                outline_color=Color(**dict(zip("rgba", AMALGAMES_OUTLINE_COLOR))),
            )
        )
    return ImageAnnotations(circles=circles).encode()


def create_publisher(topic: str, message_cls: type) -> ecal_core.Publisher:
    """Create an eCAL publisher advertising a Foxglove message schema.

    message_cls: a class from foxglove.messages, e.g. CompressedImage.
    """
    schema = message_cls.get_schema()
    data_type = ecal_core.DataTypeInformation(
        name=schema.name, encoding="proto", descriptor=schema.data
    )
    return ecal_core.Publisher(topic, data_type)


class ProtoDecoder:
    """Decodes Protobuf messages with the schema their publisher sends."""

    def __init__(self) -> None:
        self._classes: dict[str, Any] = {}  # message class per Protobuf type name

    def decode(self, data_type: Any, payload: bytes) -> Any:
        cls = self._classes.get(data_type.name)
        if cls is None:
            # No .proto files needed.
            cls = pb_helper.get_type_from_descriptor(data_type.name, data_type.descriptor)
            self._classes[data_type.name] = cls
        return cls.FromString(bytes(payload))


def _send_time_us(data: Any) -> int:
    """eCAL send time of a received message, or now if it has none."""
    return data.send_timestamp if data.send_timestamp > 0 else time.time_ns() // 1000


class RobotDrawer:
    """Turns each position message into a robot annotation."""

    def __init__(self, publisher: Any, to_mm: float) -> None:
        """to_mm: factor that turns the received x and y into millimeters."""
        self._publisher = publisher
        self._to_mm = to_mm
        self._decoder = ProtoDecoder()
        # Latest (x_mm, y_mm, theta). Replaced as one object: read from another thread.
        self.pose: tuple[float, float, float] | None = None

    def on_position(self, _topic_id: Any, data_type: Any, data: Any) -> None:
        """eCAL receive callback: runs on an eCAL thread and must not raise."""
        try:
            position = self._decoder.decode(data_type, data.buffer)
            x, y, theta = position.x, position.y, position.theta
            if not all(map(math.isfinite, (x, y, theta))):
                log.warning("ignoring non-finite position: %s, %s, %s", x, y, theta)
                return
            self.pose = (x * self._to_mm, y * self._to_mm, theta)
            timestamp_us = _send_time_us(data)
            payload = encode_robot_annotation(*self.pose, timestamp_us * 1000)
            # Keep the position's send time so the bridge and player see the same moment.
            self._publisher.send(payload, timestamp_us)
        except Exception as exc:  # noqa: BLE001 - a bad message must not kill the callback
            log.warning("cannot draw position from '%s': %s", POSITION_TOPIC, exc)


class AmalgamesDrawer:
    """Turns each amalgames message into circle annotations."""

    def __init__(
        self,
        publisher: Any,
        to_mm: float,
        get_pose: Callable[[], tuple[float, float, float] | None] | None,
    ) -> None:
        """get_pose: latest robot pose, for robot-relative data; None for table data."""
        self._publisher = publisher
        self._to_mm = to_mm
        self._get_pose = get_pose
        self._decoder = ProtoDecoder()
        self._warned_no_pose = False

    def on_amalgames(self, _topic_id: Any, data_type: Any, data: Any) -> None:
        """eCAL receive callback: runs on an eCAL thread and must not raise."""
        try:
            pose = None
            if self._get_pose is not None:
                pose = self._get_pose()
                if pose is None:
                    if not self._warned_no_pose:
                        log.warning("amalgames not drawn until '%s' is received", POSITION_TOPIC)
                        self._warned_no_pose = True
                    return
            message = self._decoder.decode(data_type, data.buffer)
            amalgames = [
                (x * self._to_mm, y * self._to_mm, size * self._to_mm)
                for x, y, size in zip(message.x, message.y, message.size, strict=True)
                if all(map(math.isfinite, (x, y, size)))
            ]
            timestamp_us = _send_time_us(data)
            payload = encode_amalgames_annotation(amalgames, pose, timestamp_us * 1000)
            self._publisher.send(payload, timestamp_us)
        except Exception as exc:  # noqa: BLE001 - a bad message must not kill the callback
            log.warning("cannot draw amalgames from '%s': %s", AMALGAMES_TOPIC, exc)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    png = IMAGE_PATH.read_bytes()  # fail before joining eCAL if the file is missing
    ecal_core.initialize("ecal_foxglove_convert")
    try:
        image_publisher = create_publisher(IMAGE_TOPIC, CompressedImage)
        robot = RobotDrawer(
            create_publisher(ROBOT_ANNOTATION_TOPIC, ImageAnnotations),
            to_mm=UNIT_TO_MM[POSITION_UNIT],  # an unknown unit fails at startup
        )
        amalgames = AmalgamesDrawer(
            create_publisher(AMALGAMES_ANNOTATION_TOPIC, ImageAnnotations),
            to_mm=UNIT_TO_MM[AMALGAMES_UNIT],
            get_pose={"lidar": lambda: robot.pose, "table": None}[AMALGAMES_FRAME],
        )
        position_subscriber = ecal_core.Subscriber(POSITION_TOPIC)
        position_subscriber.set_receive_callback(robot.on_position)
        amalgames_subscriber = ecal_core.Subscriber(AMALGAMES_TOPIC)
        amalgames_subscriber.set_receive_callback(amalgames.on_amalgames)
        log.info(
            "drawing '%s' (in %s) and '%s' (in %s, %s frame)",
            POSITION_TOPIC,
            POSITION_UNIT,
            AMALGAMES_TOPIC,
            AMALGAMES_UNIT,
            AMALGAMES_FRAME,
        )
        while not stop.is_set() and ecal_core.ok():
            image_publisher.send(encode_image(png, time.time_ns()))
            stop.wait(PUBLISH_PERIOD_S)
        position_subscriber.remove_receive_callback()
        amalgames_subscriber.remove_receive_callback()
    finally:
        ecal_core.finalize()
        log.info("stopped convert node")

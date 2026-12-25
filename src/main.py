"""Bridge every eCAL topic carrying Protobuf or string data to Foxglove.

Run from the project root:
    .venv/bin/python src/main.py

Settings are the constants below.
"""

import logging
import signal
import subprocess
import threading
from pathlib import Path

import ecal.nanobind_core as ecal_core

from client_publisher import ClientPublisher
from ecal_discovery import MessageSink, close_discover, start_discover
from ecal_player_gate import PlayerGatedSink
from foxglove_publisher import FoxglovePublisher
from proto_types import load_proto_types

# --- Settings ---------------------------------------------------------------
FOXGLOVE_HOST = "0.0.0.0"  # Foxglove WebSocket server bind address
FOXGLOVE_PORT = 8765  # Foxglove WebSocket server port
CLIENT_TOPIC_TYPES = {"odom_pos": "enac.Position"}  # used when the client gives no known type
PROTO_DIR = Path(__file__).resolve().parent.parent / "proto"  # types clients can publish
ZERO_BASED_PLAYER_TIME = True  # while a measurement is loaded, Foxglove time starts at 0 s

MESSAGE_BACKLOG_SIZE = 1024  # messages buffered per client; the oldest is dropped when full
PLAYER_STATE_TIMEOUT_S = 3.0  # player state older than this = player gone, stop pausing
ALLOW_CLIENT_PUBLISH = True  # let Foxglove clients publish to eCAL
DISCOVERY_INTERVAL_S = 1.0  # discovery poll period (seconds)
VERBOSE = False  # True = debug logs (e.g. skipped topics)
# ----------------------------------------------------------------------------

log = logging.getLogger("ecal_foxglove")


def make_client_publisher() -> ClientPublisher | None:
    """Build the Foxglove to eCAL publisher; None if disabled or the types cannot load."""
    if not ALLOW_CLIENT_PUBLISH:
        return None
    try:
        types = load_proto_types(PROTO_DIR)
    except (OSError, subprocess.CalledProcessError) as exc:
        log.error("publishing from Foxglove disabled: %s %s", exc, getattr(exc, "stderr", ""))
        return None
    return ClientPublisher(types, CLIENT_TOPIC_TYPES)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.DEBUG if VERBOSE else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    stop_main = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop_main.set())

    ecal_core.initialize("ecal_foxglove")
    client_publisher = make_client_publisher()
    publisher = FoxglovePublisher(
        host=FOXGLOVE_HOST,
        port=FOXGLOVE_PORT,
        message_backlog_size=MESSAGE_BACKLOG_SIZE,
        client_publisher=client_publisher,
    )
    sink: MessageSink = PlayerGatedSink(
        publisher,
        stale_after_s=PLAYER_STATE_TIMEOUT_S,
        zero_based_time=ZERO_BASED_PLAYER_TIME,
    )
    discovery = start_discover(interval=DISCOVERY_INTERVAL_S, sink=sink)
    try:
        while not stop_main.is_set() and ecal_core.ok():
            stop_main.wait(0.2)
    finally:
        close_discover(discovery)
        publisher.close()
        if client_publisher is not None:
            client_publisher.close()
        ecal_core.finalize()
        log.info("stopped ecal_foxglove bridge")

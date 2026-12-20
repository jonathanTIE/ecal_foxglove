"""Bridge every eCAL topic carrying Protobuf or string data to Foxglove.

Run from the project root:
    .venv/bin/python src/main.py

Settings are the constants below.
"""

import logging
import signal
import threading

import ecal.nanobind_core as ecal_core

from ecal_discovery import MessageSink, close_discover, start_discover
from ecal_player_gate import PlayerGatedSink
from foxglove_publisher import FoxglovePublisher

# --- Settings ---------------------------------------------------------------
DISCOVERY_INTERVAL_S = 1.0  # discovery poll period (seconds)
MAX_PRINT_CHARS = 200  # truncate printed payloads to this length (0 = no printing)
FOXGLOVE_HOST = "0.0.0.0"  # Foxglove WebSocket server bind address
FOXGLOVE_PORT = 8765  # Foxglove WebSocket server port
PAUSE_WITH_ECAL_PLAYER = True  # publish nothing while the eCAL player is not playing
PLAYER_STATE_TIMEOUT_S = 3.0  # player state older than this = player gone, publish again
ZERO_BASED_PLAYER_TIME = True  # while a measurement is loaded, Foxglove time starts at 0 s
FORWARD_PLAYER_STATE_WHILE_PAUSED = False  # True = keep sending the player state (2 Hz) when paused
VERBOSE = False  # True = debug logs (e.g. skipped topics)
# ----------------------------------------------------------------------------

log = logging.getLogger("ecal_foxglove")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.DEBUG if VERBOSE else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    stop_main = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop_main.set())

    ecal_core.initialize("ecal_foxglove")
    publisher = FoxglovePublisher(host=FOXGLOVE_HOST, port=FOXGLOVE_PORT)
    sink: MessageSink = publisher
    if PAUSE_WITH_ECAL_PLAYER or ZERO_BASED_PLAYER_TIME:
        sink = PlayerGatedSink(
            publisher,
            stale_after_s=PLAYER_STATE_TIMEOUT_S,
            pause_when_not_playing=PAUSE_WITH_ECAL_PLAYER,
            forward_state_while_paused=FORWARD_PLAYER_STATE_WHILE_PAUSED,
            zero_based_time=ZERO_BASED_PLAYER_TIME,
        )
    discovery = start_discover(max_chars=MAX_PRINT_CHARS, interval=DISCOVERY_INTERVAL_S, sink=sink)
    try:
        while not stop_main.is_set() and ecal_core.ok():
            stop_main.wait(0.2)
    finally:
        close_discover(discovery)
        publisher.close()
        ecal_core.finalize()
        log.info("stopped ecal_foxglove bridge")

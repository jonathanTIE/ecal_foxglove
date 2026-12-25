"""Follow the eCAL player: pause with it, and make Foxglove time start at 0.

The eCAL player publishes its state on ``__ecalplay_state__``
(``eCAL.pb.play.State``). PlayerGatedSink wraps another MessageSink and uses it to:

* **Pause**: while ``playing`` is False (player empty, stopped or paused) the
  player's own messages are dropped, so Foxglove sees no new replayed data. The
  player is the process that publishes the state; messages from other processes
  are live and always pass. The first "not playing" state is still forwarded so
  Foxglove can show the transition; the repeats are dropped because their fresh
  timestamps could keep Foxglove's live clock moving.
* **Zero-based time**: while a measurement is loaded, timestamps are rewritten
  so the first frame of the measurement is at 0 s. Messages that already carry
  measurement timestamps are shifted by ``first_timestamp_nsecs``; messages
  stamped with wall-clock time are placed using the player's reported position
  (``current_measurement_timestamp_nsecs``, advanced by elapsed time x speed).

Fail-open: with no state yet, or none for ``stale_after_s`` seconds (player
closed), messages are forwarded unchanged, so live eCAL publishers keep working.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ecal.msg.proto import helper as pb_helper

from ecal_discovery import MessageSink, PublisherId, TopicInfo

log = logging.getLogger("ecal_foxglove.player_gate")

PLAYER_STATE_TOPIC = "__ecalplay_state__"

# A timestamp this close to the measurement's [first, last] range is treated as
# measurement time rather than wall-clock time.
_MEASUREMENT_TIME_TOLERANCE_NS = 5_000_000_000


@dataclass(frozen=True)
class PlayerState:
    """Snapshot of the fields we use from eCAL.pb.play.State."""

    playing: bool
    measurement_loaded: bool
    first_ns: int
    last_ns: int
    position_ns: int  # current_measurement_timestamp_nsecs
    speed: float
    received_at: float  # sink clock at reception
    source: PublisherId  # the player process


class PlayerGatedSink:
    """MessageSink decorator: pauses with the eCAL player and rebases time to 0."""

    def __init__(
        self,
        inner: MessageSink,
        stale_after_s: float,
        zero_based_time: bool = True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._inner = inner
        self._stale_after_s = stale_after_s
        self._zero_based_time = zero_based_time
        self._clock = clock
        self._state_cls: Any = None
        # Replaced as one object so readers never see a torn update.
        self._state: PlayerState | None = None

    def add_topic(self, info: TopicInfo) -> None:
        if info.name == PLAYER_STATE_TOPIC and info.encoding == "proto" and self._state_cls is None:
            self._state_cls = pb_helper.get_type_from_descriptor(info.type_name, info.descriptor)
        self._inner.add_topic(info)

    def remove_topic(self, info: TopicInfo) -> None:
        self._inner.remove_topic(info)

    def publish(
        self, info: TopicInfo, payload: bytes, timestamp_us: int, source: PublisherId
    ) -> None:
        if info.name == PLAYER_STATE_TOPIC:
            was_paused = self.is_paused()
            self._update_state(payload, source)
            if was_paused and self.is_paused():
                return  # repeat of "not playing": nothing new for Foxglove
        elif self._is_from_paused_player(source):
            return
        state = self._fresh_state()
        if self._zero_based_time and state is not None and state.measurement_loaded:
            timestamp_us = self._to_measurement_time_us(state, timestamp_us)
        self._inner.publish(info, payload, timestamp_us, source)

    def is_paused(self) -> bool:
        """True if a recent player state says it is not playing."""
        state = self._fresh_state()
        return state is not None and not state.playing

    def _is_from_paused_player(self, source: PublisherId) -> bool:
        state = self._fresh_state()
        return state is not None and not state.playing and state.source == source

    def _fresh_state(self) -> PlayerState | None:
        state = self._state
        if state is None or self._clock() - state.received_at > self._stale_after_s:
            return None
        return state

    def _is_measurement_time(self, state: PlayerState, ts_ns: int) -> bool:
        tol = _MEASUREMENT_TIME_TOLERANCE_NS
        return state.first_ns - tol <= ts_ns <= state.last_ns + tol

    def _to_measurement_time_us(self, state: PlayerState, timestamp_us: int) -> int:
        """Rebase a timestamp to microseconds since the start of the measurement.

        Two kinds of timestamp can reach us:
          * measurement time: when the data was originally recorded
            It lies inside [first_ns, last_ns] of the measurement.
          * wall-clock time: the real time of day when the player sent the message. 
            It says nothing about where we are in the recording. eg : live topic, ecal player topic
        """
        ts_ns = timestamp_us * 1000
        if self._is_measurement_time(state, ts_ns):
            rel_ns = ts_ns - state.first_ns
        else:
            # Wall-clock time: ignore the stamp and use the player's own position.
            # The state arrives only ~2x per second, so while playing we advance the
            # position by the time elapsed since it arrived, scaled by playback speed.
            elapsed_s = self._clock() - state.received_at if state.playing else 0.0
            rel_ns = state.position_ns - state.first_ns + int(elapsed_s * state.speed * 1e9)
        # Keep the result inside the measurement: interpolation can overshoot the end,
        # and a stamp within the tolerance before the start would be negative.
        rel_ns = min(max(rel_ns, 0), max(state.last_ns - state.first_ns, 0))
        return rel_ns // 1000

    def _update_state(self, payload: bytes, source: PublisherId) -> None:
        if self._state_cls is None:
            return
        try:
            msg = self._state_cls()
            msg.ParseFromString(payload)
            info = msg.measurement_info
            new = PlayerState(
                playing=bool(msg.playing),
                measurement_loaded=bool(msg.measurement_loaded),
                first_ns=int(info.first_timestamp_nsecs),
                last_ns=int(info.last_timestamp_nsecs),
                position_ns=int(msg.current_measurement_timestamp_nsecs),
                speed=float(msg.actual_speed) or 1.0,
                received_at=self._clock(),
                source=source,
            )
        except Exception as exc:  # noqa: BLE001 - a bad state message must not kill the callback
            log.warning("cannot decode player state: %s", exc)
            return
        previous = self._state
        self._state = new
        if previous is None or previous.playing != new.playing:
            log.info("eCAL player %s", "playing: forwarding" if new.playing else "not playing: paused")
        if previous is None or previous.measurement_loaded != new.measurement_loaded:
            log.info("measurement %s", "loaded: time starts at 0" if new.measurement_loaded else "unloaded")

    def close(self) -> None:
        """Nothing to release here; the wrapped sink is closed by its owner."""

"""Stop forwarding data to Foxglove while the eCAL player is not playing.

The eCAL player publishes its state on the topic ``__ecalplay_state__``
(``eCAL.pb.play.State``); its ``playing`` field is False when the player is
empty, stopped or paused. PlayerGatedSink wraps another MessageSink and drops
every message while that field is False, so Foxglove sees no new data and stays
"paused". The first "not playing" state is still forwarded so Foxglove can show
the transition; the repeats are dropped, because their fresh timestamps could
keep Foxglove's live clock (and plots) advancing.

Fail-open: if no state has been seen, or none for ``stale_after_s`` seconds
(player closed), everything is forwarded, so live eCAL publishers keep working.
"""

import logging
import time
from collections.abc import Callable
from typing import Any

from ecal.msg.proto import helper as pb_helper

from ecal_discovery import MessageSink, TopicInfo

log = logging.getLogger("ecal_foxglove.player_gate")

PLAYER_STATE_TOPIC = "__ecalplay_state__"


class PlayerGatedSink:
    """MessageSink decorator that pauses forwarding while the eCAL player is not playing."""

    def __init__(
        self,
        inner: MessageSink,
        stale_after_s: float,
        forward_state_while_paused: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._inner = inner
        self._stale_after_s = stale_after_s
        self._forward_state_while_paused = forward_state_while_paused
        self._clock = clock
        self._state_cls: Any = None
        # (playing, time received); replaced as one object so readers never see a torn update.
        self._state: tuple[bool, float] | None = None

    def add_topic(self, info: TopicInfo) -> None:
        if info.name == PLAYER_STATE_TOPIC and info.encoding == "proto" and self._state_cls is None:
            self._state_cls = pb_helper.get_type_from_descriptor(info.type_name, info.descriptor)
        self._inner.add_topic(info)

    def publish(self, info: TopicInfo, payload: bytes, timestamp_us: int) -> None:
        if info.name == PLAYER_STATE_TOPIC:
            was_paused = self.is_paused()
            self._update_state(payload)
            if was_paused and self.is_paused() and not self._forward_state_while_paused:
                return  # repeat of "not playing": nothing new for Foxglove
        elif self.is_paused():
            return
        self._inner.publish(info, payload, timestamp_us)

    def remove_topic(self, info: TopicInfo) -> None:
        self._inner.remove_topic(info)

    def is_paused(self) -> bool:
        """True if a recent player state says it is not playing."""
        state = self._state
        if state is None:
            return False
        playing, received_at = state
        return not playing and self._clock() - received_at <= self._stale_after_s

    def _update_state(self, payload: bytes) -> None:
        if self._state_cls is None:
            return
        try:
            msg = self._state_cls()
            msg.ParseFromString(payload)
            playing = bool(msg.playing)
        except Exception as exc:  # noqa: BLE001 - a bad state message must not kill the callback
            log.warning("cannot decode player state: %s", exc)
            return
        previous = self._state
        self._state = (playing, self._clock())
        if previous is None or previous[0] != playing:
            log.info("eCAL player %s", "playing: forwarding" if playing else "not playing: paused")

    def close(self) -> None:
        """Nothing to release here; the wrapped sink is closed by its owner."""

# ecal_foxglove

A [eCAL](https://eclipse-ecal.github.io/ecal/) to Foxglove Websocket bridge that shows live data in Foxglove/Lichtblick. It discovers eCAL topics automatically, subscribes to
them and republishes them. Record/Replay is handled by eCAL.

## Setup

You need Python 3.10 or newer. From the project root:

```bash
python3 -m venv .venv
```

```bash
.venv/bin/pip install -r requirements.txt
```

## Run

```bash
.venv/bin/python src/main.py
```

In Foxglove, open a "Foxglove WebSocket" connection to `ws://localhost:8765` (from another
computer, use the address of the machine running the bridge). Stop the bridge with `Ctrl+C`.

### Settings

In src/main.py

## Table image and robot position

```bash
.venv/bin/python src/convert.py
```

With the bridge running, add an Image panel in Foxglove, select the `table_image` topic and
enable the `table_annotations` annotations. The robot is a rectangle, with a dot toward its
front, drawn from `odom_pos` (`x`, `y` in meters, `theta` in radians).

## Tests

```bash
.venv/bin/python -m unittest discover -s tests
```

The tests use fake eCAL subscribers and a fake Foxglove server, so no publisher, player or
Foxglove is needed. A warning about a player state that cannot be decoded is expected.


- **Protobuf topics** are forwarded as they are, with the schema published by eCAL.
- **String topics** are sent as JSON: `{"data": "<text>"}`.
- **Timestamps** are the eCAL send time, or the receive time if the send time is missing.
  The player gate may rewrite them while a measurement is loaded.

## Known limitations

**Data**
- Only Protobuf and string topics are supported. Others (FlatBuffers, Cap'n Proto, raw
  binary) are skipped, which is only logged when `VERBOSE` is on.
- A topic has one type: if publishers of the same name disagree, the first one found wins.
  A type change is missed if the publisher restarts before discovery notices it left.
- Invalid UTF-8 in string topics is replaced by `�`.

**eCAL player**
- Messages received while the player is stopped or paused are dropped, including those from
  live publishers. Set `PAUSE_WITH_ECAL_PLAYER = False` to keep them.
- Messages stamped with wall-clock time are placed using the player's position, which is an
  estimate.

## TODO

`ecal_player_gate._to_measurement_time_us()`: is it useful to keep wall-clock time? It only
helps when live and replayed data are mixed.

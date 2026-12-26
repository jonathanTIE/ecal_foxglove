# ecal_foxglove

A [eCAL](https://eclipse-ecal.github.io/ecal/) to Foxglove Websocket bridge that shows live data in Foxglove/Lichtblick. It discovers eCAL topics automatically, subscribes to
them and republishes them. Foxglove can also publish to eCAL. Record/Replay is handled by eCAL.

## Setup

You need Python 3.10 or newer, and `protoc` to publish from Foxglove
(`sudo apt install protobuf-compiler`). The `proto` folder is a Git submodule: after cloning, run

```bash
git submodule update --init
```

Then, from the project root:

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

For the display module :
```bash
.venv/bin/python src/convert.py
```

### Settings

In src/main.py and src/convert.py

## Publishing from Foxglove to eCAL

The bridge also discovers its own publisher, so the topic shows up in Foxglove.
If not, type may be needed because Foxglove doesn't know it, modify CLIENT_TOPIC_TYPES in main.py.

## Table image and robot position

Annotations:

- `robot_pos_annotation`: the robot, a rectangle with a dot toward its front, drawn from
  `ekf_pos` (`x`, `y` in millimeters, `theta` in radians).
- `amalgames_annotation`: one circle per entry of `amalgames` (`x`, `y`, `size` in
  millimeters, `size` being the diameter). Very small or 0 sizes get a minimum diameter.
  `x`, `y` are taken as relative to the robot (`AMALGAMES_FRAME = "lidar"`), so nothing is
  drawn until a position is received; use `"table"` if they are table coordinates.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests
```

The tests use fake eCAL subscribers and a fake Foxglove server, so no publisher, player or
Foxglove is needed. The publishing tests need `protoc`. A warning about a player state that cannot be decoded is expected.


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
- While the player is stopped or paused, its messages are dropped. Messages from other
  processes (live publishers) still pass.
- While paused with `ZERO_BASED_PLAYER_TIME` on, live messages are all stamped with the
  paused position, so their new values pile up at one point of a plot.
- Messages stamped with wall-clock time are placed using the player's position, which is an
  estimate.

## TODO

`ecal_player_gate._to_measurement_time_us()`: is it useful to keep wall-clock time? It only
helps when live and replayed data are mixed.

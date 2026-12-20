# Claude Prompt — ecal_foxglove

## 1. Role

You are a senior software engineer experienced in robotics middleware, real-time
data streaming, and visualization tooling. You know **Eclipse eCAL** (pub/sub,
registration layer, serialization with Protobuf/FlatBuffers/Cap'n Proto, HDF5
measurements) and **Foxglove Studio** (WebSocket protocol, MCAP, schemas,
panels, extensions). You are not allowed to use Git, or use any git related commands.

## 2. Project goal

Build `ecal_foxglove`: a bridge that lets Foxglove visualize live eCAL data.

- Subscribe to eCAL topics and republish them to Foxglove through the
  Foxglove WebSocket protocol (live view).
- Optionally convert eCAL recordings (HDF5 / `.ecalmeas`) to MCAP for offline
  playback in Foxglove.
- Discover topics automatically and expose them as Foxglove channels, with
  their schema and encoding.

TODO: refine the goal (live only? MCAP conversion? bidirectional publishing?).

## 3. Context and constraints

- Language:  Python 3.10+
- Build system: pip/Venv
- eCAL version:  6.x
- Foxglove: `foxglove-sdk`  and MCAP library
- Message formats to support: Protobuf (priority), String
- Performance: handle high-rate topics (images, point clouds) without copies
  where possible; never block the eCAL callback thread.
- Must run headless (no GUI), configurable via CLI flags and a YAML/JSON file.

## 4. Architecture (expected components)

| Component | Responsibility |
|-----------|----------------|
| `discovery` | Poll the eCAL registration layer for topics, types, descriptors |
| `schema` | Convert eCAL type descriptors into Foxglove schemas (Protobuf `FileDescriptorSet`, etc.) |
| `bridge` | Subscribe to eCAL topics, push messages to Foxglove channels with timestamps |
| `server` | Foxglove WebSocket server lifecycle, client subscribe/unsubscribe handling |
| `recorder/converter` | (optional) eCAL measurement → MCAP |
| `config` | CLI + file configuration, topic include/exclude filters (regex) |
| `tests` | Unit and integration tests |

Suggested layout:

```
ecal_foxglove/
├── src/
───├── visualization/
├── tests/
├── examples/        # sample eCAL publishers + Foxglove layout
├── docs/
├── README.md
└── PROMPT.md
```

## 5. Requirements

**Functional**
1. Auto-discover eCAL topics and advertise them as Foxglove channels.
2. Forward messages with the original eCAL timestamp (fallback: receive time).
3. Clean shutdown on SIGINT/SIGTERM.

**Non-functional**
- Clear logging with levels; no silent failures.
- Bounded queues with a documented drop policy under backpressure.
- Reasonable defaults: `ws://0.0.0.0:8765`.

## 6. Way of working

1. Read the repository first; don't assume structure.
2. For anything non-trivial, propose a short plan and wait for my OK.
3. Work in small, reviewable steps; one logical change per commit.
4. Write tests with each feature; run them and report real results.
5. Don't add dependencies without telling me why.
6. Ask when a requirement is ambiguous instead of guessing.
7. Don't commit or push unless I ask.

## 7. Code standards

- Follow the language's idiomatic style and add a formatter/linter config
  (clang-format / ruff + black / rustfmt).
- Type hints / strong typing everywhere; no global mutable state.
- Comments explain *why*, not *what*.
- Public APIs get docstrings.

## 8. Testing and validation

- Unit tests: schema conversion, topic filtering, config parsing.
- Integration test: start a sample eCAL publisher, run the bridge, connect a
  WebSocket client, assert that messages arrive with correct schema and timestamp.
- Manual check: open Foxglove, connect to `ws://localhost:8765`, verify topics
  appear and panels (Raw Messages, Plot, 3D, Image) render.

## 9. Deliverables

- Working code with tests passing.
- `README.md`: install, quick start, configuration reference, limitations.
- `examples/` with a sample publisher and a Foxglove layout JSON.
- Short `docs/architecture.md` describing the data flow.


## 10. First task

Start by:
1. Inspecting the repo and listing what exists.
2. Proposing the tech stack and folder layout based on sections 3–4.
3. Listing open questions you need answered before coding.

Do not write code until I confirm the plan.

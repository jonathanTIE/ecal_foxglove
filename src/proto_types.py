"""Load the message types of a folder of .proto files at runtime.

``protoc`` compiles the folder into a descriptor set, so no Python code has to be
generated or committed.
"""

import subprocess
import tempfile
from pathlib import Path

from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
from google.protobuf.message import Message


class ProtoTypes:
    """The message types of one compiled descriptor set."""

    def __init__(self, files: descriptor_pb2.FileDescriptorSet) -> None:
        self._files = {f.name: f for f in files.file}
        self._pool = descriptor_pool.DescriptorPool()
        # protoc lists dependencies before the files that import them.
        for file in files.file:
            self._pool.Add(file)

    def get(self, type_name: str) -> tuple[type[Message], bytes] | None:
        """Return (message class, serialized FileDescriptorSet) of a type, or None.

        type_name is the full name, e.g. "enac.Position". The descriptor set holds
        the type's file and its imports, which is what eCAL subscribers expect.
        """
        try:
            descriptor = self._pool.FindMessageTypeByName(type_name)
        except KeyError:
            return None
        needed: dict[str, descriptor_pb2.FileDescriptorProto] = {}

        def collect(file_name: str) -> None:
            if file_name in needed:
                return
            for dependency in self._files[file_name].dependency:
                collect(dependency)
            needed[file_name] = self._files[file_name]

        collect(descriptor.file.name)
        files = descriptor_pb2.FileDescriptorSet(file=needed.values())
        return message_factory.GetMessageClass(descriptor), files.SerializeToString()


def load_proto_types(proto_dir: Path) -> ProtoTypes:
    """Compile every .proto file under proto_dir with protoc.

    Raises FileNotFoundError if there is no .proto file or protoc is not installed,
    and subprocess.CalledProcessError (with stderr) if a file does not compile.
    """
    sources = sorted(str(p.relative_to(proto_dir)) for p in proto_dir.rglob("*.proto"))
    if not sources:
        raise FileNotFoundError(f"no .proto file in {proto_dir} (submodule not initialised?)")
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "types.bin"
        subprocess.run(
            [
                "protoc",
                f"--proto_path={proto_dir}",
                "--include_imports",
                f"--descriptor_set_out={output}",
                *sources,
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        return ProtoTypes(descriptor_pb2.FileDescriptorSet.FromString(output.read_bytes()))

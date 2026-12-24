#!/usr/bin/env python3
"""
generate_grpc_code.py

Generates consortium/server/grpc/generated from the .proto file in /proto. Run it after
changing that file, and commit the result:

    uv run tools/generate_grpc_code.py
"""

import pathlib
import sys

import grpc_tools
from grpc_tools import protoc

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
_PROTO_DIRECTORY = _REPO_ROOT / "proto" / "consortium" / "provider" / "v1"
_WELL_KNOWN_PROTOS_DIRECTORY = pathlib.Path(grpc_tools.__file__).parent / "_proto"
# The generated modules import each other by the path protoc knows the .proto file under,
# so the directory is mapped to the package that they are generated into.
_PACKAGE_PATH = "consortium/server/grpc/generated"


def main() -> int:
    return protoc.main(
        [
            "protoc",
            f"--proto_path={_PACKAGE_PATH}={_PROTO_DIRECTORY}",
            f"--proto_path={_WELL_KNOWN_PROTOS_DIRECTORY}",
            f"--python_out={_REPO_ROOT}",
            f"--pyi_out={_REPO_ROOT}",
            f"--grpc_python_out={_REPO_ROOT}",
            f"{_PACKAGE_PATH}/generator_provider.proto",
        ]
    )


if __name__ == "__main__":
    sys.exit(main())

# Provider proofs of concept

Three throwaway remote providers, kept as a reference for trimming the contract in
`proto/consortium/provider/v1/generator_provider.proto`. They are not maintained, tested or
shipped. The two generator providers compile a Go hello world that prints the options it was
built with, so both need Go. The listener provider speaks the built-in `http_consortium`
protocol so built-in HTTP agents can talk to it.

| | Role / options | Lines | Of which protocol |
|---|---|---|---|
| `go/` | Generator — 21: every kind of option, value type and constraint | 443 | about 180 |
| `python/provider.py` | Generator — 2 | 185 | about 100 |
| `python/listener_provider.py` | Listener (`http_consortium`) — 2 | 222 | about 110 |

## Running them

Run everything from the repository root. Start a server:

```shell
uv sync --all-packages --extra grpc
uv run consortium.py server -db --grpc
```

The Python providers use the generated code of the server:

```shell
uv run python -m design.provider-pocs.python.provider 127.0.0.1:50051
uv run python -m design.provider-pocs.python.listener_provider 127.0.0.1:50051
```

The Go provider needs its own generated code, which is not committed:

```shell
go install google.golang.org/protobuf/cmd/protoc-gen-go@latest
go install google.golang.org/grpc/cmd/protoc-gen-go-grpc@latest
mkdir design/provider-pocs/go/pb
uv run python -m grpc_tools.protoc --proto_path=proto/consortium/provider/v1 --go_out=design/provider-pocs/go/pb --go_opt=paths=source_relative --go_opt=Mgenerator_provider.proto=throwaway/provider/pb --go-grpc_out=design/provider-pocs/go/pb --go-grpc_opt=paths=source_relative --go-grpc_opt=Mgenerator_provider.proto=throwaway/provider/pb generator_provider.proto
go -C design/provider-pocs/go run . -server 127.0.0.1:50051
```

## What they suggest

Candidates to look at, not decisions:

- **`RegisterTemplate.request_id`:** both always send `"1"`. The label is already unique, so
  `RegistrationResult` could name that instead.
- **`UploadPayloadHeader.session_id` and `payload_id`:** the server sends both only to the provider
  of the build, so one of them may be enough to show that an upload belongs to it.
- **`StopBuild` and `CancelBuild`:** both providers end the build in the same way. Only the answer
  differs.
- **`Heartbeat`:** the keepalive of gRPC might replace it.
- **Step states:** the server already gives a step that is still running the outcome of its build.
  The Python provider relies on that and never reports `BUILD_STEP_STATE_ERRORED`.
- **The rest of the protocol code** is the same for every provider: the lock around sending,
  answering starts, tracking builds to cancel, chunking uploads and reconnecting. A helper library
  per language would hide it without changing the contract.

package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"

	"google.golang.org/protobuf/types/known/structpb"

	"throwaway/provider/pb"
)

const program = `package main

import (
	"encoding/json"
	"fmt"
	"os"
	"runtime"
)

// In the order of the template. A nil value is an option that was left empty.
var values = []struct {
	Name  string
	Value any
}{
%s}

func main() {
	if len(os.Args) > 1 && os.Args[1] == "-json" {
		result := map[string]map[string]any{}
		for _, v := range values {
			result[v.Name] = map[string]any{"type": fmt.Sprintf("%%T", v.Value), "value": v.Value}
		}
		_ = json.NewEncoder(os.Stdout).Encode(result)
		return
	}
	fmt.Println(values[0].Value)
	fmt.Printf("compiled for %%s/%%s, with these values:\n\n", runtime.GOOS, runtime.GOARCH)
	for _, v := range values {
		if v.Value == nil {
			fmt.Printf("  %%-14s <not set>\n", v.Name)
			continue
		}
		fmt.Printf("  %%-14s %%-22T %%v\n", v.Name, v.Value, v.Value)
	}
}
`

func primitiveLiteral(p *pb.Primitive) string {
	switch v := p.Value.(type) {
	case *pb.Primitive_StringValue:
		return strconv.Quote(v.StringValue)
	case *pb.Primitive_IntegerValue:
		return fmt.Sprintf("int64(%d)", v.IntegerValue)
	case *pb.Primitive_FloatValue:
		return "float64(" + strconv.FormatFloat(v.FloatValue, 'g', -1, 64) + ")"
	case *pb.Primitive_BooleanValue:
		return strconv.FormatBool(v.BooleanValue)
	}
	panic(fmt.Sprintf("a value has no type: %v", p))
}

func literal(value *pb.OptionValue) string {
	var parts []string
	switch v := value.GetValue().(type) {
	case nil:
		return "nil"
	case *pb.OptionValue_Primitive:
		return primitiveLiteral(v.Primitive)
	case *pb.OptionValue_List:
		for _, item := range v.List.Values {
			parts = append(parts, primitiveLiteral(item))
		}
		return "[]any{" + strings.Join(parts, ", ") + "}"
	case *pb.OptionValue_Map:
		for _, key := range slices.Sorted(maps.Keys(v.Map.Values)) {
			parts = append(parts, strconv.Quote(key)+": "+primitiveLiteral(v.Map.Values[key]))
		}
		return "map[string]any{" + strings.Join(parts, ", ") + "}"
	}
	panic(fmt.Sprintf("an unknown kind of value: %v", value))
}

func (p *provider) build(ctx context.Context, start *pb.StartBuild) error {
	id := start.BuildId
	directory, err := os.MkdirTemp("", "hello-build-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(directory)

	step := func(name string, percent float64, run func() error) error {
		p.step(id, name, pb.BuildStepState_BUILD_STEP_STATE_RUNNING, "")
		if err := run(); err != nil {
			p.step(id, name, pb.BuildStepState_BUILD_STEP_STATE_ERRORED, err.Error())
			return err
		}
		p.step(id, name, pb.BuildStepState_BUILD_STEP_STATE_COMPLETED, "")
		p.send(&pb.ProviderEvent{Payload: &pb.ProviderEvent_BuildProgress{BuildProgress: &pb.BuildProgress{
			BuildId: id, PercentComplete: percent, Message: name + " done"}}})
		return nil
	}

	if err := step("render", 20, func() error {
		var rows strings.Builder
		for _, option := range options() {
			fmt.Fprintf(&rows, "\t{%q, %s},\n", option.Name, literal(start.Parameters[option.Name]))
		}
		source := fmt.Sprintf(program, rows.String())
		if err := os.WriteFile(filepath.Join(directory, "go.mod"), []byte("module hello\n\ngo 1.27\n"), 0o600); err != nil {
			return err
		}
		return os.WriteFile(filepath.Join(directory, "main.go"), []byte(source), 0o600)
	}); err != nil {
		return err
	}

	target := start.Parameters["target_os"].GetPrimitive().GetStringValue()
	binary := filepath.Join(directory, "hello")
	name := "hello-" + target
	if target == "windows" {
		name += ".exe"
	}
	if err := step("compile", 80, func() error {
		p.log(id, pb.LogEntryType_LOG_ENTRY_TYPE_INFO, "go build for "+target)
		command := exec.CommandContext(ctx, "go", "build", "-trimpath", "-ldflags=-s -w", "-o", binary, ".")
		command.Dir = directory
		command.Env = append(os.Environ(), "GOOS="+target, "CGO_ENABLED=0")
		if output, err := command.CombinedOutput(); err != nil {
			return fmt.Errorf("go build: %w: %s", err, output)
		}
		return nil
	}); err != nil {
		return err
	}

	return step("upload", 100, func() error {
		received, err := p.upload(ctx, start, binary, name, target)
		if err == nil {
			p.log(id, pb.LogEntryType_LOG_ENTRY_TYPE_SUCCESS, fmt.Sprintf("uploaded %s, %d bytes", name, received))
		}
		return err
	})
}

func (p *provider) upload(ctx context.Context, start *pb.StartBuild, path, name, target string) (uint64, error) {
	content, err := os.ReadFile(path)
	if err != nil {
		return 0, err
	}
	digest := sha256.Sum256(content)
	data, err := structpb.NewStruct(map[string]any{"target_os": target})
	if err != nil {
		return 0, err
	}
	stream, err := p.bridge.UploadPayload(ctx)
	if err != nil {
		return 0, err
	}
	// Send reports a refusal as io.EOF. CloseAndRecv has the reason.
	err = stream.Send(&pb.UploadPayloadRequest{Part: &pb.UploadPayloadRequest_Header{Header: &pb.UploadPayloadHeader{
		SessionId: p.sessionID, BuildId: start.BuildId, PayloadId: start.PayloadId, Name: name,
		Description: "Hello world that prints its options.", Sha256Hex: new(hex.EncodeToString(digest[:])), PayloadData: data}}})
	for chunk := range slices.Chunk(content, 64*1024) {
		if err != nil {
			break
		}
		err = stream.Send(&pb.UploadPayloadRequest{Part: &pb.UploadPayloadRequest_Chunk{Chunk: chunk}})
	}
	if err != nil && err != io.EOF {
		return 0, err
	}
	response, err := stream.CloseAndRecv()
	return response.GetBytesReceived(), err
}

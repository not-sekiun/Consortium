// A throwaway Consortium provider that compiles a hello world which prints its options.
package main

import (
	"context"
	"flag"
	"fmt"
	"log"
	"sync"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"

	"throwaway/provider/pb"
)

const label = "throwaway.agents.go_hello"

type provider struct {
	stream    grpc.BidiStreamingClient[pb.ProviderEvent, pb.ServerCommand]
	bridge    pb.GeneratorBridgeClient
	sessionID string
	// A stream allows one sender at a time.
	sending sync.Mutex
	// How to end each running build, by ID.
	cancels sync.Map
}

func (p *provider) send(event *pb.ProviderEvent) {
	p.sending.Lock()
	defer p.sending.Unlock()
	if err := p.stream.Send(event); err != nil {
		log.Printf("send: %v", err)
	}
}

func (p *provider) step(id, name string, state pb.BuildStepState, message string) {
	p.send(&pb.ProviderEvent{Payload: &pb.ProviderEvent_BuildStepUpdate{BuildStepUpdate: &pb.BuildStepUpdate{
		BuildId: id, StepName: name, State: state, ErrorMessage: message}}})
}

func (p *provider) log(id string, kind pb.LogEntryType, message string) {
	p.send(&pb.ProviderEvent{Payload: &pb.ProviderEvent_BuildLogEntry{BuildLogEntry: &pb.BuildLogEntry{
		BuildId: id, Type: kind, Message: message}}})
}

func (p *provider) startBuild(ctx context.Context, start *pb.StartBuild) {
	// Ends with the connection, because ctx does.
	ctx, cancel := context.WithCancel(ctx)
	p.cancels.Store(start.BuildId, cancel)
	p.send(&pb.ProviderEvent{Payload: &pb.ProviderEvent_StartBuildAck{StartBuildAck: &pb.StartBuildAck{
		BuildId: start.BuildId, Accepted: true}}})
	go func() {
		defer cancel()
		defer p.cancels.Delete(start.BuildId)
		err := p.build(ctx, start)
		if ctx.Err() != nil {
			log.Printf("build %s ended early", start.BuildId)
			return
		}
		finished := &pb.BuildFinished{BuildId: start.BuildId, Success: err == nil}
		if err != nil {
			finished.ErrorMessage = err.Error()
		}
		log.Printf("build %s finished: %v", start.BuildId, err)
		p.send(&pb.ProviderEvent{Payload: &pb.ProviderEvent_BuildFinished{BuildFinished: finished}})
	}()
}

func (p *provider) endBuild(id string) {
	if cancel, ok := p.cancels.Load(id); ok {
		cancel.(context.CancelFunc)()
	}
}

func run(address string) error {
	connection, err := grpc.NewClient(address, grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		return err
	}
	defer connection.Close()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	stream, err := pb.NewProviderControlClient(connection).Connect(ctx)
	if err != nil {
		return err
	}
	p := &provider{stream: stream, bridge: pb.NewGeneratorBridgeClient(connection)}
	p.send(&pb.ProviderEvent{Payload: &pb.ProviderEvent_Hello{Hello: &pb.ProviderHello{
		ProviderName: "go-hello", ProtocolVersion: "1.0"}}})
	for {
		command, err := stream.Recv()
		if err != nil {
			return err
		}
		switch c := command.Payload.(type) {
		case *pb.ServerCommand_Welcome:
			p.sessionID = c.Welcome.SessionId
			go p.heartbeat(ctx, time.Duration(c.Welcome.HeartbeatTimeoutSeconds/3*float64(time.Second)))
			p.send(&pb.ProviderEvent{Payload: &pb.ProviderEvent_RegisterTemplate{RegisterTemplate: &pb.RegisterTemplate{
				RequestId: "1", Label: label, Name: "Go hello world",
				Description: "Compiles a hello world that prints the options it was built with.",
				Version:     "0.1.0", CompatibleFrameworkVersion: ">=0.1.0a1", Authors: []string{"throwaway"},
				AgentType: "eula_multi", Options: options(),
				BuildSteps: []*pb.BuildStepSpec{
					{Name: "render", Description: "Write the source."},
					{Name: "compile", Description: "Run go build."},
					{Name: "upload", Description: "Upload the program."}}}}})
		case *pb.ServerCommand_RegistrationResult:
			if !c.RegistrationResult.Accepted {
				return fmt.Errorf("template refused: %s", c.RegistrationResult.ErrorMessage)
			}
			log.Printf("registered %s with %d options", label, len(options()))
		case *pb.ServerCommand_StartBuild:
			p.startBuild(ctx, c.StartBuild)
		case *pb.ServerCommand_StopBuild:
			p.send(&pb.ProviderEvent{Payload: &pb.ProviderEvent_StopBuildAck{StopBuildAck: &pb.StopBuildAck{
				BuildId: c.StopBuild.BuildId, Accepted: true}}})
			p.endBuild(c.StopBuild.BuildId)
		case *pb.ServerCommand_CancelBuild:
			p.endBuild(c.CancelBuild.BuildId)
		}
	}
}

func (p *provider) heartbeat(ctx context.Context, every time.Duration) {
	for {
		select {
		case <-ctx.Done():
			return
		case <-time.After(every):
			p.send(&pb.ProviderEvent{Payload: &pb.ProviderEvent_Heartbeat{Heartbeat: &pb.Heartbeat{}}})
		}
	}
}

func main() {
	address := flag.String("server", "127.0.0.1:50051", "address of the Consortium gRPC server")
	flag.Parse()
	for {
		log.Printf("disconnected: %v", run(*address))
		time.Sleep(time.Second)
	}
}

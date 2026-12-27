package core

import (
	"bytes"
	"compress/zlib"
	"context"
	"errors"
	"eula/capabilities"
	"eula/connection"
	"eula/info"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"testing"
)

type postedRecord struct {
	TaskID  string
	Success bool
	Message string
	Data    map[string]any
	Payload []byte
}

type mockAgentConn struct {
	registrations int
	incoming      []any
	posted        []postedRecord
}

func (m *mockAgentConn) RegisterWithListener(_ info.SystemInfo) (string, error) {
	m.registrations++
	return "agent-id", nil
}

func (m *mockAgentConn) nextItem() (any, error) {
	if len(m.incoming) == 0 {
		return nil, context.Canceled
	}
	item := m.incoming[0]
	m.incoming = m.incoming[1:]
	return item, nil
}

func (m *mockAgentConn) GetTaskLaunchMessageFromListener() (connection.TaskLaunchMessage, error) {
	for {
		item, err := m.nextItem()
		if err != nil {
			return connection.TaskLaunchMessage{}, err
		}
		switch v := item.(type) {
		case error:
			return connection.TaskLaunchMessage{}, v
		case connection.TaskLaunchMessage:
			return v, nil
		case connection.TaskInputMessage:
			continue
		}
	}
}

func (m *mockAgentConn) GetTaskInputMessageFromListener(expectedTaskID string) (connection.TaskInputMessage, error) {
	for {
		item, err := m.nextItem()
		if err != nil {
			return connection.TaskInputMessage{}, err
		}
		switch v := item.(type) {
		case error:
			return connection.TaskInputMessage{}, v
		case connection.TaskLaunchMessage:
			return connection.TaskInputMessage{}, &connection.TaskPreemptedError{Launch: v}
		case connection.TaskInputMessage:
			if expectedTaskID != "" && v.TaskID != expectedTaskID {
				continue
			}
			return v, nil
		}
	}
}

func (m *mockAgentConn) PostTaskMessageToListener(
	taskID string,
	success bool,
	message string,
	data map[string]any,
	payload []byte,
) error {
	m.posted = append(m.posted, postedRecord{
		TaskID:  taskID,
		Success: success,
		Message: message,
		Data:    data,
		Payload: payload,
	})
	return nil
}

func (m *mockAgentConn) SetSleepTiming(_, _ float64) {}

func (m *mockAgentConn) Sleep() {}

func TestAgentLoopRecoveryAndReRegistration(t *testing.T) {
	conn := &mockAgentConn{
		incoming: []any{
			// Transient network error must NOT trigger re-registration.
			&url.Error{Op: "Get", URL: "http://127.0.0.1/tasks", Err: errors.New("temporary glitch")},
			// Panicking capability posts failure and keeps current registration.
			connection.TaskLaunchMessage{TaskID: "t-panic", Command: "boom"},
			// HTTP 401 MUST trigger re-registration.
			&connection.HTTPError{StatusCode: http.StatusUnauthorized, Status: "401 Unauthorized"},
			// Disconnect capability MUST trigger re-registration.
			connection.TaskLaunchMessage{TaskID: "t-disc", Command: "disconnect", Arguments: map[string]any{"duration": 0.0}},
		},
	}

	dispatch := DefaultCapabilities()
	dispatch["boom"] = func(_ *capabilities.Context) error {
		panic("unexpected crash")
	}

	agent := NewAgentWithConnection(conn, dispatch)
	agent.RunContext(context.Background())

	// Initial registration + 401 re-register + disconnect re-register = 3.
	if conn.registrations != 3 {
		t.Fatalf("expected 3 registrations, got %d", conn.registrations)
	}
	if len(conn.posted) != 2 {
		t.Fatalf("expected 2 posted messages, got %+v", conn.posted)
	}
	if conn.posted[0].TaskID != "t-panic" || conn.posted[0].Success {
		t.Fatalf("expected failed post for panicking capability, got %+v", conn.posted[0])
	}
	if conn.posted[1].TaskID != "t-disc" || !conn.posted[1].Success {
		t.Fatalf("expected success post for disconnect, got %+v", conn.posted[1])
	}
}

func TestAgentLoopPreemptsUploadClosesFileAndRunsNextTask(t *testing.T) {
	tmp := t.TempDir()
	dest := filepath.Join(tmp, "partial.bin")

	var compressed bytes.Buffer
	zw := zlib.NewWriter(&compressed)
	_, _ = zw.Write([]byte("hello"))
	_ = zw.Close()

	conn := &mockAgentConn{
		incoming: []any{
			connection.TaskLaunchMessage{
				TaskID:  "t-upload",
				Command: "upload",
				Arguments: map[string]any{
					"destination": dest,
					"expand":      false,
					"overwrite":   true,
				},
			},
			connection.TaskInputMessage{
				TaskID: "t-upload",
				Data:   map[string]any{"type": "file", "path": "partial.bin"},
			},
			connection.TaskInputMessage{
				TaskID:  "t-upload",
				Data:    map[string]any{"type": "chunk"},
				Payload: compressed.Bytes(),
			},
			connection.TaskLaunchMessage{
				TaskID:  "t-pwd",
				Command: "pwd",
			},
		},
	}

	agent := NewAgentWithConnection(conn, DefaultCapabilities())
	agent.RunContext(context.Background())

	if conn.registrations != 1 {
		t.Fatalf("expected 1 registration without reconnect, got %d", conn.registrations)
	}

	foundPwd := false
	for _, p := range conn.posted {
		if p.TaskID == "t-pwd" && p.Success {
			foundPwd = true
		}
	}
	if !foundPwd {
		t.Fatalf("expected preempting pwd task to succeed, got %+v", conn.posted)
	}

	got, err := os.ReadFile(dest)
	if err != nil || string(got) != "hello" {
		t.Fatalf("expected partial upload data 'hello', got %q (%v)", string(got), err)
	}
	// Must succeed on Windows too, proving upload closed its file handle on preemption.
	if err := os.Remove(dest); err != nil {
		t.Fatalf("partial file still locked after preemption: %v", err)
	}
}

package connection

import (
	"encoding/json"
	"errors"
	"eula/info"
	"io"
	"mime"
	"mime/multipart"
	"net"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"sync"
	"testing"
)

func hostPort(t *testing.T, serverURL string) (string, int) {
	t.Helper()
	raw := strings.TrimPrefix(serverURL, "http://")
	host, portStr, err := net.SplitHostPort(raw)
	if err != nil {
		t.Fatalf("failed to parse server url %q: %v", serverURL, err)
	}
	port, err := strconv.Atoi(portStr)
	if err != nil {
		t.Fatalf("failed to parse port %q: %v", portStr, err)
	}
	return host, port
}

func TestConnectionRotatesPathsAndPreservesAgentCookie(t *testing.T) {
	var mu sync.Mutex
	seenPaths := map[string]int{}
	var seenCookies []string
	getCount := 0

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case http.MethodPost:
			w.Header().Set("Content-Type", "application/json")
			_ = json.NewEncoder(w).Encode(map[string]string{"agent_id": "real-agent-id"})
		case http.MethodGet:
			mu.Lock()
			seenPaths[r.URL.Path]++
			seenCookies = append(seenCookies, r.Header.Get("Cookie"))
			getCount++
			n := getCount
			mu.Unlock()

			if n < 12 {
				w.WriteHeader(http.StatusNoContent)
				return
			}
			w.Header().Set("Content-Type", "application/json")
			_ = json.NewEncoder(w).Encode(map[string]any{
				"task_id":   "t1",
				"command":   "pwd",
				"arguments": map[string]any{},
				"data":      map[string]any{},
			})
		}
	}))
	defer srv.Close()

	host, port := hostPort(t, srv.URL)
	conn := NewConnection(
		host,
		port,
		0,
		0,
		[]string{"/t1", "/t2", "/t3", "/t4"},
		[]string{"/results"},
		[]string{"/register"},
		map[string]string{"User-Agent": "test", "Cookie": "decoy-cookie"},
	)

	agentID, err := conn.RegisterWithListener(info.SystemInfo{AgentType: "eula_multi"})
	if err != nil {
		t.Fatalf("register failed: %v", err)
	}
	if agentID != "real-agent-id" {
		t.Fatalf("unexpected agent id: %q", agentID)
	}

	launch, err := conn.GetTaskLaunchMessageFromListener()
	if err != nil {
		t.Fatalf("get launch failed: %v", err)
	}
	if launch.Command != "pwd" {
		t.Fatalf("expected command pwd, got %q", launch.Command)
	}
	if len(seenPaths) < 2 {
		t.Fatalf("expected path rotation across multiple paths, got %v", seenPaths)
	}
	for _, cookie := range seenCookies {
		if cookie != "real-agent-id" {
			t.Fatalf("expected agent cookie to override decoy header, got %q", cookie)
		}
	}
}

func TestConnectionMultipartGetAndPostAndStrayPreemption(t *testing.T) {
	var mu sync.Mutex
	getStep := 0
	var postedJSON TaskOutputMessage
	var postedPayload []byte

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == "/register":
			w.Header().Set("Content-Type", "application/json")
			_ = json.NewEncoder(w).Encode(map[string]string{"agent_id": "agent-1"})
		case r.URL.Path == "/tasks":
			mu.Lock()
			step := getStep
			getStep++
			mu.Unlock()

			switch step {
			case 0:
				// Stray input for wrong task ID should be ignored by GetTaskInputMessageFromListener("t1").
				w.Header().Set("Content-Type", "application/json")
				_ = json.NewEncoder(w).Encode(map[string]any{
					"task_id": "other-task",
					"data":    map[string]any{"type": "chunk"},
				})
			case 1:
				// Valid multipart input for t1.
				mw := multipart.NewWriter(w)
				w.Header().Set("Content-Type", "multipart/mixed; boundary="+mw.Boundary())
				p1, _ := mw.CreateFormField("json")
				_, _ = p1.Write([]byte(`{"task_id":"t1","data":{"type":"chunk"}}`))
				p2, _ := mw.CreateFormField("payload")
				_, _ = p2.Write([]byte("hello-bytes"))
				_ = mw.Close()
			case 2:
				// Incoming launch message should trigger TaskPreemptedError.
				w.Header().Set("Content-Type", "application/json")
				_ = json.NewEncoder(w).Encode(map[string]any{
					"task_id":   "t2",
					"command":   "pwd",
					"arguments": map[string]any{},
					"data":      map[string]any{},
				})
			case 3:
				// Unauthorized should return HTTPError with 401.
				w.WriteHeader(http.StatusUnauthorized)
			}
		case r.URL.Path == "/results":
			mediaType, params, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
			if err != nil || !strings.HasPrefix(mediaType, "multipart/") {
				t.Errorf("expected multipart POST, got %q (%v)", r.Header.Get("Content-Type"), err)
				w.WriteHeader(http.StatusBadRequest)
				return
			}
			mr := multipart.NewReader(r.Body, params["boundary"])
			for {
				part, err := mr.NextPart()
				if errors.Is(err, io.EOF) {
					break
				}
				if err != nil {
					t.Errorf("multipart read error: %v", err)
					return
				}
				body, _ := io.ReadAll(part)
				switch part.FormName() {
				case "json":
					_ = json.Unmarshal(body, &postedJSON)
				case "payload":
					postedPayload = body
				}
			}
			w.WriteHeader(http.StatusOK)
		}
	}))
	defer srv.Close()

	host, port := hostPort(t, srv.URL)
	conn := NewConnection(host, port, 0, 0, []string{"/tasks"}, []string{"/results"}, []string{"/register"}, nil)
	if _, err := conn.RegisterWithListener(info.SystemInfo{AgentType: "eula_multi"}); err != nil {
		t.Fatalf("register failed: %v", err)
	}

	input, err := conn.GetTaskInputMessageFromListener("t1")
	if err != nil {
		t.Fatalf("expected input message, got error: %v", err)
	}
	if input.TaskID != "t1" || string(input.Payload) != "hello-bytes" {
		t.Fatalf("unexpected input message: %+v", input)
	}

	_, err = conn.GetTaskInputMessageFromListener("t1")
	var preempt *TaskPreemptedError
	if !errors.As(err, &preempt) {
		t.Fatalf("expected TaskPreemptedError, got %v", err)
	}
	if preempt.Launch.TaskID != "t2" || preempt.Launch.Command != "pwd" {
		t.Fatalf("unexpected preempt launch: %+v", preempt.Launch)
	}

	_, err = conn.GetTaskLaunchMessageFromListener()
	var httpErr *HTTPError
	if !errors.As(err, &httpErr) || httpErr.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected HTTP 401 error, got %v", err)
	}

	if err := conn.PostTaskMessageToListener("t1", true, "ok", map[string]any{"k": "v"}, []byte("bin")); err != nil {
		t.Fatalf("post multipart failed: %v", err)
	}
	if postedJSON.TaskID != "t1" || !postedJSON.Success || string(postedPayload) != "bin" {
		t.Fatalf("unexpected posted multipart: json=%+v payload=%q", postedJSON, string(postedPayload))
	}
}

func TestConnectionIPv6AndRejectsMultipartWithoutJSON(t *testing.T) {
	ln, err := net.Listen("tcp6", "[::1]:0")
	if err != nil {
		t.Skipf("IPv6 loopback unavailable: %v", err)
	}

	srv := &httptest.Server{
		Listener: ln,
		Config: &http.Server{
			Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method == http.MethodPost {
					w.Header().Set("Content-Type", "application/json")
					_ = json.NewEncoder(w).Encode(map[string]string{"agent_id": "ipv6-agent"})
					return
				}
				mw := multipart.NewWriter(w)
				w.Header().Set("Content-Type", "multipart/mixed; boundary="+mw.Boundary())
				p, _ := mw.CreateFormField("payload")
				_, _ = p.Write([]byte("rawbytes"))
				_ = mw.Close()
			}),
		},
	}
	srv.Start()
	defer srv.Close()

	_, port := hostPort(t, srv.URL)
	conn := NewConnection("::1", port, 0, 0, []string{"/tasks"}, []string{"/results"}, []string{"/register"}, nil)
	agentID, err := conn.RegisterWithListener(info.SystemInfo{AgentType: "eula_multi"})
	if err != nil || agentID != "ipv6-agent" {
		t.Fatalf("IPv6 register failed: id=%q err=%v", agentID, err)
	}

	if _, err := conn.GetTaskLaunchMessageFromListener(); err == nil || !strings.Contains(err.Error(), "json") {
		t.Fatalf("expected error mentioning missing json part, got %v", err)
	}
}

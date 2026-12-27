package capabilities

import (
	"bytes"
	"compress/zlib"
	"errors"
	"eula/connection"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

type postedMsg struct {
	TaskID  string
	Success bool
	Message string
	Data    map[string]any
	Payload []byte
}

type scriptedConn struct {
	inputs      []any
	posted      []postedMsg
	sleepTime   float64
	sleepJitter float64
	postHook    func(call int, msg postedMsg) error
}

func (s *scriptedConn) GetTaskInputMessageFromListener(expectedTaskID string) (connection.TaskInputMessage, error) {
	for len(s.inputs) > 0 {
		item := s.inputs[0]
		s.inputs = s.inputs[1:]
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
	return connection.TaskInputMessage{}, errors.New("no more scripted inputs")
}

func (s *scriptedConn) PostTaskMessageToListener(
	taskID string,
	success bool,
	message string,
	data map[string]any,
	payload []byte,
) error {
	if data == nil {
		data = map[string]any{}
	}
	var payloadCopy []byte
	if payload != nil {
		payloadCopy = append([]byte(nil), payload...)
	}
	msg := postedMsg{
		TaskID:  taskID,
		Success: success,
		Message: message,
		Data:    data,
		Payload: payloadCopy,
	}
	if s.postHook != nil {
		if err := s.postHook(len(s.posted)+1, msg); err != nil {
			return err
		}
	}
	s.posted = append(s.posted, msg)
	return nil
}

func (s *scriptedConn) SetSleepTiming(duration, jitter float64) {
	s.sleepTime = duration
	s.sleepJitter = jitter
}

func compressBytes(t *testing.T, data []byte) []byte {
	t.Helper()
	var buf bytes.Buffer
	zw := zlib.NewWriter(&buf)
	if _, err := zw.Write(data); err != nil {
		t.Fatalf("zlib write: %v", err)
	}
	if err := zw.Close(); err != nil {
		t.Fatalf("zlib close: %v", err)
	}
	return buf.Bytes()
}

func decompressBytes(t *testing.T, data []byte) []byte {
	t.Helper()
	zr, err := zlib.NewReader(bytes.NewReader(data))
	if err != nil {
		t.Fatalf("zlib reader: %v", err)
	}
	defer zr.Close()
	out, err := io.ReadAll(zr)
	if err != nil {
		t.Fatalf("zlib read: %v", err)
	}
	return out
}

func TestPwdCdLsCat(t *testing.T) {
	origWD, err := os.Getwd()
	if err != nil {
		t.Fatalf("getwd: %v", err)
	}
	defer func() { _ = os.Chdir(origWD) }()

	tmp := t.TempDir()
	utf8Text := "café — 日本語 — 🚀"
	filePath := filepath.Join(tmp, "unicode.txt")
	if err := os.WriteFile(filePath, []byte(utf8Text), 0o644); err != nil {
		t.Fatalf("write file: %v", err)
	}
	if err := os.Mkdir(filepath.Join(tmp, "sub"), 0o755); err != nil {
		t.Fatalf("mkdir: %v", err)
	}

	// Cd with environment variable expansion.
	t.Setenv("EULA_TEST_DIR", tmp)
	cdPath := "$EULA_TEST_DIR"
	if runtime.GOOS == "windows" {
		cdPath = "%EULA_TEST_DIR%"
	}
	conn := &scriptedConn{}
	if err := Cd(&Context{TaskID: "t-cd", Arguments: map[string]any{"path": cdPath, "expand": true}, Conn: conn}); err != nil {
		t.Fatalf("Cd returned error: %v", err)
	}
	if len(conn.posted) != 1 || !conn.posted[0].Success {
		t.Fatalf("expected Cd success, got %+v", conn.posted)
	}

	// Pwd reports current directory.
	conn = &scriptedConn{}
	if err := Pwd(&Context{TaskID: "t-pwd", Conn: conn}); err != nil {
		t.Fatalf("Pwd error: %v", err)
	}
	expectedReal, _ := filepath.EvalSymlinks(tmp)
	actualReal, _ := filepath.EvalSymlinks(conn.posted[0].Message)
	if !conn.posted[0].Success || !strings.EqualFold(expectedReal, actualReal) {
		t.Fatalf("expected Pwd %q, got %+v", expectedReal, conn.posted[0])
	}

	// Ls returns entries with RFC3339 mod_time.
	conn = &scriptedConn{}
	if err := Ls(&Context{TaskID: "t-ls", Arguments: map[string]any{"path": tmp, "expand": false}, Conn: conn}); err != nil {
		t.Fatalf("Ls error: %v", err)
	}
	if !conn.posted[0].Success {
		t.Fatalf("expected Ls success: %+v", conn.posted[0])
	}
	entries, ok := conn.posted[0].Data["entries"].([]DirEntry)
	if !ok || len(entries) != 2 {
		t.Fatalf("expected 2 DirEntries, got %#v", conn.posted[0].Data["entries"])
	}
	for _, entry := range entries {
		if _, err := time.Parse(time.RFC3339, entry.ModTime); err != nil {
			t.Fatalf("expected RFC3339 mod_time, got %q (%v)", entry.ModTime, err)
		}
	}

	// Cat reads UTF-8 and fails on invalid path or invalid UTF-8.
	conn = &scriptedConn{}
	if err := Cat(&Context{TaskID: "t-cat", Arguments: map[string]any{"path": filePath}, Conn: conn}); err != nil {
		t.Fatalf("Cat error: %v", err)
	}
	if !conn.posted[0].Success || conn.posted[0].Message != utf8Text {
		t.Fatalf("unexpected Cat output: %+v", conn.posted[0])
	}

	conn = &scriptedConn{}
	_ = Cat(&Context{TaskID: "t-cat-bad", Arguments: map[string]any{"path": filepath.Join(filePath, "child")}, Conn: conn})
	if conn.posted[0].Success {
		t.Fatalf("expected Cat failure traversing regular file")
	}

	badUTF8 := filepath.Join(tmp, "bad.bin")
	_ = os.WriteFile(badUTF8, []byte{0xff, 0xfe, 0xfd}, 0o644)
	conn = &scriptedConn{}
	_ = Cat(&Context{TaskID: "t-cat-bin", Arguments: map[string]any{"path": badUTF8}, Conn: conn})
	if conn.posted[0].Success {
		t.Fatalf("expected Cat failure on invalid UTF-8")
	}
}

func TestCpMvRmSafetyAndEdgeCases(t *testing.T) {
	tmp := t.TempDir()

	// Cp: overlapping directories must fail without data loss.
	parent := filepath.Join(tmp, "parent")
	child := filepath.Join(parent, "child")
	if err := os.MkdirAll(child, 0o755); err != nil {
		t.Fatalf("mkdir: %v", err)
	}
	important := filepath.Join(child, "data.txt")
	if err := os.WriteFile(important, []byte("keep me"), 0o644); err != nil {
		t.Fatalf("write: %v", err)
	}

	for _, tc := range []struct {
		name string
		src  string
		dst  string
	}{
		{"same", child, child},
		{"ancestor", child, parent},
		{"descendant", parent, filepath.Join(child, "sub")},
	} {
		conn := &scriptedConn{}
		_ = Cp(&Context{
			TaskID: "t-cp-" + tc.name,
			Arguments: map[string]any{
				"source":      tc.src,
				"destination": tc.dst,
				"recursive":   true,
				"overwrite":   true,
				"expand":      false,
			},
			Conn: conn,
		})
		if conn.posted[0].Success {
			t.Fatalf("cp %s should have failed", tc.name)
		}
		got, err := os.ReadFile(important)
		if err != nil || string(got) != "keep me" {
			t.Fatalf("cp %s damaged source data: %q (%v)", tc.name, string(got), err)
		}
	}

	// Cp: same file overwrite must fail without truncating.
	sameFile := filepath.Join(tmp, "same.txt")
	_ = os.WriteFile(sameFile, []byte("content"), 0o644)
	conn := &scriptedConn{}
	_ = Cp(&Context{
		TaskID:    "t-cp-samefile",
		Arguments: map[string]any{"source": sameFile, "destination": sameFile, "overwrite": true, "expand": false},
		Conn:      conn,
	})
	if conn.posted[0].Success {
		t.Fatalf("expected same-file cp to fail")
	}
	if got, _ := os.ReadFile(sameFile); string(got) != "content" {
		t.Fatalf("same-file cp truncated file: %q", string(got))
	}

	// Cp: recursive overwrite replaces an existing file.
	srcDir := filepath.Join(tmp, "srcdir")
	_ = os.MkdirAll(srcDir, 0o755)
	_ = os.WriteFile(filepath.Join(srcDir, "note.txt"), []byte("from dir"), 0o644)
	destFile := filepath.Join(tmp, "dest")
	_ = os.WriteFile(destFile, []byte("old"), 0o644)
	conn = &scriptedConn{}
	_ = Cp(&Context{
		TaskID: "t-cp-replace",
		Arguments: map[string]any{
			"source":      srcDir,
			"destination": destFile,
			"recursive":   true,
			"overwrite":   true,
			"expand":      false,
		},
		Conn: conn,
	})
	if !conn.posted[0].Success {
		t.Fatalf("expected recursive overwrite to succeed: %+v", conn.posted[0])
	}
	if got, _ := os.ReadFile(filepath.Join(destFile, "note.txt")); string(got) != "from dir" {
		t.Fatalf("unexpected copied content: %q", string(got))
	}

	// Mv: moves file into existing directory.
	mvSrc := filepath.Join(tmp, "move.txt")
	_ = os.WriteFile(mvSrc, []byte("moved"), 0o644)
	conn = &scriptedConn{}
	_ = Mv(&Context{
		TaskID:    "t-mv",
		Arguments: map[string]any{"source": mvSrc, "destination": destFile, "expand": false},
		Conn:      conn,
	})
	if !conn.posted[0].Success {
		t.Fatalf("expected Mv success: %+v", conn.posted[0])
	}
	if got, _ := os.ReadFile(filepath.Join(destFile, "move.txt")); string(got) != "moved" {
		t.Fatalf("moved file missing: %q", string(got))
	}

	// Rm: symlink/junction to directory must not touch target contents.
	for _, recursive := range []bool{false, true} {
		target := filepath.Join(tmp, "rm_target")
		_ = os.MkdirAll(target, 0o755)
		keep := filepath.Join(target, "keep.txt")
		_ = os.WriteFile(keep, []byte("intact"), 0o644)

		link := filepath.Join(tmp, "dir_link")
		if err := os.Symlink(target, link); err != nil {
			if runtime.GOOS != "windows" {
				t.Fatalf("symlink: %v", err)
			}
			out, jErr := exec.Command("cmd", "/c", "mklink", "/J", link, target).CombinedOutput()
			if jErr != nil {
				t.Fatalf("mklink /J failed: %v (%s)", jErr, string(out))
			}
		}

		conn = &scriptedConn{}
		_ = Rm(&Context{
			TaskID:    "t-rm-link",
			Arguments: map[string]any{"path": link, "recursive": recursive, "expand": false},
			Conn:      conn,
		})
		if !conn.posted[0].Success {
			t.Fatalf("Rm link (recursive=%v) failed: %+v", recursive, conn.posted[0])
		}
		if _, err := os.Lstat(link); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("link still exists after Rm")
		}
		if got, err := os.ReadFile(keep); err != nil || string(got) != "intact" {
			t.Fatalf("Rm damaged link target: %q (%v)", string(got), err)
		}
	}
}

func TestShellCapability(t *testing.T) {
	tmp := t.TempDir()
	sub := filepath.Join(tmp, "sub")
	_ = os.MkdirAll(sub, 0o755)

	beforeWD, _ := os.Getwd()
	command := `cd "` + sub + `" && echo ran_compound`
	if runtime.GOOS == "windows" {
		command = `cd "` + sub + `"; echo ran_compound`
	}

	conn := &scriptedConn{}
	if err := Shell(&Context{
		TaskID:    "t-shell",
		Arguments: map[string]any{"command": command, "timeout": 10, "blind": false},
		Conn:      conn,
	}); err != nil {
		t.Fatalf("Shell error: %v", err)
	}
	if !conn.posted[0].Success || !strings.Contains(conn.posted[0].Message, "ran_compound") {
		t.Fatalf("unexpected Shell output: %+v", conn.posted[0])
	}
	afterWD, _ := os.Getwd()
	if beforeWD != afterWD {
		t.Fatalf("Shell altered agent cwd: before=%q after=%q", beforeWD, afterWD)
	}

	// Passing a directory as shell binary must report failure.
	conn = &scriptedConn{}
	_ = Shell(&Context{
		TaskID:    "t-shell-dir",
		Arguments: map[string]any{"command": "echo hi", "timeout": 5, "blind": false, "shell": tmp},
		Conn:      conn,
	})
	if conn.posted[0].Success {
		t.Fatalf("expected failure when shell is a directory")
	}

	// Nonexistent shell binary must report failure.
	conn = &scriptedConn{}
	_ = Shell(&Context{
		TaskID:    "t-shell-missing",
		Arguments: map[string]any{"command": "echo hi", "timeout": 5, "blind": false, "shell": filepath.Join(tmp, "no_such_shell")},
		Conn:      conn,
	})
	if conn.posted[0].Success {
		t.Fatalf("expected failure when shell binary does not exist")
	}
}

func TestPsAndPkill(t *testing.T) {
	conn := &scriptedConn{}
	if err := Ps(&Context{TaskID: "t-ps", Conn: conn}); err != nil {
		t.Fatalf("Ps error: %v", err)
	}
	if !conn.posted[0].Success {
		t.Fatalf("Ps failed: %+v", conn.posted[0])
	}
	procs, ok := conn.posted[0].Data["processes"].([]ProcessInfo)
	if !ok || len(procs) == 0 {
		t.Fatalf("expected non-empty ProcessInfo slice, got %#v", conn.posted[0].Data["processes"])
	}

	selfPID := os.Getpid()
	foundSelf := false
	for i, p := range procs {
		if i > 0 && procs[i-1].PID > p.PID {
			t.Fatalf("processes not sorted by PID")
		}
		if p.PID == selfPID {
			foundSelf = true
		}
	}
	if !foundSelf {
		t.Fatalf("current process PID %d not found in Ps output", selfPID)
	}

	// Pkill validation error on invalid PID.
	conn = &scriptedConn{}
	_ = Pkill(&Context{TaskID: "t-pkill-bad", Arguments: map[string]any{"pids": []any{0}, "force": false}, Conn: conn})
	if conn.posted[0].Success {
		t.Fatalf("expected Pkill failure for non-positive PID")
	}

	// Spawn a real child sleeper and terminate it via Pkill.
	var cmd *exec.Cmd
	if runtime.GOOS == "windows" {
		cmd = exec.Command("powershell", "-NoProfile", "-Command", "Start-Sleep -Seconds 30")
	} else {
		cmd = exec.Command("sleep", "30")
	}
	if err := cmd.Start(); err != nil {
		t.Fatalf("failed to start sleeper process: %v", err)
	}
	defer func() {
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
	}()

	conn = &scriptedConn{}
	if err := Pkill(&Context{
		TaskID:    "t-pkill",
		Arguments: map[string]any{"pids": []any{float64(cmd.Process.Pid)}, "force": true},
		Conn:      conn,
	}); err != nil {
		t.Fatalf("Pkill error: %v", err)
	}
	if !conn.posted[0].Success {
		t.Fatalf("expected Pkill success, got %+v", conn.posted[0])
	}
	_ = cmd.Wait()
}

func TestLifecycleCapabilities(t *testing.T) {
	conn := &scriptedConn{}
	if err := Delay(&Context{
		TaskID:    "t-delay",
		Arguments: map[string]any{"duration": 2.5, "jitter": 0.25},
		Conn:      conn,
	}); err != nil {
		t.Fatalf("Delay error: %v", err)
	}
	if !conn.posted[0].Success || conn.sleepTime != 2.5 || conn.sleepJitter != 0.25 {
		t.Fatalf("unexpected Delay result: posted=%+v sleep=(%v,%v)", conn.posted, conn.sleepTime, conn.sleepJitter)
	}

	conn = &scriptedConn{}
	if err := Sleep(&Context{
		TaskID:    "t-sleep",
		Arguments: map[string]any{"duration": 0.0},
		Conn:      conn,
	}); err != nil {
		t.Fatalf("Sleep error: %v", err)
	}
	if !conn.posted[0].Success {
		t.Fatalf("expected Sleep success")
	}

	conn = &scriptedConn{}
	err := Disconnect(&Context{
		TaskID:    "t-disc",
		Arguments: map[string]any{"duration": 0.0},
		Conn:      conn,
	})
	if !errors.Is(err, ErrDisconnect) {
		t.Fatalf("expected ErrDisconnect, got %v", err)
	}
	if !conn.posted[0].Success {
		t.Fatalf("expected Disconnect post success")
	}
}

func TestPingCapability(t *testing.T) {
	// Happy path.
	conn := &scriptedConn{
		inputs: []any{
			connection.TaskInputMessage{TaskID: "t-ping", Data: map[string]any{"sequence": float64(0)}},
			connection.TaskInputMessage{TaskID: "t-ping", Data: map[string]any{"sequence": float64(1)}},
		},
	}
	if err := Ping(&Context{TaskID: "t-ping", Arguments: map[string]any{"iterations": 2}, Conn: conn}); err != nil {
		t.Fatalf("Ping error: %v", err)
	}
	if len(conn.posted) != 3 || conn.posted[1].Data["sequence"] != float64(0) || conn.posted[2].Data["sequence"] != float64(1) {
		t.Fatalf("unexpected Ping posts: %+v", conn.posted)
	}

	// Missing sequence reports failure.
	conn = &scriptedConn{
		inputs: []any{connection.TaskInputMessage{TaskID: "t-ping", Data: map[string]any{}}},
	}
	if err := Ping(&Context{TaskID: "t-ping", Arguments: map[string]any{"iterations": 1}, Conn: conn}); err != nil {
		t.Fatalf("Ping malformed error: %v", err)
	}
	if conn.posted[len(conn.posted)-1].Success {
		t.Fatalf("expected failure on missing sequence")
	}

	// HTTP 500 is skipped; HTTP 401 propagates.
	conn500 := &scriptedConn{
		inputs: []any{connection.TaskInputMessage{TaskID: "t-ping", Data: map[string]any{"sequence": 0}}},
		postHook: func(call int, _ postedMsg) error {
			if call == 2 {
				return &connection.HTTPError{StatusCode: http.StatusInternalServerError}
			}
			return nil
		},
	}
	if err := Ping(&Context{TaskID: "t-ping", Arguments: map[string]any{"iterations": 1}, Conn: conn500}); err != nil {
		t.Fatalf("expected HTTP 500 to be skipped, got %v", err)
	}

	conn401 := &scriptedConn{
		inputs: []any{connection.TaskInputMessage{TaskID: "t-ping", Data: map[string]any{"sequence": 0}}},
		postHook: func(call int, _ postedMsg) error {
			if call == 2 {
				return &connection.HTTPError{StatusCode: http.StatusUnauthorized}
			}
			return nil
		},
	}
	err := Ping(&Context{TaskID: "t-ping", Arguments: map[string]any{"iterations": 1}, Conn: conn401})
	var httpErr *connection.HTTPError
	if !errors.As(err, &httpErr) || httpErr.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected HTTP 401 to propagate, got %v", err)
	}
}

func TestDownloadCapabilityWindowedAckAndAbort(t *testing.T) {
	tmp := t.TempDir()
	src := filepath.Join(tmp, "payload.bin")
	if err := os.WriteFile(src, []byte("ABCDE"), 0o644); err != nil {
		t.Fatalf("write: %v", err)
	}

	args := map[string]any{
		"source":            src,
		"recursive":         false,
		"chunk_size":        1,
		"ignore_empty_dirs": false,
		"compression_level": 5,
		"expand":            false,
		"ack_window":        2,
	}

	// Full transfer consumes 2 ACKs for 5 chunks.
	okConn := &scriptedConn{
		inputs: []any{
			connection.TaskInputMessage{TaskID: "t-dl", Data: map[string]any{"type": "ack"}},
			connection.TaskInputMessage{TaskID: "t-dl", Data: map[string]any{"type": "ack"}},
		},
	}
	if err := Download(&Context{TaskID: "t-dl", Arguments: args, Conn: okConn}); err != nil {
		t.Fatalf("Download error: %v", err)
	}
	var rebuilt []byte
	chunkCount := 0
	for _, p := range okConn.posted {
		if p.Data["type"] == "chunk" {
			chunkCount++
			rebuilt = append(rebuilt, decompressBytes(t, p.Payload)...)
		}
	}
	if chunkCount != 5 || string(rebuilt) != "ABCDE" {
		t.Fatalf("unexpected download chunks=%d content=%q", chunkCount, string(rebuilt))
	}
	if okConn.posted[len(okConn.posted)-1].Data["type"] != "end_of_transfer" {
		t.Fatalf("expected end_of_transfer at end")
	}

	// Abort at first ACK window stops after 2 chunks without end_of_transfer.
	abortConn := &scriptedConn{
		inputs: []any{
			connection.TaskInputMessage{TaskID: "t-dl-abort", Data: map[string]any{"type": "abort"}},
		},
	}
	if err := Download(&Context{TaskID: "t-dl-abort", Arguments: args, Conn: abortConn}); err != nil {
		t.Fatalf("Download abort error: %v", err)
	}
	abortChunks := 0
	for _, p := range abortConn.posted {
		if p.Data["type"] == "chunk" {
			abortChunks++
		}
	}
	if abortChunks != 2 || abortConn.posted[len(abortConn.posted)-1].Data["type"] == "end_of_transfer" {
		t.Fatalf("unexpected abort behavior: chunks=%d last=%+v", abortChunks, abortConn.posted[len(abortConn.posted)-1])
	}
}

func TestUploadCapabilityWindowedAckAbortAndCorrupt(t *testing.T) {
	tmp := t.TempDir()
	dest := filepath.Join(tmp, "windowed.bin")

	inputs := []any{
		connection.TaskInputMessage{TaskID: "t-ul", Data: map[string]any{"type": "file", "path": "w.bin"}},
	}
	for _, b := range []byte("ABCDE") {
		inputs = append(inputs, connection.TaskInputMessage{
			TaskID:  "t-ul",
			Data:    map[string]any{"type": "chunk"},
			Payload: compressBytes(t, []byte{b}),
		})
	}
	inputs = append(inputs,
		connection.TaskInputMessage{TaskID: "t-ul", Data: map[string]any{"type": "end_of_file"}},
		connection.TaskInputMessage{TaskID: "t-ul", Data: map[string]any{"type": "end_of_transfer"}},
	)

	conn := &scriptedConn{inputs: inputs}
	if err := Upload(&Context{
		TaskID: "t-ul",
		Arguments: map[string]any{
			"destination": dest,
			"expand":      false,
			"overwrite":   true,
			"ack_window":  2,
		},
		Conn: conn,
	}); err != nil {
		t.Fatalf("Upload error: %v", err)
	}

	ackCount := 0
	for _, p := range conn.posted {
		if !p.Success {
			t.Fatalf("unexpected failed post: %+v", p)
		}
		if p.Data["type"] == "ack" {
			ackCount++
		}
	}
	if ackCount != 2 || len(conn.posted) != 4 {
		t.Fatalf("expected 2 ACKs and 4 total posts, got acks=%d posts=%d", ackCount, len(conn.posted))
	}
	if got, _ := os.ReadFile(dest); string(got) != "ABCDE" {
		t.Fatalf("unexpected uploaded content: %q", string(got))
	}

	// Corrupt zlib chunk closes file handle cleanly so it can be removed on Windows.
	corruptDest := filepath.Join(tmp, "corrupt.bin")
	corruptConn := &scriptedConn{
		inputs: []any{
			connection.TaskInputMessage{TaskID: "t-corrupt", Data: map[string]any{"type": "file", "path": "corrupt.bin"}},
			connection.TaskInputMessage{TaskID: "t-corrupt", Data: map[string]any{"type": "chunk"}, Payload: []byte("not-zlib")},
		},
	}
	if err := Upload(&Context{
		TaskID:    "t-corrupt",
		Arguments: map[string]any{"destination": corruptDest, "expand": false, "overwrite": true},
		Conn:      corruptConn,
	}); err != nil {
		t.Fatalf("Upload corrupt error: %v", err)
	}
	if corruptConn.posted[len(corruptConn.posted)-1].Success {
		t.Fatalf("expected failure on corrupt zlib chunk")
	}
	if err := os.Remove(corruptDest); err != nil {
		t.Fatalf("file handle was not closed on corrupt chunk: %v", err)
	}
}

package connection

import (
	"bufio"
	"crypto/rand"
	"crypto/sha1"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"errors"
	"eula/debug"
	"eula/info"
	"fmt"
	"io"
	mathrand "math/rand/v2"
	"net"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"time"
)

const (
	wsGUID                     = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
	maxWSMessageSize           = 101 * 1024 * 1024
	defaultWSWriteTimeout      = defaultHTTPTimeout
	defaultWSCloseWriteTimeout = 2 * time.Second
)

// ErrWSDisconnected indicates that the persistent WebSocket connection was
// closed or dropped and the agent should reconnect and re-register.
var ErrWSDisconnected = errors.New("websocket disconnected")

type wsIncomingMessage struct {
	opcode byte
	data   []byte
	err    error
}

// WSConnection is a minimal pure-stdlib RFC 6455 WebSocket client implementing
// the same agent connection contract as the HTTP polling Connection.
type WSConnection struct {
	remoteHost      string
	remotePort      int
	sleepTime       float64
	sleepTimeJitter float64
	wsURLPaths      []string
	extraHeaders    map[string]string

	mu       sync.Mutex
	conn     net.Conn
	reader   *bufio.Reader
	incoming chan wsIncomingMessage
	done     chan struct{}
	agentID  string
}

func NewWSConnection(
	remoteHost string,
	remotePort int,
	sleepTime float64,
	sleepTimeJitter float64,
	wsURLPaths []string,
	extraHeaders map[string]string,
) *WSConnection {
	if len(wsURLPaths) == 0 {
		wsURLPaths = []string{"/ws"}
	}
	return &WSConnection{
		remoteHost:      remoteHost,
		remotePort:      remotePort,
		sleepTime:       sleepTime,
		sleepTimeJitter: sleepTimeJitter,
		wsURLPaths:      wsURLPaths,
		extraHeaders:    extraHeaders,
	}
}

func (c *WSConnection) IsPush() bool {
	return true
}

func (c *WSConnection) SetSleepTiming(duration, jitter float64) {
	c.sleepTime = duration
	c.sleepTimeJitter = jitter
}

func (c *WSConnection) Sleep() {
	SleepRandom(c.sleepTime, c.sleepTimeJitter)
}

func (c *WSConnection) Close() error {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.closeLocked()
}

func (c *WSConnection) closeLocked() error {
	c.agentID = ""
	if c.done != nil {
		close(c.done)
		c.done = nil
	}
	c.incoming = nil
	if c.conn == nil {
		return nil
	}
	_ = c.writeFrameLocked(0x8, nil, defaultWSCloseWriteTimeout)
	err := c.conn.Close()
	c.conn = nil
	c.reader = nil
	return err
}

func (c *WSConnection) dropConnIfCurrent(conn net.Conn) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.conn != conn {
		return
	}
	c.agentID = ""
	if c.done != nil {
		close(c.done)
		c.done = nil
	}
	c.incoming = nil
	_ = c.conn.Close()
	c.conn = nil
	c.reader = nil
}

func (c *WSConnection) dialLocked() error {
	_ = c.closeLocked()

	host := strings.TrimPrefix(strings.TrimSuffix(c.remoteHost, "]"), "[")
	addr := net.JoinHostPort(host, strconv.Itoa(c.remotePort))
	conn, err := net.DialTimeout("tcp", addr, defaultHTTPTimeout)
	if err != nil {
		return err
	}

	wsPath := c.wsURLPaths[mathrand.IntN(len(c.wsURLPaths))]
	var keyBytes [16]byte
	if _, err := rand.Read(keyBytes[:]); err != nil {
		_ = conn.Close()
		return err
	}
	wsKey := base64.StdEncoding.EncodeToString(keyBytes[:])

	var reqBuf strings.Builder
	fmt.Fprintf(&reqBuf, "GET %s HTTP/1.1\r\n", wsPath)
	fmt.Fprintf(&reqBuf, "Host: %s\r\n", addr)
	reqBuf.WriteString("Upgrade: websocket\r\n")
	reqBuf.WriteString("Connection: Upgrade\r\n")
	fmt.Fprintf(&reqBuf, "Sec-WebSocket-Key: %s\r\n", wsKey)
	reqBuf.WriteString("Sec-WebSocket-Version: 13\r\n")
	for k, v := range c.extraHeaders {
		switch strings.ToLower(k) {
		case "host", "upgrade", "connection", "sec-websocket-key", "sec-websocket-version":
			continue
		}
		fmt.Fprintf(&reqBuf, "%s: %s\r\n", k, v)
	}
	reqBuf.WriteString("\r\n")

	_ = conn.SetDeadline(time.Now().Add(defaultHTTPTimeout))
	if _, err := io.WriteString(conn, reqBuf.String()); err != nil {
		_ = conn.Close()
		return err
	}

	br := bufio.NewReaderSize(conn, 8192)
	resp, err := http.ReadResponse(br, &http.Request{Method: http.MethodGet})
	if err != nil {
		_ = conn.Close()
		return err
	}
	_ = conn.SetDeadline(time.Time{})

	if resp.StatusCode != http.StatusSwitchingProtocols {
		_ = conn.Close()
		return &HTTPError{
			StatusCode: resp.StatusCode,
			Status:     resp.Status,
			URL:        "ws://" + addr + wsPath,
		}
	}

	sum := sha1.Sum([]byte(wsKey + wsGUID))
	expectedAccept := base64.StdEncoding.EncodeToString(sum[:])
	if resp.Header.Get("Sec-WebSocket-Accept") != expectedAccept {
		_ = conn.Close()
		return errors.New("invalid Sec-WebSocket-Accept from listener")
	}

	c.conn = conn
	c.reader = br
	return nil
}

func (c *WSConnection) writeFrameLocked(opcode byte, payload []byte, timeout time.Duration) error {
	if c.conn == nil {
		return ErrWSDisconnected
	}
	var header [14]byte
	header[0] = 0x80 | (opcode & 0x0F)
	n := len(payload)
	headerLen := 2
	switch {
	case n < 126:
		header[1] = 0x80 | byte(n)
	case n < 65536:
		header[1] = 0x80 | 126
		binary.BigEndian.PutUint16(header[2:4], uint16(n))
		headerLen = 4
	default:
		header[1] = 0x80 | 127
		binary.BigEndian.PutUint64(header[2:10], uint64(n))
		headerLen = 10
	}

	var mask [4]byte
	if _, err := rand.Read(mask[:]); err != nil {
		return err
	}
	copy(header[headerLen:headerLen+4], mask[:])
	headerLen += 4

	frame := make([]byte, headerLen+n)
	copy(frame[:headerLen], header[:headerLen])
	for i := 0; i < n; i++ {
		frame[headerLen+i] = payload[i] ^ mask[i&3]
	}

	_ = c.conn.SetWriteDeadline(time.Now().Add(timeout))
	if _, err := c.conn.Write(frame); err != nil {
		return fmt.Errorf("%w: %v", ErrWSDisconnected, err)
	}
	return nil
}

func (c *WSConnection) readMessageFrom(conn net.Conn, reader *bufio.Reader) (byte, []byte, error) {
	if reader == nil {
		return 0, nil, ErrWSDisconnected
	}

	var msgOpcode byte
	var fragments []byte

	for {
		var hdr [2]byte
		if _, err := io.ReadFull(reader, hdr[:]); err != nil {
			return 0, nil, fmt.Errorf("%w: %v", ErrWSDisconnected, err)
		}

		fin := hdr[0]&0x80 != 0
		opcode := hdr[0] & 0x0F
		masked := hdr[1]&0x80 != 0
		length := uint64(hdr[1] & 0x7F)

		switch length {
		case 126:
			var ext [2]byte
			if _, err := io.ReadFull(reader, ext[:]); err != nil {
				return 0, nil, fmt.Errorf("%w: %v", ErrWSDisconnected, err)
			}
			length = uint64(binary.BigEndian.Uint16(ext[:]))
		case 127:
			var ext [8]byte
			if _, err := io.ReadFull(reader, ext[:]); err != nil {
				return 0, nil, fmt.Errorf("%w: %v", ErrWSDisconnected, err)
			}
			length = binary.BigEndian.Uint64(ext[:])
		}

		if length > maxWSMessageSize {
			return 0, nil, fmt.Errorf("%w: frame length %d exceeds maximum", ErrWSDisconnected, length)
		}
		if opcode == 0x0 && uint64(len(fragments))+length > maxWSMessageSize {
			return 0, nil, fmt.Errorf("%w: fragmented message size exceeds maximum", ErrWSDisconnected)
		}

		var mask [4]byte
		if masked {
			if _, err := io.ReadFull(reader, mask[:]); err != nil {
				return 0, nil, fmt.Errorf("%w: %v", ErrWSDisconnected, err)
			}
		}

		payload := make([]byte, int(length))
		if length > 0 {
			if _, err := io.ReadFull(reader, payload); err != nil {
				return 0, nil, fmt.Errorf("%w: %v", ErrWSDisconnected, err)
			}
			if masked {
				for i := range payload {
					payload[i] ^= mask[i&3]
				}
			}
		}

		switch opcode {
		case 0x9: // Ping
			c.mu.Lock()
			var pongErr error
			if c.conn == conn {
				pongErr = c.writeFrameLocked(0xA, payload, defaultWSWriteTimeout)
			}
			c.mu.Unlock()
			if pongErr != nil {
				return 0, nil, pongErr
			}
			continue
		case 0xA: // Pong
			continue
		case 0x8: // Close
			return 0, nil, ErrWSDisconnected
		case 0x0: // Continuation
			fragments = append(fragments, payload...)
		default:
			msgOpcode = opcode
			fragments = payload
		}

		if fin {
			return msgOpcode, fragments, nil
		}
	}
}

func (c *WSConnection) readLoop(
	conn net.Conn,
	reader *bufio.Reader,
	incoming chan wsIncomingMessage,
	done chan struct{},
) {
	defer close(incoming)
	for {
		opcode, data, err := c.readMessageFrom(conn, reader)
		if err != nil {
			c.dropConnIfCurrent(conn)
			select {
			case incoming <- wsIncomingMessage{err: err}:
			case <-done:
			}
			return
		}
		select {
		case incoming <- wsIncomingMessage{opcode: opcode, data: data}:
		case <-done:
			return
		}
	}
}

func (c *WSConnection) RegisterWithListener(agentData info.SystemInfo) (string, error) {
	jsonData, err := json.Marshal(agentData)
	if err != nil {
		return "", err
	}

	c.mu.Lock()
	if err := c.dialLocked(); err != nil {
		c.mu.Unlock()
		return "", err
	}
	if err := c.writeFrameLocked(0x1, jsonData, defaultWSWriteTimeout); err != nil {
		_ = c.closeLocked()
		c.mu.Unlock()
		return "", err
	}
	conn := c.conn
	reader := c.reader
	c.mu.Unlock()

	_ = conn.SetReadDeadline(time.Now().Add(defaultHTTPTimeout))
	opcode, respBytes, err := c.readMessageFrom(conn, reader)
	_ = conn.SetReadDeadline(time.Time{})
	if err != nil {
		c.dropConnIfCurrent(conn)
		return "", err
	}
	if opcode != 0x1 {
		c.dropConnIfCurrent(conn)
		return "", errors.New("unexpected non-text registration response")
	}

	var regResp registrationResponse
	if err := json.Unmarshal(respBytes, &regResp); err != nil {
		c.dropConnIfCurrent(conn)
		return "", err
	}

	incoming := make(chan wsIncomingMessage, 64)
	done := make(chan struct{})
	c.mu.Lock()
	if c.conn != conn {
		c.mu.Unlock()
		close(done)
		return "", ErrWSDisconnected
	}
	c.agentID = regResp.AgentID
	c.incoming = incoming
	c.done = done
	c.mu.Unlock()

	go c.readLoop(conn, reader, incoming, done)
	return regResp.AgentID, nil
}

func parseWSTaskMessage(opcode byte, frame []byte) (any, error) {
	var rawJSON []byte
	var payload []byte

	switch opcode {
	case 0x1:
		rawJSON = frame
	case 0x2:
		if len(frame) < 4 {
			return nil, errors.New("binary websocket frame missing JSON length prefix")
		}
		rawJSONLen := binary.BigEndian.Uint32(frame[:4])
		if uint64(rawJSONLen) > uint64(len(frame)-4) {
			return nil, errors.New("binary websocket frame JSON length exceeds frame size")
		}
		jsonLen := int(rawJSONLen)
		rawJSON = frame[4 : 4+jsonLen]
		payload = frame[4+jsonLen:]
	default:
		return nil, fmt.Errorf("unexpected websocket opcode: %d", opcode)
	}

	var rawMap map[string]json.RawMessage
	if err := json.Unmarshal(rawJSON, &rawMap); err != nil {
		return nil, err
	}

	debug.LogDebug("WS RECV %s", string(rawJSON))

	_, hasCommand := rawMap["command"]
	_, hasArguments := rawMap["arguments"]
	if hasCommand && hasArguments {
		var launch TaskLaunchMessage
		if err := json.Unmarshal(rawJSON, &launch); err != nil {
			return nil, err
		}
		if launch.Arguments == nil {
			launch.Arguments = map[string]any{}
		}
		if launch.Data == nil {
			launch.Data = map[string]any{}
		}
		launch.Payload = payload
		return launch, nil
	}

	var input TaskInputMessage
	if err := json.Unmarshal(rawJSON, &input); err != nil {
		return nil, err
	}
	if input.Data == nil {
		input.Data = map[string]any{}
	}
	input.Payload = payload
	return input, nil
}

func (c *WSConnection) getTaskMessageFromListener() (any, error) {
	c.mu.Lock()
	incoming := c.incoming
	c.mu.Unlock()
	if incoming == nil {
		return nil, ErrWSDisconnected
	}
	msg, ok := <-incoming
	if !ok {
		return nil, ErrWSDisconnected
	}
	if msg.err != nil {
		return nil, msg.err
	}
	return parseWSTaskMessage(msg.opcode, msg.data)
}

func (c *WSConnection) GetTaskLaunchMessageFromListener() (TaskLaunchMessage, error) {
	for {
		msg, err := c.getTaskMessageFromListener()
		if err != nil {
			return TaskLaunchMessage{}, err
		}
		if launch, ok := msg.(TaskLaunchMessage); ok {
			return launch, nil
		}
		if input, ok := msg.(TaskInputMessage); ok {
			debug.LogDebug("ignoring stray TaskInputMessage for task %s while waiting for launch", input.TaskID)
		}
	}
}

func (c *WSConnection) GetTaskInputMessageFromListener(expectedTaskID string) (TaskInputMessage, error) {
	for {
		msg, err := c.getTaskMessageFromListener()
		if err != nil {
			return TaskInputMessage{}, err
		}
		if launch, ok := msg.(TaskLaunchMessage); ok {
			return TaskInputMessage{}, &TaskPreemptedError{Launch: launch}
		}
		input, ok := msg.(TaskInputMessage)
		if !ok {
			continue
		}
		if expectedTaskID != "" && input.TaskID != expectedTaskID {
			debug.LogDebug("ignoring stray TaskInputMessage for task %s while running %s", input.TaskID, expectedTaskID)
			continue
		}
		return input, nil
	}
}

func (c *WSConnection) PostTaskMessageToListener(
	taskID string,
	success bool,
	message string,
	data map[string]any,
	payload []byte,
) error {
	if data == nil {
		data = map[string]any{}
	}
	outMsg := TaskOutputMessage{
		TaskID:  taskID,
		Success: success,
		Message: message,
		Data:    data,
	}
	jsonBytes, err := json.Marshal(outMsg)
	if err != nil {
		return err
	}

	c.mu.Lock()
	defer c.mu.Unlock()
	if c.agentID == "" || c.conn == nil {
		return ErrWSDisconnected
	}

	if payload == nil {
		if err := c.writeFrameLocked(0x1, jsonBytes, defaultWSWriteTimeout); err != nil {
			return err
		}
	} else {
		frame := make([]byte, 4+len(jsonBytes)+len(payload))
		binary.BigEndian.PutUint32(frame[:4], uint32(len(jsonBytes)))
		copy(frame[4:4+len(jsonBytes)], jsonBytes)
		copy(frame[4+len(jsonBytes):], payload)
		if err := c.writeFrameLocked(0x2, frame, defaultWSWriteTimeout); err != nil {
			return err
		}
	}

	debug.LogDebug("WS SEND %s %d payload byte(s)", string(jsonBytes), len(payload))
	return nil
}

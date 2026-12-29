package capabilities

import (
	"errors"
	"eula/connection"
	"fmt"
	"math"
)

// ErrDisconnect is returned by Disconnect to instruct the agent loop to break
// out of the active session and re-register with the listener.
var ErrDisconnect = errors.New("agent disconnect requested")

// Connection is the subset of listener connection operations needed by capabilities.
type Connection interface {
	GetTaskInputMessageFromListener(expectedTaskID string) (connection.TaskInputMessage, error)
	PostTaskMessageToListener(taskID string, success bool, message string, data map[string]any, payload []byte) error
	SetSleepTiming(duration, jitter float64)
}

// Context carries the decoded task launch fields and listener connection for a capability call.
type Context struct {
	TaskID    string
	Command   string
	Arguments map[string]any
	Data      map[string]any
	Payload   []byte
	Conn      Connection
}

// HandlerFunc is the uniform signature implemented by every separated capability function.
type HandlerFunc func(ctx *Context) error

func NewContext(launch connection.TaskLaunchMessage, conn Connection) *Context {
	args := launch.Arguments
	if args == nil {
		args = map[string]any{}
	}
	data := launch.Data
	if data == nil {
		data = map[string]any{}
	}
	return &Context{
		TaskID:    launch.TaskID,
		Command:   launch.Command,
		Arguments: args,
		Data:      data,
		Payload:   launch.Payload,
		Conn:      conn,
	}
}

func (c *Context) PostSuccess(message string, data map[string]any, payload []byte) error {
	return c.Conn.PostTaskMessageToListener(c.TaskID, true, message, data, payload)
}

func (c *Context) PostFailure(message string, data map[string]any) error {
	return c.Conn.PostTaskMessageToListener(c.TaskID, false, message, data, nil)
}

func (c *Context) stringArg(name string, defaultVal string) (string, error) {
	raw, exists := c.Arguments[name]
	if !exists || raw == nil {
		return defaultVal, nil
	}
	val, ok := raw.(string)
	if !ok {
		return "", fmt.Errorf("argument %q must be a string", name)
	}
	return val, nil
}

func (c *Context) requiredStringArg(name string) (string, error) {
	raw, exists := c.Arguments[name]
	if !exists || raw == nil {
		return "", fmt.Errorf("missing required argument %q", name)
	}
	val, ok := raw.(string)
	if !ok {
		return "", fmt.Errorf("argument %q must be a string", name)
	}
	return val, nil
}

func (c *Context) boolArg(name string, defaultVal bool) (bool, error) {
	raw, exists := c.Arguments[name]
	if !exists || raw == nil {
		return defaultVal, nil
	}
	val, ok := raw.(bool)
	if !ok {
		return false, fmt.Errorf("argument %q must be a boolean", name)
	}
	return val, nil
}

func (c *Context) floatArg(name string, defaultVal float64) (float64, error) {
	raw, exists := c.Arguments[name]
	if !exists || raw == nil {
		return defaultVal, nil
	}
	switch v := raw.(type) {
	case float64:
		return v, nil
	case float32:
		return float64(v), nil
	case int:
		return float64(v), nil
	case int64:
		return float64(v), nil
	default:
		return 0, fmt.Errorf("argument %q must be a number", name)
	}
}

func (c *Context) intArg(name string, defaultVal int) (int, error) {
	raw, exists := c.Arguments[name]
	if !exists || raw == nil {
		return defaultVal, nil
	}
	return toInt(raw, name)
}

func toInt(raw any, name string) (int, error) {
	switch v := raw.(type) {
	case int:
		return v, nil
	case int64:
		return int(v), nil
	case int32:
		return int(v), nil
	case float64:
		if math.Trunc(v) != v || math.IsNaN(v) || math.IsInf(v, 0) {
			return 0, fmt.Errorf("argument %q must be an integer", name)
		}
		return int(v), nil
	default:
		return 0, fmt.Errorf("argument %q must be an integer", name)
	}
}

func (c *Context) optionalStringArg(name string) (*string, error) {
	raw, exists := c.Arguments[name]
	if !exists || raw == nil {
		return nil, nil
	}
	val, ok := raw.(string)
	if !ok {
		return nil, fmt.Errorf("argument %q must be a string", name)
	}
	return &val, nil
}

func (c *Context) optionalIntArg(name string) (*int, error) {
	raw, exists := c.Arguments[name]
	if !exists || raw == nil {
		return nil, nil
	}
	val, err := toInt(raw, name)
	if err != nil {
		return nil, err
	}
	return &val, nil
}

func (c *Context) stringSliceArg(name string, defaultVal []string) ([]string, error) {
	raw, exists := c.Arguments[name]
	if !exists || raw == nil {
		return append([]string(nil), defaultVal...), nil
	}
	switch v := raw.(type) {
	case []string:
		return append([]string(nil), v...), nil
	case []any:
		out := make([]string, 0, len(v))
		for _, item := range v {
			s, ok := item.(string)
			if !ok {
				return nil, fmt.Errorf("argument %q must be a list of strings", name)
			}
			out = append(out, s)
		}
		return out, nil
	default:
		return nil, fmt.Errorf("argument %q must be a list of strings", name)
	}
}

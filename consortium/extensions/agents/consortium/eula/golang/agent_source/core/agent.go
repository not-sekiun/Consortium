package core

import (
	"context"
	"errors"
	"eula/capabilities"
	"eula/config"
	"eula/connection"
	"eula/debug"
	"eula/info"
	"fmt"
	"net"
	"net/http"
	"net/url"
	"sort"
)

type AgentConnection interface {
	capabilities.Connection
	RegisterWithListener(agentData info.SystemInfo) (string, error)
	GetTaskLaunchMessageFromListener() (connection.TaskLaunchMessage, error)
	Sleep()
}

type Agent struct {
	conn               AgentConnection
	capabilityDispatch map[string]capabilities.HandlerFunc
}

func DefaultCapabilities() map[string]capabilities.HandlerFunc {
	return capabilities.Registered()
}

func NewAgent() *Agent {
	cfg, err := config.Resolve()
	if err != nil {
		debug.LogErr(err)
	}

	var conn AgentConnection
	if cfg.Transport == "ws" {
		conn = connection.NewWSConnection(
			cfg.RemoteHost,
			cfg.RemotePort,
			cfg.SleepTime,
			cfg.SleepTimeJitter,
			cfg.WsUrlPaths,
			cfg.ExtraHeaders,
		)
	} else {
		conn = connection.NewConnection(
			cfg.RemoteHost,
			cfg.RemotePort,
			cfg.SleepTime,
			cfg.SleepTimeJitter,
			cfg.TasksUrlPaths,
			cfg.ResultsUrlPaths,
			cfg.RegistrationUrlPaths,
			cfg.ExtraHeaders,
		)
	}

	return NewAgentWithConnection(conn, DefaultCapabilities())
}

func NewAgentWithConnection(conn AgentConnection, dispatch map[string]capabilities.HandlerFunc) *Agent {
	return &Agent{
		conn:               conn,
		capabilityDispatch: dispatch,
	}
}

func (a *Agent) Run() {
	a.RunContext(context.Background())
}

func (a *Agent) closeConnection() {
	if closer, ok := a.conn.(interface{ Close() error }); ok {
		_ = closer.Close()
	}
}

func (a *Agent) isPushConnection() bool {
	if pusher, ok := a.conn.(interface{ IsPush() bool }); ok {
		return pusher.IsPush()
	}
	return false
}

func (a *Agent) RunContext(runCtx context.Context) {
	agentData := info.GetSystemInfo()
	supported := make([]string, 0, len(a.capabilityDispatch))
	for name := range a.capabilityDispatch {
		supported = append(supported, name)
	}
	sort.Strings(supported)
	agentData.SupportedCapabilities = supported

	for runCtx.Err() == nil {
		for runCtx.Err() == nil {
			if _, err := a.conn.RegisterWithListener(agentData); err != nil {
				if errors.Is(err, context.Canceled) {
					return
				}
				debug.LogErr(err)
				a.conn.Sleep()
				continue
			}
			break
		}

		var pendingLaunch *connection.TaskLaunchMessage
		for runCtx.Err() == nil {
			var launch connection.TaskLaunchMessage
			if pendingLaunch != nil {
				launch = *pendingLaunch
				pendingLaunch = nil
			} else {
				var err error
				launch, err = a.conn.GetTaskLaunchMessageFromListener()
				if err != nil {
					if errors.Is(err, context.Canceled) {
						return
					}
					if isUnauthorized(err) || errors.Is(err, connection.ErrWSDisconnected) {
						a.closeConnection()
						if errors.Is(err, connection.ErrWSDisconnected) {
							a.conn.Sleep()
						}
						break
					}
					debug.LogErr(err)
					a.conn.Sleep()
					continue
				}
			}

			capCtx := capabilities.NewContext(launch, a.conn)
			err := a.dispatch(capCtx)
			if err != nil {
				if errors.Is(err, context.Canceled) {
					return
				}
				var preemptErr *connection.TaskPreemptedError
				if errors.As(err, &preemptErr) {
					debug.LogDebug("task %s preempted by incoming launch %s", capCtx.TaskID, preemptErr.Launch.TaskID)
					next := preemptErr.Launch
					pendingLaunch = &next
					continue
				}
				if errors.Is(err, capabilities.ErrDisconnect) {
					a.closeConnection()
					break
				}
				if isUnauthorized(err) || errors.Is(err, connection.ErrWSDisconnected) {
					a.closeConnection()
					if errors.Is(err, connection.ErrWSDisconnected) {
						a.conn.Sleep()
					}
					break
				}
				if isTransportError(err) {
					debug.LogErr(err)
				} else {
					debug.LogErr(err)
					postErr := capCtx.PostFailure(
						fmt.Sprintf("Failed to run command '%s'. %v", launch.Command, err),
						map[string]any{
							"type":    fmt.Sprintf("%T", err),
							"message": err.Error(),
						},
					)
					if postErr != nil {
						if isUnauthorized(postErr) || errors.Is(postErr, connection.ErrWSDisconnected) {
							a.closeConnection()
							break
						}
						debug.LogErr(postErr)
					}
				}
			}

			if !a.isPushConnection() {
				a.conn.Sleep()
			}
		}
	}
}

func (a *Agent) dispatch(capCtx *capabilities.Context) (retErr error) {
	fn, ok := a.capabilityDispatch[capCtx.Command]
	if !ok {
		return fmt.Errorf("unknown command %q", capCtx.Command)
	}

	defer func() {
		if r := recover(); r != nil {
			if err, ok := r.(error); ok {
				retErr = fmt.Errorf("panic: %w", err)
			} else {
				retErr = fmt.Errorf("panic: %v", r)
			}
		}
	}()

	return fn(capCtx)
}

func isUnauthorized(err error) bool {
	var httpErr *connection.HTTPError
	return errors.As(err, &httpErr) && httpErr.StatusCode == http.StatusUnauthorized
}

func isTransportError(err error) bool {
	var httpErr *connection.HTTPError
	if errors.As(err, &httpErr) {
		return true
	}
	var urlErr *url.Error
	if errors.As(err, &urlErr) {
		return true
	}
	var netErr net.Error
	return errors.As(err, &netErr)
}

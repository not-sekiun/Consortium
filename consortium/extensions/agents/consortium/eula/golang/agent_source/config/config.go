package config

import (
	"encoding/base64"
	"encoding/json"
	"fmt"
	"strconv"
	"strings"
)

const (
	defaultTransport       = "http"
	defaultRemoteHost      = "127.0.0.1"
	defaultRemotePort      = 1337
	defaultSleepTime       = 1.0
	defaultSleepTimeJitter = 0.5
	defaultAgentType       = "eula_multi"
	defaultUserAgent       = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:146.0)"
)

// Build-time overrides injected via -ldflags "-X eula/config.<Var>=...".
// BuildConfigBase64 carries a base64url-encoded (unpadded) JSON object with
// all generator options so arbitrary values pass through go/garble -ldflags
// without quoting hazards. Individual string vars remain supported for direct
// manual builds.
var (
	Transport                = defaultTransport
	RemoteHost               = defaultRemoteHost
	RemotePort               = "1337"
	SleepTime                = "1.0"
	SleepTimeJitter          = "0.5"
	AgentType                = defaultAgentType
	TasksUrlPathsJson        = ""
	ResultsUrlPathsJson      = ""
	RegistrationUrlPathsJson = ""
	WsUrlPathsJson           = ""
	ExtraHeadersJson         = ""
	BuildConfigBase64        = ""
)

// Resolved holds the parsed runtime configuration for an agent instance.
type Resolved struct {
	Transport            string
	RemoteHost           string
	RemotePort           int
	SleepTime            float64
	SleepTimeJitter      float64
	AgentType            string
	TasksUrlPaths        []string
	ResultsUrlPaths      []string
	RegistrationUrlPaths []string
	WsUrlPaths           []string
	ExtraHeaders         map[string]string
}

type buildConfigPayload struct {
	Transport            *string           `json:"transport"`
	RemoteHost           *string           `json:"remote_host"`
	RemotePort           *int              `json:"remote_port"`
	SleepTime            *float64          `json:"sleep_time"`
	SleepTimeJitter      *float64          `json:"sleep_time_jitter"`
	AgentType            *string           `json:"agent_type"`
	TasksUrlPaths        []string          `json:"tasks_url_paths"`
	ResultsUrlPaths      []string          `json:"results_url_paths"`
	RegistrationUrlPaths []string          `json:"registration_url_paths"`
	WsUrlPaths           []string          `json:"ws_url_paths"`
	ExtraHeaders         map[string]string `json:"extra_headers"`
}

func decodeBase64Config(encoded string) ([]byte, error) {
	trimmed := strings.TrimSpace(encoded)
	for _, enc := range []*base64.Encoding{
		base64.RawURLEncoding,
		base64.URLEncoding,
		base64.RawStdEncoding,
		base64.StdEncoding,
	} {
		if raw, err := enc.DecodeString(trimmed); err == nil {
			return raw, nil
		}
	}
	return nil, fmt.Errorf("failed to base64-decode BuildConfigBase64")
}

// Resolve builds the effective runtime configuration from the build-time vars
// and optional BuildConfigBase64 JSON payload.
func Resolve() (Resolved, error) {
	cfg := Resolved{
		Transport:            defaultTransport,
		RemoteHost:           defaultRemoteHost,
		RemotePort:           defaultRemotePort,
		SleepTime:            defaultSleepTime,
		SleepTimeJitter:      defaultSleepTimeJitter,
		AgentType:            defaultAgentType,
		TasksUrlPaths:        []string{"/tasks"},
		ResultsUrlPaths:      []string{"/results"},
		RegistrationUrlPaths: []string{"/register"},
		WsUrlPaths:           []string{"/ws"},
		ExtraHeaders: map[string]string{
			"User-Agent": defaultUserAgent,
		},
	}

	var firstErr error
	recordErr := func(err error) {
		if err != nil && firstErr == nil {
			firstErr = err
		}
	}

	if Transport != "" {
		cfg.Transport = Transport
	}
	if RemoteHost != "" {
		cfg.RemoteHost = RemoteHost
	}
	if RemotePort != "" {
		if port, err := strconv.Atoi(RemotePort); err != nil {
			recordErr(fmt.Errorf("invalid RemotePort %q: %w", RemotePort, err))
		} else {
			cfg.RemotePort = port
		}
	}
	if SleepTime != "" {
		if sleepTime, err := strconv.ParseFloat(SleepTime, 64); err != nil {
			recordErr(fmt.Errorf("invalid SleepTime %q: %w", SleepTime, err))
		} else {
			cfg.SleepTime = sleepTime
		}
	}
	if SleepTimeJitter != "" {
		if jitter, err := strconv.ParseFloat(SleepTimeJitter, 64); err != nil {
			recordErr(fmt.Errorf("invalid SleepTimeJitter %q: %w", SleepTimeJitter, err))
		} else {
			cfg.SleepTimeJitter = jitter
		}
	}
	if AgentType != "" {
		cfg.AgentType = AgentType
	}
	if TasksUrlPathsJson != "" {
		var paths []string
		if err := json.Unmarshal([]byte(TasksUrlPathsJson), &paths); err != nil {
			recordErr(fmt.Errorf("invalid TasksUrlPathsJson: %w", err))
		} else if len(paths) > 0 {
			cfg.TasksUrlPaths = paths
		}
	}
	if ResultsUrlPathsJson != "" {
		var paths []string
		if err := json.Unmarshal([]byte(ResultsUrlPathsJson), &paths); err != nil {
			recordErr(fmt.Errorf("invalid ResultsUrlPathsJson: %w", err))
		} else if len(paths) > 0 {
			cfg.ResultsUrlPaths = paths
		}
	}
	if RegistrationUrlPathsJson != "" {
		var paths []string
		if err := json.Unmarshal([]byte(RegistrationUrlPathsJson), &paths); err != nil {
			recordErr(fmt.Errorf("invalid RegistrationUrlPathsJson: %w", err))
		} else if len(paths) > 0 {
			cfg.RegistrationUrlPaths = paths
		}
	}
	if WsUrlPathsJson != "" {
		var paths []string
		if err := json.Unmarshal([]byte(WsUrlPathsJson), &paths); err != nil {
			recordErr(fmt.Errorf("invalid WsUrlPathsJson: %w", err))
		} else if len(paths) > 0 {
			cfg.WsUrlPaths = paths
		}
	}
	if ExtraHeadersJson != "" {
		var headers map[string]string
		if err := json.Unmarshal([]byte(ExtraHeadersJson), &headers); err != nil {
			recordErr(fmt.Errorf("invalid ExtraHeadersJson: %w", err))
		} else if headers != nil {
			cfg.ExtraHeaders = headers
		}
	}

	if BuildConfigBase64 != "" {
		raw, err := decodeBase64Config(BuildConfigBase64)
		if err != nil {
			recordErr(err)
		} else {
			var payload buildConfigPayload
			if err := json.Unmarshal(raw, &payload); err != nil {
				recordErr(fmt.Errorf("invalid BuildConfigBase64 JSON: %w", err))
			} else {
				if payload.Transport != nil && *payload.Transport != "" {
					cfg.Transport = *payload.Transport
				}
				if payload.RemoteHost != nil {
					cfg.RemoteHost = *payload.RemoteHost
				}
				if payload.RemotePort != nil {
					cfg.RemotePort = *payload.RemotePort
				}
				if payload.SleepTime != nil {
					cfg.SleepTime = *payload.SleepTime
				}
				if payload.SleepTimeJitter != nil {
					cfg.SleepTimeJitter = *payload.SleepTimeJitter
				}
				if payload.AgentType != nil && *payload.AgentType != "" {
					cfg.AgentType = *payload.AgentType
				}
				if len(payload.TasksUrlPaths) > 0 {
					cfg.TasksUrlPaths = payload.TasksUrlPaths
				}
				if len(payload.ResultsUrlPaths) > 0 {
					cfg.ResultsUrlPaths = payload.ResultsUrlPaths
				}
				if len(payload.RegistrationUrlPaths) > 0 {
					cfg.RegistrationUrlPaths = payload.RegistrationUrlPaths
				}
				if len(payload.WsUrlPaths) > 0 {
					cfg.WsUrlPaths = payload.WsUrlPaths
				}
				if payload.ExtraHeaders != nil {
					cfg.ExtraHeaders = payload.ExtraHeaders
				}
			}
		}
	}

	return cfg, firstErr
}

// ResolvedAgentType returns the effective agent type, honoring BuildConfigBase64.
func ResolvedAgentType() string {
	cfg, _ := Resolve()
	return cfg.AgentType
}

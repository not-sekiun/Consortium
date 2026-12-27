package config

import (
	"encoding/base64"
	"encoding/json"
	"reflect"
	"testing"
)

func resetConfigVars(t *testing.T) {
	t.Helper()
	origHost := RemoteHost
	origPort := RemotePort
	origSleep := SleepTime
	origJitter := SleepTimeJitter
	origType := AgentType
	origTasks := TasksUrlPathsJson
	origResults := ResultsUrlPathsJson
	origReg := RegistrationUrlPathsJson
	origHeaders := ExtraHeadersJson
	origB64 := BuildConfigBase64
	t.Cleanup(func() {
		RemoteHost = origHost
		RemotePort = origPort
		SleepTime = origSleep
		SleepTimeJitter = origJitter
		AgentType = origType
		TasksUrlPathsJson = origTasks
		ResultsUrlPathsJson = origResults
		RegistrationUrlPathsJson = origReg
		ExtraHeadersJson = origHeaders
		BuildConfigBase64 = origB64
	})
}

func TestResolveDefaults(t *testing.T) {
	resetConfigVars(t)

	cfg, err := Resolve()
	if err != nil {
		t.Fatalf("unexpected error resolving defaults: %v", err)
	}
	if cfg.RemoteHost != "127.0.0.1" || cfg.RemotePort != 1337 {
		t.Fatalf("unexpected default endpoint: %s:%d", cfg.RemoteHost, cfg.RemotePort)
	}
	if cfg.SleepTime != 1.0 || cfg.SleepTimeJitter != 0.5 {
		t.Fatalf("unexpected default timing: %v / %v", cfg.SleepTime, cfg.SleepTimeJitter)
	}
	if cfg.AgentType != "eula_multi" {
		t.Fatalf("unexpected default agent type: %q", cfg.AgentType)
	}
	if !reflect.DeepEqual(cfg.TasksUrlPaths, []string{"/tasks"}) ||
		!reflect.DeepEqual(cfg.ResultsUrlPaths, []string{"/results"}) ||
		!reflect.DeepEqual(cfg.RegistrationUrlPaths, []string{"/register"}) {
		t.Fatalf("unexpected default paths: %+v", cfg)
	}
	if cfg.ExtraHeaders["User-Agent"] == "" {
		t.Fatalf("expected default User-Agent header, got %+v", cfg.ExtraHeaders)
	}
}

func TestResolveBuildConfigBase64OverridesAllFields(t *testing.T) {
	resetConfigVars(t)

	payload := map[string]any{
		"remote_host":            "::1",
		"remote_port":            8443,
		"sleep_time":             0.0,
		"sleep_time_jitter":      0.0,
		"agent_type":             "custom_eula",
		"tasks_url_paths":        []string{"/api/v1/tasks", "/api/v2/tasks"},
		"results_url_paths":      []string{"/api/v1/results"},
		"registration_url_paths": []string{"/api/v1/register"},
		"extra_headers": map[string]string{
			"User-Agent": "Custom 'quoted' \"agent\" \\ test",
			"X-Note":     "café",
		},
	}
	raw, err := json.Marshal(payload)
	if err != nil {
		t.Fatal(err)
	}
	BuildConfigBase64 = base64.RawURLEncoding.EncodeToString(raw)

	cfg, err := Resolve()
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if cfg.RemoteHost != "::1" || cfg.RemotePort != 8443 {
		t.Fatalf("unexpected endpoint: %s:%d", cfg.RemoteHost, cfg.RemotePort)
	}
	if cfg.SleepTime != 0.0 || cfg.SleepTimeJitter != 0.0 {
		t.Fatalf("expected zero sleep/jitter, got %v / %v", cfg.SleepTime, cfg.SleepTimeJitter)
	}
	if cfg.AgentType != "custom_eula" || ResolvedAgentType() != "custom_eula" {
		t.Fatalf("unexpected agent type: %q", cfg.AgentType)
	}
	if !reflect.DeepEqual(cfg.TasksUrlPaths, []string{"/api/v1/tasks", "/api/v2/tasks"}) {
		t.Fatalf("unexpected tasks paths: %+v", cfg.TasksUrlPaths)
	}
	if cfg.ExtraHeaders["X-Note"] != "café" || cfg.ExtraHeaders["User-Agent"] != "Custom 'quoted' \"agent\" \\ test" {
		t.Fatalf("unexpected headers: %+v", cfg.ExtraHeaders)
	}
}

func TestResolveBuildConfigBase64AllowsExplicitEmptyHeaders(t *testing.T) {
	resetConfigVars(t)

	raw := []byte(`{"extra_headers":{}}`)
	BuildConfigBase64 = base64.RawURLEncoding.EncodeToString(raw)

	cfg, err := Resolve()
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if len(cfg.ExtraHeaders) != 0 {
		t.Fatalf("expected empty headers when explicitly set to {}, got %+v", cfg.ExtraHeaders)
	}
}

func TestResolveIndividualVars(t *testing.T) {
	resetConfigVars(t)

	RemoteHost = "10.0.0.5"
	RemotePort = "9001"
	SleepTime = "2.5"
	SleepTimeJitter = "0.25"
	TasksUrlPathsJson = `["/t1","/t2"]`
	ResultsUrlPathsJson = `["/r1"]`
	RegistrationUrlPathsJson = `["/reg1"]`
	ExtraHeadersJson = `{"X-Test":"1"}`

	cfg, err := Resolve()
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if cfg.RemoteHost != "10.0.0.5" || cfg.RemotePort != 9001 || cfg.SleepTime != 2.5 || cfg.SleepTimeJitter != 0.25 {
		t.Fatalf("unexpected resolved values: %+v", cfg)
	}
	if !reflect.DeepEqual(cfg.TasksUrlPaths, []string{"/t1", "/t2"}) ||
		!reflect.DeepEqual(cfg.ResultsUrlPaths, []string{"/r1"}) ||
		!reflect.DeepEqual(cfg.RegistrationUrlPaths, []string{"/reg1"}) ||
		!reflect.DeepEqual(cfg.ExtraHeaders, map[string]string{"X-Test": "1"}) {
		t.Fatalf("unexpected resolved JSON fields: %+v", cfg)
	}
}

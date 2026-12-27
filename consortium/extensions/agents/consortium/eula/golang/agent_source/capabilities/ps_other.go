//go:build !windows && !linux && !darwin

package capabilities

import (
	"fmt"
	"runtime"
)

func listProcesses() ([]ProcessInfo, error) {
	return nil, fmt.Errorf("unsupported platform: %s", runtime.GOOS)
}

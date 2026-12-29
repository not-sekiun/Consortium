//go:build !windows && !linux && !darwin && (!no_ps || !no_pkill)

package capabilities

import (
	"fmt"
	"runtime"
)

func listProcesses() ([]ProcessInfo, error) {
	return nil, fmt.Errorf("unsupported platform: %s", runtime.GOOS)
}

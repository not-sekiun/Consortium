//go:build windows && !no_pkill

package capabilities

import (
	"fmt"
	"math"

	"golang.org/x/sys/windows"
)

func killProcess(pid int, _ bool) error {
	if pid <= 0 || uint64(pid) > math.MaxUint32 {
		return fmt.Errorf("PID %d is out of range for Windows", pid)
	}

	handle, err := windows.OpenProcess(windows.PROCESS_TERMINATE, false, uint32(pid))
	if err != nil {
		return err
	}
	defer windows.CloseHandle(handle)

	return windows.TerminateProcess(handle, 1)
}

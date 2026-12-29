//go:build darwin && (!no_ps || !no_pkill)

package capabilities

import (
	"golang.org/x/sys/unix"
)

func listProcesses() ([]ProcessInfo, error) {
	kprocs, err := unix.SysctlKinfoProcSlice("kern.proc.all")
	if err != nil {
		return nil, err
	}

	processes := make([]ProcessInfo, 0, len(kprocs))
	for _, kp := range kprocs {
		nameBytes := make([]byte, 0, len(kp.Proc.P_comm))
		for _, c := range kp.Proc.P_comm {
			if c == 0 {
				break
			}
			nameBytes = append(nameBytes, byte(c))
		}
		processes = append(processes, ProcessInfo{
			PID:  int(kp.Proc.P_pid),
			PPID: int(kp.Eproc.Ppid),
			Name: string(nameBytes),
		})
	}
	return processes, nil
}

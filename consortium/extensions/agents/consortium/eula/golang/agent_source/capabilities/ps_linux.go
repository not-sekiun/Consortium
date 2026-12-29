//go:build linux && (!no_ps || !no_pkill)

package capabilities

import (
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

func listProcesses() ([]ProcessInfo, error) {
	entries, err := os.ReadDir("/proc")
	if err != nil {
		return nil, err
	}

	processes := []ProcessInfo{}
	for _, entry := range entries {
		pid, err := strconv.Atoi(entry.Name())
		if err != nil {
			continue
		}
		statBytes, err := os.ReadFile(filepath.Join("/proc", entry.Name(), "stat"))
		if err != nil {
			continue // process exited while iterating or hidden
		}

		// Format: pid (name) state ppid ... The name may itself contain ")".
		statStr := string(statBytes)
		rparen := strings.LastIndexByte(statStr, ')')
		lparen := strings.IndexByte(statStr, '(')
		if lparen < 0 || rparen <= lparen {
			continue
		}
		name := statStr[lparen+1 : rparen]
		fields := strings.Fields(statStr[rparen+1:])
		if len(fields) < 2 {
			continue
		}
		ppid, err := strconv.Atoi(fields[1])
		if err != nil {
			continue
		}
		processes = append(processes, ProcessInfo{
			PID:  pid,
			PPID: ppid,
			Name: name,
		})
	}

	return processes, nil
}

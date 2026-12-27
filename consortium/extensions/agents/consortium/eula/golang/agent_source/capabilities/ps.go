package capabilities

import (
	"fmt"
	"sort"
)

type ProcessInfo struct {
	PID  int    `json:"pid"`
	PPID int    `json:"ppid"`
	Name string `json:"name"`
}

func Ps(ctx *Context) error {
	processes, err := listProcesses()
	if err != nil {
		return ctx.PostFailure(fmt.Sprintf("Failed to list processes. %v", err), nil)
	}

	sort.Slice(processes, func(i, j int) bool {
		return processes[i].PID < processes[j].PID
	})

	return ctx.PostSuccess(
		fmt.Sprintf("Listed %d process(es).", len(processes)),
		map[string]any{"processes": processes},
		nil,
	)
}

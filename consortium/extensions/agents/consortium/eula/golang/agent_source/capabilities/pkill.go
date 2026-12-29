//go:build !no_pkill

package capabilities

import (
	"fmt"
	"os"
	"runtime"
	"sort"
	"strconv"
	"strings"
)

type FailedKill struct {
	PID   int    `json:"pid"`
	Error string `json:"error"`
}

func Pkill(ctx *Context) error {
	pids, validPids := parsePositivePIDs(ctx.Arguments["pids"])
	if !validPids {
		return ctx.PostFailure(
			fmt.Sprintf("Failed to terminate processes. All PIDs must be positive integers: %v", ctx.Arguments["pids"]),
			nil,
		)
	}

	name, err := ctx.stringArg("name", "")
	if err != nil {
		return err
	}
	force, err := ctx.boolArg("force", false)
	if err != nil {
		return err
	}

	if len(pids) == 0 && name == "" {
		return ctx.PostFailure(
			"Failed to terminate processes. At least one of 'pids' or 'name' must be provided.",
			nil,
		)
	}

	targetPIDs := []int{}
	seenPIDs := map[int]struct{}{}
	for _, pid := range pids {
		if _, exists := seenPIDs[pid]; !exists {
			seenPIDs[pid] = struct{}{}
			targetPIDs = append(targetPIDs, pid)
		}
	}

	if name != "" {
		running, listErr := listProcesses()
		if listErr != nil {
			return ctx.PostFailure(
				fmt.Sprintf("Failed to list processes for name match '%s'. %v", name, listErr),
				nil,
			)
		}

		sort.Slice(running, func(i, j int) bool {
			return running[i].PID < running[j].PID
		})

		needle := strings.ToLower(name)
		selfPID := os.Getpid()
		for _, proc := range running {
			if proc.PID > 0 && proc.PID != selfPID && strings.Contains(strings.ToLower(proc.Name), needle) {
				if _, exists := seenPIDs[proc.PID]; !exists {
					seenPIDs[proc.PID] = struct{}{}
					targetPIDs = append(targetPIDs, proc.PID)
				}
			}
		}
	}

	if len(targetPIDs) == 0 {
		return ctx.PostFailure(
			fmt.Sprintf("No running processes matched '%s'.", name),
			map[string]any{"killed": []int{}, "failed": []FailedKill{}},
		)
	}

	killed := []int{}
	failed := []FailedKill{}
	for _, pid := range targetPIDs {
		if err := killProcess(pid, force); err != nil {
			failed = append(failed, FailedKill{PID: pid, Error: err.Error()})
		} else {
			killed = append(killed, pid)
		}
	}

	sigName := "SIGTERM"
	if force {
		sigName = "SIGKILL"
	}
	actionPrefix := fmt.Sprintf("Sent %s to", sigName)
	if runtime.GOOS == "windows" {
		actionPrefix = "Terminated"
	}

	var parts []string
	if len(killed) > 0 {
		pidStrings := make([]string, len(killed))
		for i, pid := range killed {
			pidStrings[i] = strconv.Itoa(pid)
		}
		parts = append(parts, fmt.Sprintf("%s %d process(es): %s.", actionPrefix, len(killed), strings.Join(pidStrings, ", ")))
	}
	if len(failed) > 0 {
		failStrings := make([]string, len(failed))
		for i, f := range failed {
			failStrings[i] = fmt.Sprintf("%d (%s)", f.PID, f.Error)
		}
		parts = append(parts, fmt.Sprintf("Failed to terminate %d process(es): %s.", len(failed), strings.Join(failStrings, "; ")))
	}

	return ctx.Conn.PostTaskMessageToListener(
		ctx.TaskID,
		len(failed) == 0,
		strings.Join(parts, " "),
		map[string]any{"killed": killed, "failed": failed},
		nil,
	)
}

func parsePositivePIDs(raw any) ([]int, bool) {
	if raw == nil {
		return nil, true
	}
	switch v := raw.(type) {
	case []int:
		out := make([]int, 0, len(v))
		for _, pid := range v {
			if pid <= 0 {
				return nil, false
			}
			out = append(out, pid)
		}
		return out, true
	case []any:
		out := make([]int, 0, len(v))
		for _, item := range v {
			pid, err := toInt(item, "pids")
			if err != nil || pid <= 0 {
				return nil, false
			}
			out = append(out, pid)
		}
		return out, true
	default:
		return nil, false
	}
}

func init() {
	register("pkill", Pkill)
}

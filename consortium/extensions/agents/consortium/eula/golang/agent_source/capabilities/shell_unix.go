//go:build !windows && !no_shell

package capabilities

import (
	"context"
	"os/exec"
)

func buildShellCommand(cmdCtx context.Context, shellPath, command string) *exec.Cmd {
	if shellPath == "" {
		shellPath = "/bin/sh"
	}
	return exec.CommandContext(cmdCtx, shellPath, "-c", command)
}

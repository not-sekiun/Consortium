//go:build windows && !no_shell

package capabilities

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
)

const (
	defaultPowerShellPath = `C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe`
	defaultCmdPath        = `C:\Windows\System32\cmd.exe`
)

func buildShellCommand(cmdCtx context.Context, shellPath, command string) *exec.Cmd {
	if shellPath == "" {
		if _, err := os.Stat(defaultPowerShellPath); err == nil {
			shellPath = defaultPowerShellPath
		} else {
			shellPath = defaultCmdPath
		}
	}

	base := strings.ToLower(filepath.Base(shellPath))
	switch base {
	case "cmd.exe", "cmd":
		cmd := exec.CommandContext(cmdCtx, shellPath)
		cmd.SysProcAttr = &syscall.SysProcAttr{
			CmdLine: fmt.Sprintf(`"%s" /c %s`, shellPath, command),
		}
		return cmd
	case "powershell.exe", "powershell", "pwsh.exe", "pwsh":
		return exec.CommandContext(cmdCtx, shellPath, "-NoProfile", "-Command", command)
	default:
		return exec.CommandContext(cmdCtx, shellPath, "-c", command)
	}
}

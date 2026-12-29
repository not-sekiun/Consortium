//go:build !no_shell

package capabilities

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"time"
)

func Shell(ctx *Context) error {
	command, err := ctx.requiredStringArg("command")
	if err != nil {
		return err
	}
	timeout, err := ctx.intArg("timeout", 10)
	if err != nil {
		return err
	}
	blind, err := ctx.boolArg("blind", false)
	if err != nil {
		return err
	}
	shellPath, err := ctx.stringArg("shell", "")
	if err != nil {
		return err
	}

	if shellPath != "" {
		if _, err := os.Stat(shellPath); errors.Is(err, os.ErrNotExist) {
			return ctx.PostFailure(
				fmt.Sprintf(
					"Failed to execute command '%s'. The provided shell binary file path does not exist.",
					command,
				),
				nil,
			)
		}
	}

	if blind {
		cmd := buildShellCommand(context.Background(), shellPath, command)
		if err := cmd.Start(); err != nil {
			return ctx.PostFailure(fmt.Sprintf("Failed to execute command '%s'. %v", command, err), nil)
		}
		go func() {
			_ = cmd.Wait()
		}()
		return ctx.PostSuccess(fmt.Sprintf("Executed command '%s' blind.", command), nil, nil)
	}

	cmdCtx, cancel := context.WithTimeout(context.Background(), time.Duration(timeout)*time.Second)
	defer cancel()

	cmd := buildShellCommand(cmdCtx, shellPath, command)
	var stdout, stderr bytes.Buffer
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr

	runErr := cmd.Run()
	if errors.Is(cmdCtx.Err(), context.DeadlineExceeded) {
		return ctx.PostFailure(
			fmt.Sprintf(
				"Failed to execute command '%s'. Command timed out after %d second(s).",
				command,
				timeout,
			),
			nil,
		)
	}
	if runErr != nil {
		var exitErr *exec.ExitError
		if !errors.As(runErr, &exitErr) {
			return ctx.PostFailure(fmt.Sprintf("Failed to execute command '%s'. %v", command, runErr), nil)
		}
	}

	output := stdout.String() + stderr.String()
	return ctx.PostSuccess(output, nil, nil)
}

func init() {
	register("shell", Shell)
}

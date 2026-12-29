//go:build !no_cd

package capabilities

import (
	"fmt"
	"os"
)

func Cd(ctx *Context) error {
	path, err := ctx.requiredStringArg("path")
	if err != nil {
		return err
	}
	expand, err := ctx.boolArg("expand", true)
	if err != nil {
		return err
	}

	if expand {
		path = expandPath(path)
	}

	if err := os.Chdir(path); err != nil {
		return ctx.PostFailure(fmt.Sprintf("Failed to change directory to '%s'. %v", path, err), nil)
	}

	return ctx.PostSuccess(fmt.Sprintf("Changed directory to: %s", path), nil, nil)
}

func init() {
	register("cd", Cd)
}

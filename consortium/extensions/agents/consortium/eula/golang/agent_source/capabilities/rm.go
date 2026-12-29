//go:build !no_rm

package capabilities

import (
	"fmt"
	"os"
)

func Rm(ctx *Context) error {
	path, err := ctx.requiredStringArg("path")
	if err != nil {
		return err
	}
	recursive, err := ctx.boolArg("recursive", false)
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

	info, err := os.Lstat(path)
	if err != nil {
		return ctx.PostFailure(fmt.Sprintf("Failed to remove '%s'. %v.", path, err), nil)
	}

	var removeErr error
	if isLinkOrJunction(path, info) {
		removeErr = os.Remove(path)
	} else if info.IsDir() {
		if recursive {
			removeErr = os.RemoveAll(path)
		} else {
			removeErr = os.Remove(path)
		}
	} else {
		removeErr = os.Remove(path)
	}

	if removeErr != nil {
		return ctx.PostFailure(fmt.Sprintf("Failed to remove '%s'. %v.", path, removeErr), nil)
	}

	return ctx.PostSuccess(fmt.Sprintf("Successfully removed '%s'.", path), nil, nil)
}

func init() {
	register("rm", Rm)
}

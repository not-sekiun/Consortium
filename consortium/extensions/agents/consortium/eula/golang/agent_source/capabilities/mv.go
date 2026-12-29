//go:build !no_mv

package capabilities

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"syscall"
)

func Mv(ctx *Context) error {
	source, err := ctx.requiredStringArg("source")
	if err != nil {
		return err
	}
	destination, err := ctx.requiredStringArg("destination")
	if err != nil {
		return err
	}
	expand, err := ctx.boolArg("expand", true)
	if err != nil {
		return err
	}

	if expand {
		source = expandPath(source)
		destination = expandPath(destination)
	}

	srcInfo, err := os.Lstat(source)
	if err != nil {
		return ctx.PostFailure(
			fmt.Sprintf("Failed to move '%s' to '%s'. %v.", source, destination, err),
			nil,
		)
	}

	target := destination
	if dstInfo, err := os.Stat(destination); err == nil && dstInfo.IsDir() && !os.SameFile(srcInfo, dstInfo) {
		target = filepath.Join(destination, filepath.Base(source))
	}

	if err := os.Rename(source, target); err != nil {
		if !errors.Is(err, syscall.EXDEV) {
			return ctx.PostFailure(
				fmt.Sprintf("Failed to move '%s' to '%s'. %v.", source, destination, err),
				nil,
			)
		}

		// Cross-device move: copy then remove source.
		if copyErr := copyPath(source, target, srcInfo); copyErr != nil {
			return ctx.PostFailure(
				fmt.Sprintf("Failed to move '%s' to '%s'. %v.", source, destination, copyErr),
				nil,
			)
		}
		if rmErr := os.RemoveAll(source); rmErr != nil {
			return ctx.PostFailure(
				fmt.Sprintf("Failed to move '%s' to '%s'. %v.", source, destination, rmErr),
				nil,
			)
		}
	}

	return ctx.PostSuccess(fmt.Sprintf("Successfully moved '%s' to '%s'.", source, destination), nil, nil)
}

func copyPath(source, target string, srcInfo os.FileInfo) error {
	if isLinkOrJunction(source, srcInfo) {
		linkTarget, err := os.Readlink(source)
		if err != nil {
			return err
		}
		return os.Symlink(linkTarget, target)
	}
	if srcInfo.IsDir() {
		return copyDir(source, target)
	}
	return copyFile(source, target)
}

func init() {
	register("mv", Mv)
}

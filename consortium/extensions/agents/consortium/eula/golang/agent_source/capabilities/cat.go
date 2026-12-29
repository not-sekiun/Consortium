//go:build !no_cat

package capabilities

import (
	"fmt"
	"os"
	"unicode/utf8"
)

func Cat(ctx *Context) error {
	path, err := ctx.requiredStringArg("path")
	if err != nil {
		return err
	}

	content, err := os.ReadFile(path)
	if err != nil {
		return ctx.PostFailure(fmt.Sprintf("Failed to read file '%s'. %v.", path, err), nil)
	}
	if !utf8.Valid(content) {
		return ctx.PostFailure(fmt.Sprintf("Failed to read file '%s'. Invalid UTF-8 content.", path), nil)
	}

	return ctx.PostSuccess(string(content), nil, nil)
}

func init() {
	register("cat", Cat)
}

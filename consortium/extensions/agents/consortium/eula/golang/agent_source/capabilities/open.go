//go:build !no_open

package capabilities

import "fmt"

func Open(ctx *Context) error {
	path, err := ctx.requiredStringArg("path")
	if err != nil {
		return err
	}

	if err := openWithDefaultApp(path); err != nil {
		return ctx.PostFailure(fmt.Sprintf("Failed to open file '%s': %v", path, err), nil)
	}

	return ctx.PostSuccess(fmt.Sprintf("Opened '%s'.", path), nil, nil)
}

func init() {
	register("open", Open)
}

//go:build !no_kill

package capabilities

import "os"

func Kill(ctx *Context) error {
	if err := ctx.PostSuccess("Agent is killing itself...", nil, nil); err != nil {
		return err
	}
	os.Exit(0)
	return nil
}

func init() {
	register("kill", Kill)
}

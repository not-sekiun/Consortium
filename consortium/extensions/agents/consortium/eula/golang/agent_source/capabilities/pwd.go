//go:build !no_pwd

package capabilities

import (
	"fmt"
	"os"
)

func Pwd(ctx *Context) error {
	cwd, err := os.Getwd()
	if err != nil {
		return ctx.PostFailure(fmt.Sprintf("Failed to get current working directory. %v", err), nil)
	}
	return ctx.PostSuccess(cwd, nil, nil)
}

func init() {
	register("pwd", Pwd)
}

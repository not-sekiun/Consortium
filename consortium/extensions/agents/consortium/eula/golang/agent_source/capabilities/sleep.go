//go:build !no_sleep

package capabilities

import (
	"fmt"
	"time"
)

func Sleep(ctx *Context) error {
	duration, err := ctx.floatArg("duration", 0)
	if err != nil {
		return err
	}

	if err := ctx.PostSuccess(fmt.Sprintf("Agent is sleeping for %v seconds...", duration), nil, nil); err != nil {
		return err
	}

	if duration > 0 {
		time.Sleep(time.Duration(duration * float64(time.Second)))
	}
	return nil
}

func init() {
	register("sleep", Sleep)
}

//go:build !no_disconnect

package capabilities

import (
	"fmt"
	"time"
)

func Disconnect(ctx *Context) error {
	duration, err := ctx.floatArg("duration", 0)
	if err != nil {
		return err
	}

	msg := fmt.Sprintf(
		"Agent is disconnecting and waiting %v second(s) before attempting to reconnect...",
		duration,
	)
	if err := ctx.PostSuccess(msg, nil, nil); err != nil {
		return err
	}

	if duration > 0 {
		time.Sleep(time.Duration(duration * float64(time.Second)))
	}
	return ErrDisconnect
}

func init() {
	register("disconnect", Disconnect)
}

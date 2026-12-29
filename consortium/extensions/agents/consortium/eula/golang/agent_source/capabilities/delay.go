//go:build !no_delay

package capabilities

import "fmt"

func Delay(ctx *Context) error {
	duration, err := ctx.floatArg("duration", 1.0)
	if err != nil {
		return err
	}
	jitter, err := ctx.floatArg("jitter", 0.5)
	if err != nil {
		return err
	}

	msg := fmt.Sprintf(
		"Agent is updating delay to '%v' second(s) with a jitter of '%v'",
		duration,
		jitter,
	)
	if err := ctx.PostSuccess(msg, nil, nil); err != nil {
		return err
	}

	ctx.Conn.SetSleepTiming(duration, jitter)
	return nil
}

func init() {
	register("delay", Delay)
}

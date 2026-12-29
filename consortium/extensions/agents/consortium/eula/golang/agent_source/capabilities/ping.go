//go:build !no_ping

package capabilities

import (
	"errors"
	"eula/connection"
	"net/http"
)

func Ping(ctx *Context) error {
	iterations, err := ctx.intArg("iterations", 1)
	if err != nil {
		return err
	}

	if err := ctx.PostSuccess("", nil, nil); err != nil {
		return err
	}

	for range iterations {
		ping, err := ctx.Conn.GetTaskInputMessageFromListener(ctx.TaskID)
		if err != nil {
			return err
		}

		seq, ok := ping.Data["sequence"]
		if !ok {
			return ctx.PostFailure("Received ping input without a sequence number.", nil)
		}

		if err := ctx.PostSuccess("", map[string]any{"sequence": seq}, nil); err != nil {
			var httpErr *connection.HTTPError
			if errors.As(err, &httpErr) {
				if httpErr.StatusCode == http.StatusUnauthorized {
					return err
				}
				continue
			}
			return err
		}
	}

	return nil
}

func init() {
	register("ping", Ping)
}

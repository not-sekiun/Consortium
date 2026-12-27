//go:build !debug

package debug

func LogErr(err error) {}

func LogDebug(format string, args ...any) {}

func LogWarn(format string, args ...any) {}

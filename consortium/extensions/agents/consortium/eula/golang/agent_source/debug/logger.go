//go:build debug

package debug

import "log"

func LogErr(err error) {
	if err != nil {
		log.Printf("DEBUG ERROR: %v", err)
	}
}

func LogDebug(format string, args ...any) {
	log.Printf("DEBUG: "+format, args...)
}

func LogWarn(format string, args ...any) {
	log.Printf("DEBUG WARN: "+format, args...)
}

//go:build !windows

package capabilities

import "os"

func expandPath(path string) string {
	return os.ExpandEnv(path)
}

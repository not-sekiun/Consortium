//go:build windows

package capabilities

import (
	"os"
	"strings"
)

// expandPath expands %VAR% (Windows style) and $VAR / ${VAR} environment
// variables, matching Python's os.path.expandvars on Windows.
func expandPath(path string) string {
	var b strings.Builder
	b.Grow(len(path))
	for i := 0; i < len(path); {
		if path[i] == '%' {
			end := strings.IndexByte(path[i+1:], '%')
			if end > 0 {
				name := path[i+1 : i+1+end]
				if val, ok := os.LookupEnv(name); ok {
					b.WriteString(val)
				} else {
					b.WriteString(path[i : i+2+end])
				}
				i += end + 2
				continue
			}
		}
		b.WriteByte(path[i])
		i++
	}
	return os.ExpandEnv(b.String())
}

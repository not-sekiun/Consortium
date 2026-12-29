//go:build !no_ps || !no_pkill

package capabilities

type ProcessInfo struct {
	PID  int    `json:"pid"`
	PPID int    `json:"ppid"`
	Name string `json:"name"`
}

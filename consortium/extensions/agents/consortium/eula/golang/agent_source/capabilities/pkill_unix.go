//go:build !windows && !no_pkill

package capabilities

import "syscall"

func killProcess(pid int, force bool) error {
	sig := syscall.SIGTERM
	if force {
		sig = syscall.SIGKILL
	}
	return syscall.Kill(pid, sig)
}

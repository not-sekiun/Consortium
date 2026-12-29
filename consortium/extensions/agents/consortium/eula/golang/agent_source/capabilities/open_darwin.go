//go:build darwin && !no_open

package capabilities

import "os/exec"

func openWithDefaultApp(path string) error {
	cmd := exec.Command("open", path)
	if err := cmd.Start(); err != nil {
		return err
	}
	go func() {
		_ = cmd.Wait()
	}()
	return nil
}

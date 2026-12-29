//go:build !no_ls

package capabilities

import (
	"fmt"
	"os"
	"time"
)

type DirEntry struct {
	Name      string `json:"name"`
	IsDir     bool   `json:"is_dir"`
	IsSymlink bool   `json:"is_symlink"`
	Size      int64  `json:"size"`
	ModTime   string `json:"mod_time"`
	Mode      string `json:"mode"`
}

func Ls(ctx *Context) error {
	path, err := ctx.stringArg("path", ".")
	if err != nil {
		return err
	}
	expand, err := ctx.boolArg("expand", true)
	if err != nil {
		return err
	}

	if expand {
		path = expandPath(path)
	}

	entries, err := os.ReadDir(path)
	if err != nil {
		return ctx.PostFailure(fmt.Sprintf("Failed to list directory for '%s'. %v", path, err), nil)
	}

	dirEntries := make([]DirEntry, 0, len(entries))
	for _, entry := range entries {
		info, err := entry.Info()
		if err != nil {
			continue
		}

		isSymlink := info.Mode()&os.ModeSymlink != 0
		dirEntries = append(dirEntries, DirEntry{
			Name:      entry.Name(),
			IsDir:     !isSymlink && info.IsDir(),
			IsSymlink: isSymlink,
			Size:      info.Size(),
			ModTime:   info.ModTime().UTC().Format(time.RFC3339),
			Mode:      info.Mode().String(),
		})
	}

	return ctx.PostSuccess(
		fmt.Sprintf("Successfully listed directory '%s'", path),
		map[string]any{"entries": dirEntries},
		nil,
	)
}

func init() {
	register("ls", Ls)
}

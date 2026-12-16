package capabilities

import (
	"eula/connection"
	"os"
	"time"
)

type DirEntry struct {
	Name      string    `json:"name"`
	IsDir     bool      `json:"is_dir"`
	IsSymlink bool      `json:"is_symlink,omitempty"`
	Size      int64     `json:"size"`
	ModTime   time.Time `json:"mod_time"`
	Mode      string    `json:"mode,omitempty"` // e.g. "-rw-r--r--" if you want it, but keep raw perms too
}

type ListResponse struct {
	Path    string     `json:"path"`
	Entries []DirEntry `json:"entries"`
}

func Ls(taskData connection.TaskData) (ListResponse, error) {
	path := "."
	entries, err := os.ReadDir(path)
	if err != nil {
		return ListResponse{}, err
	}

	dirEntries := make([]DirEntry, 0, len(entries))
	for _, entry := range entries {
		info, err := entry.Info()
		if err != nil {
			continue // e.g. broken symlink, race where file vanished mid-read
		}

		dirEntries = append(dirEntries, DirEntry{
			Name:      entry.Name(),
			IsDir:     entry.IsDir(),
			IsSymlink: info.Mode()&os.ModeSymlink != 0,
			Size:      info.Size(),
			ModTime:   info.ModTime(),
			Mode:      info.Mode().String(),
		})
	}

	return ListResponse{Path: path, Entries: dirEntries}, nil
}

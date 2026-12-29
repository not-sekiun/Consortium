//go:build !no_download

package capabilities

import (
	"bytes"
	"compress/zlib"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
)

func Download(ctx *Context) error {
	source, err := ctx.requiredStringArg("source")
	if err != nil {
		return err
	}
	recursive, err := ctx.boolArg("recursive", false)
	if err != nil {
		return err
	}
	chunkSize, err := ctx.intArg("chunk_size", 1024*1024)
	if err != nil {
		return err
	}
	ignoreEmptyDirs, err := ctx.boolArg("ignore_empty_dirs", false)
	if err != nil {
		return err
	}
	compressionLevel, err := ctx.intArg("compression_level", 5)
	if err != nil {
		return err
	}
	expand, err := ctx.boolArg("expand", false)
	if err != nil {
		return err
	}
	ackWindow, err := ctx.intArg("ack_window", 8)
	if err != nil {
		return err
	}

	if expand {
		source = expandPath(source)
	}

	srcInfo, err := os.Stat(source)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return ctx.PostFailure(fmt.Sprintf("Failed to start download. Path '%s' does not exist.", source), nil)
		}
		return ctx.PostFailure(fmt.Sprintf("Failed to start download. %v", err), nil)
	}

	chunksSinceAck := 0

	sendFile := func(filePath, relativePath string) (bool, error) {
		f, err := os.Open(filePath)
		if err != nil {
			return false, ctx.PostFailure(fmt.Sprintf("Failed to read file '%s': %v", filePath, err), nil)
		}
		defer f.Close()

		info, err := f.Stat()
		if err != nil {
			return false, ctx.PostFailure(fmt.Sprintf("Failed to read file '%s': %v", filePath, err), nil)
		}

		wirePath := filepath.ToSlash(relativePath)
		if wirePath == "" {
			absPath, absErr := filepath.Abs(filePath)
			if absErr == nil {
				wirePath = filepath.Base(absPath)
			} else {
				wirePath = filepath.Base(filePath)
			}
		}

		if err := ctx.PostSuccess("", map[string]any{
			"type": "file",
			"path": wirePath,
			"size": info.Size(),
		}, nil); err != nil {
			return false, err
		}

		buf := make([]byte, chunkSize)
		var compressed bytes.Buffer
		for {
			n, readErr := f.Read(buf)
			if n > 0 {
				compressed.Reset()
				zw, zErr := zlib.NewWriterLevel(&compressed, compressionLevel)
				if zErr != nil {
					return false, ctx.PostFailure(fmt.Sprintf("Failed to compress file '%s': %v", filePath, zErr), nil)
				}
				if _, zErr = zw.Write(buf[:n]); zErr != nil {
					zw.Close()
					return false, ctx.PostFailure(fmt.Sprintf("Failed to compress file '%s': %v", filePath, zErr), nil)
				}
				if zErr = zw.Close(); zErr != nil {
					return false, ctx.PostFailure(fmt.Sprintf("Failed to compress file '%s': %v", filePath, zErr), nil)
				}

				if err := ctx.PostSuccess("", map[string]any{"type": "chunk"}, compressed.Bytes()); err != nil {
					return false, err
				}

				chunksSinceAck++
				if ackWindow > 0 && chunksSinceAck >= ackWindow {
					ack, ackErr := ctx.Conn.GetTaskInputMessageFromListener(ctx.TaskID)
					if ackErr != nil {
						return false, ackErr
					}
					if ack.Data["type"] != "ack" {
						return false, nil
					}
					chunksSinceAck = 0
				}
			}

			if errors.Is(readErr, io.EOF) {
				break
			}
			if readErr != nil {
				return false, ctx.PostFailure(fmt.Sprintf("Failed to read file '%s': %v", filePath, readErr), nil)
			}
		}

		if err := ctx.PostSuccess("", map[string]any{"type": "end_of_file"}, nil); err != nil {
			return false, err
		}
		return true, nil
	}

	var sendDirectory func(baseDir, currentDir string) (bool, error)
	sendDirectory = func(baseDir, currentDir string) (bool, error) {
		entries, err := os.ReadDir(currentDir)
		if err != nil {
			return false, ctx.PostFailure(fmt.Sprintf("Failed to inspect directory '%s': %v", currentDir, err), nil)
		}

		var dirs []string
		var files []string
		for _, entry := range entries {
			if entry.IsDir() {
				dirs = append(dirs, entry.Name())
			} else {
				files = append(files, entry.Name())
			}
		}

		var keptDirs []string
		if recursive {
			for _, dir := range dirs {
				dirPath := filepath.Join(currentDir, dir)
				if ignoreEmptyDirs {
					has, checkErr := dirHasFiles(dirPath)
					if checkErr != nil {
						return false, ctx.PostFailure(
							fmt.Sprintf("Failed to inspect directory '%s': %v", dirPath, checkErr),
							nil,
						)
					}
					if !has {
						continue
					}
				}
				keptDirs = append(keptDirs, dirPath)
				relDir, relErr := filepath.Rel(baseDir, dirPath)
				if relErr != nil {
					relDir = dir
				}
				if err := ctx.PostSuccess("", map[string]any{
					"type": "directory",
					"path": filepath.ToSlash(relDir),
				}, nil); err != nil {
					return false, err
				}
			}
		}

		for _, file := range files {
			filePath := filepath.Join(currentDir, file)
			relFile, relErr := filepath.Rel(baseDir, filePath)
			if relErr != nil {
				relFile = file
			}
			ok, sendErr := sendFile(filePath, relFile)
			if sendErr != nil || !ok {
				return false, sendErr
			}
		}

		if recursive {
			for _, subDir := range keptDirs {
				ok, subErr := sendDirectory(baseDir, subDir)
				if subErr != nil || !ok {
					return false, subErr
				}
			}
		}
		return true, nil
	}

	var transferSucceeded bool
	switch {
	case srcInfo.Mode().IsRegular():
		transferSucceeded, err = sendFile(source, "")
	case srcInfo.IsDir():
		absDir, absErr := filepath.Abs(source)
		dirName := source
		if absErr == nil {
			if base := filepath.Base(absDir); base != "" && base != "." && base != string(filepath.Separator) {
				dirName = base
			}
		}
		if postErr := ctx.PostSuccess("", map[string]any{
			"type": "directory",
			"path": dirName,
		}, nil); postErr != nil {
			return postErr
		}
		transferSucceeded, err = sendDirectory(source, source)
	default:
		return ctx.PostFailure(
			fmt.Sprintf("Failed to start download. Path '%s' is not a file or directory.", source),
			nil,
		)
	}

	if err != nil {
		return err
	}
	if transferSucceeded {
		return ctx.PostSuccess("", map[string]any{"type": "end_of_transfer"}, nil)
	}
	return nil
}

func dirHasFiles(root string) (bool, error) {
	found := false
	errStop := errors.New("found")
	err := filepath.WalkDir(root, func(_ string, d os.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		if !d.IsDir() {
			found = true
			return errStop
		}
		return nil
	})
	if errors.Is(err, errStop) {
		return true, nil
	}
	return found, err
}

func init() {
	register("download", Download)
}

//go:build !no_upload

package capabilities

import (
	"bytes"
	"compress/zlib"
	"fmt"
	"io"
	"os"
	"path/filepath"
)

func Upload(ctx *Context) error {
	destination, err := ctx.requiredStringArg("destination")
	if err != nil {
		return err
	}
	expand, err := ctx.boolArg("expand", false)
	if err != nil {
		return err
	}
	overwrite, err := ctx.boolArg("overwrite", false)
	if err != nil {
		return err
	}
	ackWindow, err := ctx.intArg("ack_window", 8)
	if err != nil {
		return err
	}

	if expand {
		destination = expandPath(destination)
	}

	if _, err := os.Stat(destination); err == nil && !overwrite {
		return ctx.PostFailure(
			fmt.Sprintf("Failed to start upload. Path '%s' already exists.", destination),
			nil,
		)
	}

	if err := ctx.PostSuccess("", nil, nil); err != nil {
		return err
	}

	var currentFile *os.File
	defer func() {
		if currentFile != nil {
			currentFile.Close()
		}
	}()

	header, err := ctx.Conn.GetTaskInputMessageFromListener(ctx.TaskID)
	if err != nil {
		return err
	}

	headerType, _ := header.Data["type"].(string)
	if headerType == "abort" {
		return nil
	}
	if headerType != "file" && headerType != "directory" {
		return ctx.PostFailure(fmt.Sprintf("Unexpected upload header type: %v", header.Data["type"]), nil)
	}

	isDir := headerType == "directory"
	if isDir {
		if err := os.MkdirAll(destination, 0o755); err != nil {
			return ctx.PostFailure(fmt.Sprintf("Failed to create directory '%s': %v", destination, err), nil)
		}
	} else {
		relPathRaw, _ := header.Data["path"].(string)
		relPath := filepath.FromSlash(relPathRaw)
		targetPath := destination
		if dstInfo, statErr := os.Stat(destination); statErr == nil && dstInfo.IsDir() {
			targetPath = filepath.Join(destination, relPath)
		}
		if parent := filepath.Dir(targetPath); parent != "" && parent != "." {
			if err := os.MkdirAll(parent, 0o755); err != nil {
				return ctx.PostFailure(fmt.Sprintf("Failed to open '%s' for writing: %v", targetPath, err), nil)
			}
		}
		f, openErr := os.Create(targetPath)
		if openErr != nil {
			return ctx.PostFailure(fmt.Sprintf("Failed to open '%s' for writing: %v", targetPath, openErr), nil)
		}
		currentFile = f
	}

	chunksSinceAck := 0

	for {
		resp, err := ctx.Conn.GetTaskInputMessageFromListener(ctx.TaskID)
		if err != nil {
			return err
		}

		msgType, _ := resp.Data["type"].(string)
		switch msgType {
		case "abort":
			return nil

		case "file":
			if !isDir {
				return ctx.PostFailure("Received a file entry during a single-file upload.", nil)
			}
			if currentFile != nil {
				currentFile.Close()
				currentFile = nil
			}
			relPathRaw, _ := resp.Data["path"].(string)
			targetPath := filepath.Join(destination, filepath.FromSlash(relPathRaw))
			if parent := filepath.Dir(targetPath); parent != "" && parent != "." {
				if err := os.MkdirAll(parent, 0o755); err != nil {
					return ctx.PostFailure(fmt.Sprintf("Failed to open '%s' for writing: %v", targetPath, err), nil)
				}
			}
			f, openErr := os.Create(targetPath)
			if openErr != nil {
				return ctx.PostFailure(fmt.Sprintf("Failed to open '%s' for writing: %v", targetPath, openErr), nil)
			}
			currentFile = f

		case "chunk":
			if resp.Payload == nil {
				return ctx.PostFailure("Received upload chunk without a binary payload.", nil)
			}
			zr, zErr := zlib.NewReader(bytes.NewReader(resp.Payload))
			if zErr != nil {
				return ctx.PostFailure(fmt.Sprintf("Failed to decompress file chunk: %v", zErr), nil)
			}
			chunk, readErr := io.ReadAll(zr)
			closeErr := zr.Close()
			if readErr != nil {
				return ctx.PostFailure(fmt.Sprintf("Failed to decompress file chunk: %v", readErr), nil)
			}
			if closeErr != nil {
				return ctx.PostFailure(fmt.Sprintf("Failed to decompress file chunk: %v", closeErr), nil)
			}

			if currentFile != nil {
				if _, writeErr := currentFile.Write(chunk); writeErr != nil {
					return ctx.PostFailure(fmt.Sprintf("Failed to write file chunk: %v", writeErr), nil)
				}
			}

			chunksSinceAck++
			if ackWindow > 0 && chunksSinceAck >= ackWindow {
				if err := ctx.PostSuccess("", map[string]any{"type": "ack"}, nil); err != nil {
					return err
				}
				chunksSinceAck = 0
			}

		case "directory":
			if !isDir {
				return ctx.PostFailure("Received a directory entry during a single-file upload.", nil)
			}
			relPathRaw, _ := resp.Data["path"].(string)
			dirPath := filepath.Join(destination, filepath.FromSlash(relPathRaw))
			if err := os.MkdirAll(dirPath, 0o755); err != nil {
				return ctx.PostFailure(fmt.Sprintf("Failed to create directory '%s': %v", dirPath, err), nil)
			}

		case "end_of_file":
			if currentFile != nil {
				currentFile.Close()
				currentFile = nil
			}

		case "end_of_transfer":
			if currentFile != nil {
				currentFile.Close()
				currentFile = nil
			}
			return ctx.PostSuccess("", nil, nil)

		default:
			return ctx.PostFailure(fmt.Sprintf("Unknown message type received during upload: %v", resp.Data["type"]), nil)
		}
	}
}

func init() {
	register("upload", Upload)
}

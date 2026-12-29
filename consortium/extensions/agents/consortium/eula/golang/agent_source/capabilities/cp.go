//go:build !no_cp

package capabilities

import (
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"strings"
)

func Cp(ctx *Context) error {
	source, err := ctx.requiredStringArg("source")
	if err != nil {
		return err
	}
	destination, err := ctx.requiredStringArg("destination")
	if err != nil {
		return err
	}
	recursive, err := ctx.boolArg("recursive", false)
	if err != nil {
		return err
	}
	expand, err := ctx.boolArg("expand", true)
	if err != nil {
		return err
	}
	overwrite, err := ctx.boolArg("overwrite", false)
	if err != nil {
		return err
	}

	if expand {
		source = expandPath(source)
		destination = expandPath(destination)
	}

	if _, err := os.Stat(destination); err == nil && !overwrite {
		return ctx.PostFailure(
			fmt.Sprintf(
				"Failed to copy '%s' to '%s'. Destination path already exists and overwrite option is not set.",
				source,
				destination,
			),
			nil,
		)
	}

	srcInfo, err := os.Stat(source)
	if err != nil {
		return ctx.PostFailure(fmt.Sprintf("Failed to copy '%s' to '%s'. %v", source, destination, err), nil)
	}

	if srcInfo.IsDir() {
		if !recursive {
			return ctx.PostFailure(
				fmt.Sprintf(
					"Failed to copy '%s' to '%s'. Source path to be copied is a directory but the recursive option was not set.",
					source,
					destination,
				),
				nil,
			)
		}

		srcReal, err := resolveRealPath(source)
		if err != nil {
			return ctx.PostFailure(fmt.Sprintf("Failed to copy '%s' to '%s'. %v", source, destination, err), nil)
		}
		dstReal, err := resolveRealPath(destination)
		if err != nil {
			return ctx.PostFailure(fmt.Sprintf("Failed to copy '%s' to '%s'. %v", source, destination, err), nil)
		}
		if pathsOverlap(srcReal, dstReal) {
			return ctx.PostFailure(
				fmt.Sprintf(
					"Failed to copy '%s' to '%s'. Source and destination directories overlap.",
					source,
					destination,
				),
				nil,
			)
		}

		if dstLstat, err := os.Lstat(destination); err == nil {
			var rmErr error
			if dstLstat.IsDir() && !isLinkOrJunction(destination, dstLstat) {
				rmErr = os.RemoveAll(destination)
			} else {
				rmErr = os.Remove(destination)
			}
			if rmErr != nil {
				return ctx.PostFailure(fmt.Sprintf("Failed to copy '%s' to '%s'. %v", source, destination, rmErr), nil)
			}
		}

		if err := copyDir(source, destination); err != nil {
			return ctx.PostFailure(fmt.Sprintf("Failed to copy '%s' to '%s'. %v", source, destination, err), nil)
		}
	} else {
		target := destination
		if dstInfo, err := os.Stat(destination); err == nil {
			if dstInfo.IsDir() {
				target = filepath.Join(destination, filepath.Base(source))
				if targetInfo, tErr := os.Stat(target); tErr == nil {
					if os.SameFile(srcInfo, targetInfo) {
						return ctx.PostFailure(
							fmt.Sprintf(
								"Failed to copy '%s' to '%s'. Source and destination are the same file.",
								source,
								destination,
							),
							nil,
						)
					}
					if !overwrite {
						return ctx.PostFailure(
							fmt.Sprintf(
								"Failed to copy '%s' to '%s'. Destination path already exists and overwrite option is not set.",
								source,
								destination,
							),
							nil,
						)
					}
				}
			} else if os.SameFile(srcInfo, dstInfo) {
				return ctx.PostFailure(
					fmt.Sprintf(
						"Failed to copy '%s' to '%s'. Source and destination are the same file.",
						source,
						destination,
					),
					nil,
				)
			}
		}

		if err := copyFile(source, target); err != nil {
			return ctx.PostFailure(fmt.Sprintf("Failed to copy '%s' to '%s'. %v", source, destination, err), nil)
		}
	}

	return ctx.PostSuccess(fmt.Sprintf("Copied '%s' to '%s'.", source, destination), nil, nil)
}

func resolveRealPath(p string) (string, error) {
	abs, err := filepath.Abs(p)
	if err != nil {
		return "", err
	}
	if resolved, err := filepath.EvalSymlinks(abs); err == nil {
		return filepath.Clean(resolved), nil
	}
	// Resolve the deepest existing ancestor when p does not exist yet.
	var tail []string
	cur := abs
	for {
		parent := filepath.Dir(cur)
		if parent == cur {
			return filepath.Clean(abs), nil
		}
		tail = append([]string{filepath.Base(cur)}, tail...)
		cur = parent
		if resolved, err := filepath.EvalSymlinks(cur); err == nil {
			parts := append([]string{resolved}, tail...)
			return filepath.Clean(filepath.Join(parts...)), nil
		}
	}
}

func pathsOverlap(a, b string) bool {
	if runtime.GOOS == "windows" {
		a = strings.ToLower(a)
		b = strings.ToLower(b)
	}
	return isSameOrSubpath(a, b) || isSameOrSubpath(b, a)
}

func isSameOrSubpath(base, target string) bool {
	rel, err := filepath.Rel(base, target)
	if err != nil {
		return false
	}
	if rel == "." {
		return true
	}
	return rel != ".." && !strings.HasPrefix(rel, ".."+string(filepath.Separator))
}

func copyFile(src, dst string) error {
	srcInfo, err := os.Stat(src)
	if err != nil {
		return err
	}
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()

	out, err := os.OpenFile(dst, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, srcInfo.Mode().Perm())
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, in); err != nil {
		out.Close()
		return err
	}
	if err := out.Close(); err != nil {
		return err
	}
	_ = os.Chtimes(dst, srcInfo.ModTime(), srcInfo.ModTime())
	return nil
}

func copyDir(src, dst string) error {
	srcInfo, err := os.Stat(src)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(dst, srcInfo.Mode().Perm()); err != nil {
		return err
	}

	entries, err := os.ReadDir(src)
	if err != nil {
		return err
	}
	for _, entry := range entries {
		srcPath := filepath.Join(src, entry.Name())
		dstPath := filepath.Join(dst, entry.Name())

		info, err := os.Lstat(srcPath)
		if err != nil {
			return err
		}
		if isLinkOrJunction(srcPath, info) {
			linkTarget, err := os.Readlink(srcPath)
			if err != nil {
				return err
			}
			if err := os.Symlink(linkTarget, dstPath); err != nil {
				return err
			}
		} else if info.IsDir() {
			if err := copyDir(srcPath, dstPath); err != nil {
				return err
			}
		} else {
			if err := copyFile(srcPath, dstPath); err != nil {
				return err
			}
		}
	}
	return nil
}

func init() {
	register("cp", Cp)
}

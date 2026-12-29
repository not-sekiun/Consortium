//go:build !no_tail

package capabilities

import (
	"bufio"
	"fmt"
	"io"
	"os"
	"strings"
	"unicode/utf8"
)

func Tail(ctx *Context) error {
	path, err := ctx.requiredStringArg("path")
	if err != nil {
		return err
	}
	lines, err := ctx.intArg("lines", 10)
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

	if lines < 0 {
		return ctx.PostFailure(fmt.Sprintf("Failed to read file '%s'. 'lines' must be >= 0.", path), nil)
	}

	f, err := os.Open(path)
	if err != nil {
		return ctx.PostFailure(fmt.Sprintf("Failed to read file '%s'. %v.", path, err), nil)
	}
	defer f.Close()

	info, err := f.Stat()
	if err != nil {
		return ctx.PostFailure(fmt.Sprintf("Failed to read file '%s'. %v.", path, err), nil)
	}
	if info.IsDir() {
		return ctx.PostFailure(fmt.Sprintf("Failed to read file '%s'. Path is a directory.", path), nil)
	}

	if lines == 0 {
		return ctx.PostSuccess("", nil, nil)
	}

	reader := bufio.NewReader(f)
	ring := make([]string, lines)
	count := 0
	for {
		chunk, readErr := reader.ReadBytes('\n')
		if len(chunk) > 0 {
			if !utf8.Valid(chunk) {
				return ctx.PostFailure(fmt.Sprintf("Failed to read file '%s'. Invalid UTF-8 content.", path), nil)
			}
			ring[count%lines] = string(chunk)
			count++
		}
		if readErr == io.EOF {
			break
		}
		if readErr != nil {
			return ctx.PostFailure(fmt.Sprintf("Failed to read file '%s'. %v.", path, readErr), nil)
		}
	}

	var out strings.Builder
	if count <= lines {
		for i := 0; i < count; i++ {
			out.WriteString(ring[i])
		}
	} else {
		start := count % lines
		for i := 0; i < lines; i++ {
			out.WriteString(ring[(start+i)%lines])
		}
	}

	return ctx.PostSuccess(out.String(), nil, nil)
}

func init() {
	register("tail", Tail)
}

//go:build !no_find || !no_grep

package capabilities

import (
	"bufio"
	"bytes"
	"encoding/binary"
	"io"
	"os"
	"path"
	"path/filepath"
	"strings"
	"unicode/utf16"
)

type walkEntry struct {
	Path  string
	Name  string
	Entry os.DirEntry
}

func isRealDir(entry os.DirEntry) bool {
	mode := entry.Type()
	return mode.IsDir() && mode&os.ModeSymlink == 0 && mode&os.ModeIrregular == 0
}

func entryType(entry os.DirEntry) string {
	mode := entry.Type()
	if mode&os.ModeSymlink != 0 {
		return "l"
	}
	if mode.IsDir() {
		return "d"
	}
	if mode.IsRegular() {
		return "f"
	}
	return "?"
}

// globMatch matches a single path component name against a glob pattern
// supporting *, ?, and [...] (including Python fnmatch's [!...] negation).
func globMatch(name, pattern string) bool {
	translated := strings.ReplaceAll(pattern, "[!", "[^")
	matched, err := path.Match(translated, name)
	if err != nil {
		return false
	}
	return matched
}

func matchesAnyGlob(name string, patterns []string) bool {
	for _, pat := range patterns {
		if globMatch(name, pat) {
			return true
		}
	}
	return false
}

func walkEntries(
	root string,
	maxDepth *int,
	excludeDirs []string,
	warnings *[]string,
	visit func(walkEntry),
) {
	type frame struct {
		dir   string
		depth int
	}
	stack := []frame{{dir: root, depth: 1}}
	for len(stack) > 0 {
		cur := stack[len(stack)-1]
		stack = stack[:len(stack)-1]

		if maxDepth != nil && cur.depth > *maxDepth {
			continue
		}

		entries, err := os.ReadDir(cur.dir)
		if err != nil {
			*warnings = append(*warnings, err.Error())
			continue
		}

		var subdirs []frame
		for _, entry := range entries {
			entryPath := filepath.Join(cur.dir, entry.Name())
			if isRealDir(entry) {
				if matchesAnyGlob(entry.Name(), excludeDirs) {
					continue
				}
				subdirs = append(subdirs, frame{dir: entryPath, depth: cur.depth + 1})
			}
			visit(walkEntry{
				Path:  entryPath,
				Name:  entry.Name(),
				Entry: entry,
			})
		}

		for i := len(subdirs) - 1; i >= 0; i-- {
			stack = append(stack, subdirs[i])
		}
	}
}

func stripLineEnding(s string) string {
	s = strings.TrimSuffix(s, "\n")
	s = strings.TrimSuffix(s, "\r")
	return s
}

func decodeUTF16(raw []byte, order binary.ByteOrder) string {
	n := len(raw) / 2
	u16 := make([]uint16, n)
	for i := 0; i < n; i++ {
		u16[i] = order.Uint16(raw[2*i : 2*i+2])
	}
	runes := utf16.Decode(u16)
	var b strings.Builder
	b.Grow(len(runes))
	for _, r := range runes {
		b.WriteRune(r)
	}
	if len(raw)%2 == 1 {
		b.WriteRune('\uFFFD')
	}
	return b.String()
}

// readGrepLines streams decoded lines from f, skipping binary files (files
// without a recognized BOM that contain a NUL byte in the first 8192 bytes).
// emit returns false to stop reading early.
func readGrepLines(f *os.File, emit func(lineNum int, line string) bool) error {
	br := bufio.NewReaderSize(f, 8192)
	head, peekErr := br.Peek(8192)
	if peekErr != nil && peekErr != io.EOF && peekErr != bufio.ErrBufferFull {
		return peekErr
	}

	var utf16Order binary.ByteOrder
	if bytes.HasPrefix(head, []byte{0xEF, 0xBB, 0xBF}) {
		if _, err := br.Discard(3); err != nil {
			return err
		}
	} else if bytes.HasPrefix(head, []byte{0xFF, 0xFE}) {
		if _, err := br.Discard(2); err != nil {
			return err
		}
		utf16Order = binary.LittleEndian
	} else if bytes.HasPrefix(head, []byte{0xFE, 0xFF}) {
		if _, err := br.Discard(2); err != nil {
			return err
		}
		utf16Order = binary.BigEndian
	} else if bytes.IndexByte(head, 0) >= 0 {
		return nil
	}

	if utf16Order != nil {
		raw, err := io.ReadAll(br)
		if err != nil {
			return err
		}
		text := decodeUTF16(raw, utf16Order)
		if text == "" {
			return nil
		}
		lineNum := 0
		for len(text) > 0 {
			lineNum++
			idx := strings.IndexByte(text, '\n')
			var line string
			if idx >= 0 {
				line = text[:idx]
				text = text[idx+1:]
			} else {
				line = text
				text = ""
			}
			line = strings.TrimSuffix(line, "\r")
			if !emit(lineNum, line) {
				return nil
			}
		}
		return nil
	}

	lineNum := 0
	for {
		chunk, err := br.ReadBytes('\n')
		if len(chunk) > 0 {
			lineNum++
			line := stripLineEnding(strings.ToValidUTF8(string(chunk), "\uFFFD"))
			if !emit(lineNum, line) {
				return nil
			}
		}
		if err == io.EOF {
			return nil
		}
		if err != nil {
			return err
		}
	}
}

func formatSearchMessage(outputLines []string, warnings []string) string {
	total := len(outputLines) + len(warnings)
	if total == 0 {
		return ""
	}
	parts := make([]string, 0, total)
	parts = append(parts, outputLines...)
	for _, w := range warnings {
		parts = append(parts, "warning: "+w)
	}
	return strings.Join(parts, "\n")
}

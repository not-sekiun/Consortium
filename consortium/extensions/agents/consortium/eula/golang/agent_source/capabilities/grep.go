//go:build !no_grep

package capabilities

import (
	"fmt"
	"os"
	"regexp"
	"strings"
)

func Grep(ctx *Context) error {
	pattern, err := ctx.requiredStringArg("pattern")
	if err != nil {
		return err
	}
	paths, err := ctx.stringSliceArg("paths", []string{"."})
	if err != nil {
		return err
	}
	if len(paths) == 0 {
		paths = []string{"."}
	}
	recursive, err := ctx.boolArg("recursive", false)
	if err != nil {
		return err
	}
	ignoreCase, err := ctx.boolArg("ignore_case", false)
	if err != nil {
		return err
	}
	showLineNumber, err := ctx.boolArg("line_number", false)
	if err != nil {
		return err
	}
	filesWithMatches, err := ctx.boolArg("files_with_matches", false)
	if err != nil {
		return err
	}
	countOnly, err := ctx.boolArg("count", false)
	if err != nil {
		return err
	}
	invertMatch, err := ctx.boolArg("invert_match", false)
	if err != nil {
		return err
	}
	fixedStrings, err := ctx.boolArg("fixed_strings", false)
	if err != nil {
		return err
	}
	include, err := ctx.stringSliceArg("include", nil)
	if err != nil {
		return err
	}
	excludeDirs, err := ctx.stringSliceArg("exclude_dirs", nil)
	if err != nil {
		return err
	}
	expand, err := ctx.boolArg("expand", true)
	if err != nil {
		return err
	}

	if expand {
		for i, p := range paths {
			paths[i] = expandPath(p)
		}
	}

	expr := pattern
	if fixedStrings {
		expr = regexp.QuoteMeta(pattern)
	}
	if ignoreCase {
		expr = "(?i)" + expr
	}
	re, err := regexp.Compile(expr)
	if err != nil {
		return ctx.PostFailure(
			fmt.Sprintf("Invalid regular expression '%s': %v", pattern, err),
			nil,
		)
	}

	showName := recursive || len(paths) > 1
	warnings := make([]string, 0)
	targets := make([]string, 0)

	for _, p := range paths {
		info, statErr := os.Stat(p)
		if statErr != nil || !info.IsDir() {
			targets = append(targets, p)
			continue
		}
		if !recursive {
			warnings = append(warnings, fmt.Sprintf("%s: is a directory (use recursive)", p))
			continue
		}
		walkEntries(p, nil, excludeDirs, &warnings, func(item walkEntry) {
			if entryType(item.Entry) != "f" {
				return
			}
			if len(include) > 0 && !matchesAnyGlob(item.Name, include) {
				return
			}
			targets = append(targets, item.Path)
		})
	}

	outputLines := make([]string, 0)
	matches := make([]map[string]any, 0)

	for _, target := range targets {
		f, openErr := os.Open(target)
		if openErr != nil {
			warnings = append(warnings, openErr.Error())
			continue
		}

		prefix := ""
		if showName {
			prefix = target + ":"
		}
		count := 0
		fileMatched := false

		readErr := readGrepLines(f, func(lineNum int, line string) bool {
			if re.MatchString(line) == invertMatch {
				return true
			}
			count++
			if filesWithMatches {
				outputLines = append(outputLines, target)
				matches = append(matches, map[string]any{"path": target})
				fileMatched = true
				return false
			}
			if !countOnly {
				linePrefix := ""
				if showLineNumber {
					linePrefix = fmt.Sprintf("%d:", lineNum)
				}
				outputLines = append(outputLines, prefix+linePrefix+line)
				matches = append(matches, map[string]any{
					"path":        target,
					"line_number": lineNum,
					"line":        line,
				})
			}
			return true
		})
		_ = f.Close()

		if readErr != nil {
			warnings = append(warnings, readErr.Error())
			continue
		}

		if countOnly && !filesWithMatches && !fileMatched {
			outputLines = append(outputLines, fmt.Sprintf("%s%d", prefix, count))
			matches = append(matches, map[string]any{
				"path":  target,
				"count": count,
			})
		}
	}

	if len(warnings) > 0 && len(outputLines) == 0 {
		return ctx.PostFailure(
			strings.Join(warnings, "\n"),
			map[string]any{"matches": matches, "warnings": warnings},
		)
	}

	return ctx.PostSuccess(
		formatSearchMessage(outputLines, warnings),
		map[string]any{"matches": matches, "warnings": warnings},
		nil,
	)
}

func init() {
	register("grep", Grep)
}

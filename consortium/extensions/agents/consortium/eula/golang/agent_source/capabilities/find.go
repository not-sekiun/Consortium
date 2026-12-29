//go:build !no_find

package capabilities

import (
	"fmt"
	"path/filepath"
	"regexp"
	"strings"
)

func Find(ctx *Context) error {
	paths, err := ctx.stringSliceArg("paths", []string{"."})
	if err != nil {
		return err
	}
	if len(paths) == 0 {
		paths = []string{"."}
	}
	namePat, err := ctx.optionalStringArg("name")
	if err != nil {
		return err
	}
	regexPat, err := ctx.optionalStringArg("regex")
	if err != nil {
		return err
	}
	ignoreCase, err := ctx.boolArg("ignore_case", false)
	if err != nil {
		return err
	}
	typeFilter, err := ctx.optionalStringArg("type")
	if err != nil {
		return err
	}
	maxDepth, err := ctx.optionalIntArg("max_depth")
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

	var re *regexp.Regexp
	if regexPat != nil {
		expr := *regexPat
		if ignoreCase {
			expr = "(?i)" + expr
		}
		re, err = regexp.Compile(expr)
		if err != nil {
			return ctx.PostFailure(
				fmt.Sprintf("Invalid regular expression '%s': %v", *regexPat, err),
				nil,
			)
		}
	}

	matches := make([]string, 0)
	warnings := make([]string, 0)
	for _, root := range paths {
		walkEntries(root, maxDepth, excludeDirs, &warnings, func(item walkEntry) {
			if typeFilter != nil && *typeFilter != "" && entryType(item.Entry) != *typeFilter {
				return
			}
			if namePat != nil {
				entryName, pat := item.Name, *namePat
				if ignoreCase {
					entryName = strings.ToLower(entryName)
					pat = strings.ToLower(pat)
				}
				if !globMatch(entryName, pat) {
					return
				}
			}
			if re != nil && !re.MatchString(filepath.ToSlash(item.Path)) {
				return
			}
			matches = append(matches, item.Path)
		})
	}

	if len(warnings) > 0 && len(matches) == 0 {
		return ctx.PostFailure(
			strings.Join(warnings, "\n"),
			map[string]any{"matches": matches, "warnings": warnings},
		)
	}

	return ctx.PostSuccess(
		formatSearchMessage(matches, warnings),
		map[string]any{"matches": matches, "warnings": warnings},
		nil,
	)
}

func init() {
	register("find", Find)
}

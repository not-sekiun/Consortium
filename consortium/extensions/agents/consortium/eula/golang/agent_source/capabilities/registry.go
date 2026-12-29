package capabilities

var registry = map[string]HandlerFunc{}

func register(name string, fn HandlerFunc) {
	registry[name] = fn
}

// Registered returns a copy of all compiled-in capability handlers.
func Registered() map[string]HandlerFunc {
	out := make(map[string]HandlerFunc, len(registry))
	for k, v := range registry {
		out[k] = v
	}
	return out
}

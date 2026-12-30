## v0.1.0a1 (2027-01-01)

The first release of Consortium: a collaborative, extensible, language-and-protocol agnostic C2 framework built for the agentic era.

This is an **alpha**. Anything can change between releases without a migration path, some features are incomplete, and parts of the documentation are still being written. Current features include:

- **Shared server:** several operators work on one server at the same time, each with their own account. Roles and permissions decide what an account can do, and live events keep every client up to date.
- **Interactive client:** a terminal client with tab completion, aliases and resource files that can stay logged in to several servers at once.
- **Agentic harness (prototype):** work with an LLM of your choice next to the server. Permission rules and approval prompts control what it can do, and an audit log records the decisions.
- **Extensions:** add your own listeners, agents, agent handlers, plugins and event hooks. The `consortium extension` command creates, installs and manages them.
- **Included extensions:** HTTP and WebSocket listeners, the Eula agent in Python and Go, five plugins (among them persistence, a repository web UI and an MCP server) and two event hooks. Some are off by default.
- **Remote providers:** run listeners and agent generators in another language or on another host over gRPC. Off by default.
- **APIs:** drive the server over REST and WebSockets, or from Python with `consortium.api`.

To get started, see the [installation guide](https://not-sekiun.github.io/Consortium/getting-started/installation/) and the [quick start](https://not-sekiun.github.io/Consortium/getting-started/quick-start/).

Happy new year! 🎉

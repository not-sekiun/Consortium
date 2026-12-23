# App service redesign

**Status:** approved and built. All four delivery steps are done.
**Covers:** how the server accepts HTTP and WebSocket requests, and how extensions add their
own endpoints.

## Summary

Extension endpoints are checked in one place and routed in another. The login and running
checks are HTTP-only middleware that guess where a request will go, and then FastAPI routes
it. When the two disagree, or the request is a WebSocket, those checks are skipped.

This proposal puts **one dispatcher** in front of the API. It works out which extension owns
a request once, checks it, and passes it on. HTTP and WebSockets take the same path.

`include_router()`, `mount()` and `auth` stay as they are for extension authors.

## Why change it

Each of these was reproduced on the running server.

| # | Problem today | Severity |
|---|---|---|
| 1 | WebSockets on extension endpoints skip login, even with `auth="required"`, and connect while the plugin is stopped. | High |
| 2 | WebSockets skip the host allow and deny lists, including on the server's own `/api/ws/events` (which still needs a valid ticket). | Fixed in `ed19cf1b` |
| 3 | One open streaming response blocks shutdown with no time limit. | Medium |
| 4 | One extension's failing lifespan, or a route it adds late, stops the whole server from starting. | Medium |
| 5 | `START_SERVER` is emitted even when the port is taken and the server never starts. | Medium |
| 6 | Mounting `/ui` before `/ui/api` makes `/ui/api` unreachable, with no error. | Medium |
| 7 | Extensions can reach every server service through `get_app()` and `request.app`. | Design |

No bundled extension has a WebSocket endpoint, so problem 1 affects only extensions that add
one. Problem 2 affected the server itself, so it was fixed first, on its own.

In the diagrams, red marks a problem and green marks what is new.

## Change 1: one path for every request

### Today

```mermaid
flowchart TB
    http([HTTP request]) --> hosts[Host lists]
    ws([WebSocket]) --> hosts
    hosts -->|"HTTP"| login["Login<br/>guesses the route"]
    login --> running["Extension running?<br/>guesses the route again"]
    running --> router["FastAPI<br/>picks the real route"]
    hosts -->|"WebSockets skip both checks"| router
    router --> api[Server API]
    router --> ext[Extension endpoint]

    classDef bad fill:#fde2e1,stroke:#b42318,color:#1f1f1f
    class login,running bad
    linkStyle 5 stroke:#b42318,stroke-width:3px
```

### Proposed

```mermaid
flowchart TB
    http([HTTP request]) --> hosts[Host lists]
    ws([WebSocket]) --> hosts
    hosts --> dispatcher{"Dispatcher<br/>who owns this path?"}
    dispatcher -->|"no extension"| api["Server API<br/>login as today"]
    dispatcher -->|"an extension"| login[Login, if required]
    login --> running[Extension running?]
    running --> ext[Extension endpoint]

    classDef new fill:#dcf3e4,stroke:#18794e,color:#1f1f1f
    class dispatcher,login,running new
```

**How:** the dispatcher keeps a table of path to extension. The longest matching path wins,
so `/ui/api` beats `/ui` whatever order they were registered in.

It is installed as a middleware of the server's app, inside the request log and the host
lists and outside everything else. Unlike the checks it replaces, it does not pass an
extension's request on for FastAPI to route: each registration has a small app of its own,
and the dispatcher calls it directly.

**Why it fixes the problems:** nothing guesses any more, because the lookup that decides the
checks also decides the destination (6). WebSockets have no way around it (1). A refused
request gets `401` or `503`; a refused WebSocket is closed.

## Change 2: each part owns one thing

### Today

```mermaid
flowchart LR
    server[Server] --> app
    subgraph app [AppService]
        direction TB
        a1[Registrations]
        a2[Route conflict checks]
        a3[Login policy lookup]
        a4[Lifespans]
        a5[Running Uvicorn]
        a6[Shutdown flag]
    end
    ext[Extension] -->|"include_router, mount"| app
    ext -->|"get_app()"| full["Whole FastAPI app<br/>and every server service"]

    classDef bad fill:#fde2e1,stroke:#b42318,color:#1f1f1f
    class full bad
```

### Proposed

```mermaid
flowchart LR
    server["Server<br/>port, Uvicorn, shutdown limit"] --> dispatcher["Dispatcher<br/>routing and checks"]
    dispatcher -->|"reads the table"| app["AppService<br/>registrations and lifespans"]
    ext[Extension] -->|"include_router, mount"| app
    ext -->|"API schema, call the API"| dispatcher

    classDef new fill:#dcf3e4,stroke:#18794e,color:#1f1f1f
    class server,dispatcher new
```

**How:** running Uvicorn moves into `Server`. The dispatcher takes over routing and
checks. `AppService` keeps only what extensions registered.

**Why:** each part can be understood and tested alone. `get_app()` is replaced by the two
things its only user, the MCP plugin, needs: the API schema (`get_openapi_schema()`) and a way
to call the API (`call_api()`) (7).
This is a cleaner interface, not a security barrier: extensions are trusted code running in
the server's process.

## Change 3: startup that fails early and in one place

### Today

```mermaid
flowchart LR
    load[Load extensions] --> freeze[Attach routes] --> event([START_SERVER]) --> life[Run lifespans] --> port[Claim port] --> serve[Serve]
    freeze -.->|"late route"| dead[Server stops]
    life -.->|"any failure"| dead
    port -.->|"port taken"| dead

    classDef bad fill:#fde2e1,stroke:#b42318,color:#1f1f1f
    class dead,event bad
```

### Proposed

```mermaid
flowchart LR
    port[Check port] --> load[Load extensions] --> life[Run lifespans] --> serve[Serve] --> event([START_SERVER])
    port -.->|"port taken"| dead["Server stops<br/>before loading anything"]
    life -.->|"one fails"| skip["Only that mount<br/>returns 503"]

    classDef new fill:#dcf3e4,stroke:#18794e,color:#1f1f1f
    class port,skip,event new
```

**How:** the server checks that its port is free first, and announces the start last. Each lifespan runs in
its own task, so one failing does not affect the rest.

**Why:** `START_SERVER` becomes true when it is emitted (5), and one bad extension no longer
takes the server down (4). A route added too late is handled the same way: only the router it
was added to returns `503`. A handler of `START_SERVER` that fails is logged, since the server
is already serving by then.

At shutdown, open requests get 5 seconds to finish and are then cancelled (3). Lifespans then
exit in reverse order, and extensions are torn down as today.

## What changes for people

| Who | Change |
|---|---|
| Operators | Host allow and deny lists apply to WebSockets (shipped). Shutdown no longer hangs on an open stream. |
| Extension authors | `START_SERVER` is emitted once the server accepts connections, and a handler that fails no longer stops the server. |
| Extension authors | WebSockets on `auth="required"` endpoints need a ticket, as `/api/ws/events` does. |
| Extension authors | The same path cannot be registered twice, even by one extension. Combine the routers instead. |
| Extension authors | In `include_router()` routes, `request.app` is no longer the server's app. Use `self.services`. |
| Extension authors | `get_app()` is replaced by `get_openapi_schema()` and `call_api()`, and `is_shutting_down` is removed (nothing uses it). |
| API clients | Nothing: the API schema is unchanged. |

## Evidence

A throwaway prototype was run with the server's real API behind it:

- WebSockets without credentials were refused, and accepted with a ticket.
- `/ui/api` was reached when registered after `/ui`.
- A failing lifespan affected only its own mount.
- The generated API schema was identical to today's.
- A taken port was reported before anything loaded.
- The real MCP plugin served its tools and called another extension's endpoint.
- An open stream ended at the time limit, and lifespans still exited (tested on today's server
  with a 2 second limit).

The prototype used stand-ins for the login and ticket checks. Wiring in the real ones is part
of the work.

## Alternatives

- **Patch the middleware to cover WebSockets.** Smaller, and fixes problem 1. It keeps
  the duplicated routing that caused it, and none of the rest improves.
- **Give each extension its own port.** Strong separation, but operators would have more ports
  to open and secure, and the Web UI and MCP would move.

## Delivery

Four commits, each passing the full suite. Every problem above gets a test that fails on
today's code.

1. Host lists apply to WebSockets. **Done** in `ed19cf1b`.
2. The dispatcher replaces the login and running middleware for extension endpoints. **Done.**
3. The new startup and shutdown order, with isolated lifespans. **Done.**
4. The extension interface, the MCP plugin and the docs. **Done.**

**Not included:** unloading and reloading extensions that serve HTTP while the server runs.
That is a separate roadmap item. The path table and per-extension lifespans are its first two
steps.

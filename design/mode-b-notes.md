# Notes: do we need Mode B?

Status: Mode B was dropped on 2026-12-25 and is out of the spec. The `create_generator` flag
is left out of the first version. The blockers this refers to, and how each was settled, are in
section 4.0 of `remote-grpc-generators.md`.

## The question

Mode B lets a remote worker register a generator directly instead of a template. The worry
behind it: writing a template might mean the worker has to manage several generators, when
all the author wants is to write one generator, fire it up and use it.

## What the simulation showed

`mode-b-simulation.py` runs a worker written three ways against an in-memory stand-in for
the gRPC stream, with no SDK (`python design/mode-b-simulation.py`).

- The worker never manages generators in any version. The server holds them. The worker is
  only told "start build 7 with these parameters".
- All three workers are 6 lines, plus the same 7-line build runner and the author's build
  function. The template worker keeps a dict of builds by ID, the Mode B worker keeps one.

| | Template | Mode B | Template + `create_generator` |
|---|---|---|---|
| Generator ready on connect | no, the operator creates it | yes | yes |
| Second config of the same worker | yes | no | yes |
| Works after a worker restart | yes (1) | yes | yes (1) |
| Extra server work | none | hidden templates, auto-remove, rebinding | create one if none exists |

(1) The simulated server finds the template by label on each start. The spec does not:
that is blocker 3.

## Suggestion

Add a `create_generator` flag to `RegisterTemplate`: when it is set and no
generator exists for that template label, the server creates one.

What the flag costs:

- Parallel builds: a template can have several generators, so two builds can reach a worker
  at once. A worker that does one at a time must be able to refuse the second (the
  `StartBuild` refusal of blocker 4).
- Required options: the worker must send values for them when it registers, or the server
  cannot create the generator. Mode B has the same problem.
- Leftovers: an unused generator stays listed as offline after the worker disconnects, and
  keeps its old parameters if the worker's defaults change. The operator deletes it.

The flag brings back the circular dependency (blocker 1), because registering would create
a generator. Letting `AgentTemplatesService` hold the remote templates, with the
provider service adding them there, does.

## Not covered

The simulation only tests the shape of the protocol. Uploads, heartbeats and reconnecting
are left out, and are the same in every version. A small SDK could reduce any of the workers
to the build function.

## If the flag is added later

Decide whether the generator is only ready on connect, or also starts its first build by itself.

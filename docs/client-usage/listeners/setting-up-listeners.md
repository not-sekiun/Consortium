# Setting Up Listeners

Listeners are the persistent, server side network components that agents connect
through. The **Listeners** interpreter (prompt `Consortium (Listeners)`) is where you
view listener templates, create listeners from them, and manage the lifecycle of running
listeners.

Switch into it from any connected interpreter with the `listeners` command.

## Listener templates versus listeners

There are two related concepts:

- A **listener template** is a reusable definition that describes a kind of listener and
  the options needed to configure one. Templates are loaded on the server from listener
  profiles. See the
  framework [Listeners Overview](../../framework-api/listeners/listeners-overview.md)
  for how they are authored.
- A **listener** is a concrete, running instance created from a template with a specific
  set of option values.

You do not create listener templates from the client: you create listeners *from*
templates. Configuring a template and producing a listener happens in the "use listener
template" context, covered in [Using Listener Templates](using-listener-templates.md).

## The listeners interpreter

On entry, the Listeners interpreter prints all current listeners and all available
listener templates. The session's completion store subscribes to listener events in the
background and lazily refetches completion data when listeners change, so tab completion
stays current without a manual refresh. Run `list` whenever you want to print an updated
table of listeners.

Commands available here:

| Command                                              | Description                                                     |
|------------------------------------------------------|-----------------------------------------------------------------|
| `list`                                               | List all listeners                                              |
| `template list`                                      | List all listener templates                                     |
| `template info <template_id>`                        | Show details of a listener template                             |
| `use <template_id>`                                  | Enter the template's context to configure and create a listener |
| `info <listener_id>`                                 | Show details of a listener                                      |
| `start <listener_id>`                                | Start a non running listener                                    |
| `stop <listener_id>`                                 | Stop a running listener                                         |
| `cancel <listener_id>`                               | Cancel a listener                                               |
| `update <listener_id> <param> <value> [<value> ...]` | Update a non-running listener's parameters                      |
| `rename <listener_id> <name>`                        | Rename an existing listener                                     |
| `describe <listener_id> <description>`               | Change an existing listener's description                       |
| `delete [--yes] <listener_id>`                       | Delete a non-running listener                                   |

`delete` asks for confirmation if agents are connected through the listener. Pass `--yes` to
skip the question.

Listener IDs, template IDs, and (for `update`) parameter names all tab complete.

`rename` and `describe` act on a listener that already exists. To choose the name and
description a listener is *born* with, pass `-n/--name` and `-d/--description` to the
`create` command inside the template's context. See
[Using Listener Templates](using-listener-templates.md#naming-the-listener).

## The typical workflow

1. Enter the Listeners interpreter with `listeners`.
2. Browse the available templates with `template list`, and inspect one with
   `template info <template_id>`.
3. Enter its context with `use <template_id>` to configure options and create a
   listener. This is described
   in [Using Listener Templates](using-listener-templates.md).
4. Back in the Listeners interpreter, confirm the listener is running with `list` and
   `info <listener_id>`.

<div data-asciinema-cast="demos/listeners_workflow_demo.cast"></div>

## Managing listeners

Once a listener exists you control its lifecycle directly:

```text
start <listener_id>                              # start a non-running listener
stop <listener_id>                               # stop a running listener
update <listener_id> <param> <value> [<value> ...]  # update a non-running listener
cancel <listener_id>                             # forcefully cancel a running listener
delete <listener_id>                             # delete a non-running listener
```

When a listener completes or fails by itself, the client announces it at any connected
prompt. Every connected operator sees this for every listener, whoever started it. Run
`info <listener_id>` for the details.

Stop a listener before updating or deleting it. Parameter values use the same typing
rules as template options: annotate an individual value (for example `8443:int`) or use
`-t/--value-type` for every value. Run `update --help-full` for detailed examples.

A listener's compatible agent templates produce the agents that can connect through it. When
you move on to producing agents, the agent template you use must declare a compatible
listener type.
See [Using Agent Templates](../agent-generators/using-agent-templates.md).

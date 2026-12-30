# Using Agent Templates

Running `use <template_id>` from the
[Generators interpreter](setting-up-agent-generators.md) enters the **use agent
template**
context. The prompt changes to show which template you are configuring, for example:

```text
Consortium (Generators: 'my_http_agent' (a1b2c3d4-...))
❯
```

In this context you set the template's options and then create an agent generator from
them. Each option starts at its default value, and your changes are held locally until
you
run `create`.

## Working with options

| Command                                | Description                                                  |
|----------------------------------------|--------------------------------------------------------------|
| `option list [--modified] [--missing]` | List the template's options and their current values         |
| `option list --filter <text>`          | List the options with this text in their name or description |
| `option list --verbose`                | Also show each option's description                          |
| `option info <option> [--raw]`         | Show details of a single option                              |
| `set`                                  | Browse and edit options interactively                        |
| `set <option>`                         | Edit an option's value interactively                         |
| `set <option> <value> [<value> ...]`   | Set an option's value                                        |
| `unset <option>`                       | Clear an option's value                                      |
| `reset <option>`                       | Reset an option back to its default value                    |
| `reset --all`                          | Reset every option, after asking for confirmation            |
| `undo`                                 | Undo the last change to the options                          |
| `create [-n <name>] [-d <desc>]`       | Create an agent generator from the current option values     |
| `template list`                        | List all agent templates                                     |
| `template info`                        | Show details of the current template                         |
| `generators`                           | Return to the Generators interpreter                         |

Option names and choice values tab complete, showing each option's type and current value.
In an interactive terminal, running `set` with no arguments opens an inline option
browser, and running `set <option>` opens an editor for that option: a searchable selector
for choices, a line to type on for text and numbers, and a list of entries to add, edit,
delete and search for lists and dictionaries. The editor checks a value as you type it, and
shows its keys at the bottom. `Enter` applies the value and `Esc` leaves it as it was. In
resource files and non-interactive input, always pass explicit values.

Values are typed according to each option's expected value type: use
`option info <option>` to see the type, constraints, and examples (`--raw` shows the
option model as sent by the server). Run `set --help` for the value type specification
or `set --help-full` for detailed examples, including lists, dictionaries, choices,
inline type annotations, and `-t/--value-type`.

`option list` shows whether each option is required. A required option without a value has the
status `Missing` and is listed first.

`option list --modified` lists the options whose value is not the default, and
`option list --missing` the required ones that still need a value. With both, it lists the
options that are either one.

`undo` takes back the last change made with `set`, `unset` or `reset`, and `reset --all`
counts as one change. Run it again to undo the change before that. The changes are forgotten
when you leave the template. `reset --all` asks for confirmation when you type it, and runs
without asking in a resource file.

The `option` and `template` commands group their sub-commands, and each sub-command
carries its own help, for example `option info --help`.

## Compatible listeners

An agent template declares the listener types it can connect through. Make sure a
compatible listener is running before you deliver the agent, otherwise it will have
nothing
to connect back to. See [Setting Up Listeners](../listeners/setting-up-listeners.md).

## Naming the generator

A generator's name and description are **display metadata**, not template options. They
are never derived from the values you `set`: a generator is either given an explicit
name or has a random human-readable one generated for it at creation time.

Give them on the `create` command itself with `-n/--name` and `-d/--description`:

```text
create -n "Recon dropper build"                          # the created generator carries this name
create -n "Recon dropper build" -d "for the file server" # name and description
create                                                   # omit both: a random name is generated
```

Because these are metadata rather than options, a template is still free to declare an
ordinary option literally called `name` or `description`. Such an option is set with
`set name <value>` like any other and has nothing to do with the generator's display
name: the two never interact.

Changing the name or description of a generator that already exists is a different
operation, done from the [Generators interpreter](setting-up-agent-generators.md) with
`rename <agent_generator_id> <name>` and `describe <agent_generator_id> <description>`.
Both remain available here, so you can adjust an existing generator without leaving the
template's context.

## Creating the generator

Once the options are configured, `create` produces the generator. By default the new
generator is also started immediately, which produces its payload. Pass `--no-start` to
create it in a stopped state so you can start it later from the Generators interpreter.

```text
create            # create the generator and start it
create --no-start # create the generator without starting it
```

## End to end example

```text
generators                      # enter the Generators interpreter
template list                   # find the template you want
use a1b2c3d4                    # enter the template's context
option list                     # review the configurable options
set callback_host 10.0.0.5      # configure options as needed
set callback_port 8443
create -n "Recon dropper build" # create and start the generator, naming it (name optional)
generators                      # return to the Generators interpreter
payload list                    # find the produced payload
```

With a payload produced, download it and deliver it to a target. See
[Managing Payloads](../resource-management/managing-payloads.md).

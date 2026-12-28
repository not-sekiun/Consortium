# Docs demos

Records the terminal demos in the docs. Each one runs the real client against a real server in
throwaway Docker containers without internet access, so nothing of your machine is in a
recording. It needs Docker and nothing else.

```shell
uv run tools/docs_demos/record.py                                # record every demo
uv run tools/docs_demos/record.py listeners_workflow aliases     # only these
uv run tools/docs_demos/record.py --no-build listeners_workflow  # only a tape has changed
```

Without `--no-build` the images are built from the working tree first, so run it like that after
a change to the client. All demos take about three minutes. A demo that fails prints the step it
stopped at and the screen, and keeps its old recording.

## Files

| File | Purpose |
|---|---|
| `docs/demos/<name>_demo.caster` | The tape: what is typed, and when. [`asciinema_caster.py`](../asciinema_caster.py) documents the syntax |
| `docs/demos/<name>_demo.cast` | The recording. Generated, so change the tape instead |
| `record.py` | Starts the containers of each demo. `DEMOS` lists the demos and what has to exist before each |
| `seed.py` | Creates the listener, payload and agent that a demo starts with |
| `client_config.yaml` | The client configuration in the containers |
| `console_plugin/` | A plugin that opens a channel, as no bundled extension does |
| `docs/stylesheets/terminal-demos.css` | The player's colors |

The lab has a server called `c2` with the client in the same container, and for some demos an
agent on `web-01` and a second server called `staging`.

## Adding a demo

1. Write `docs/demos/<name>_demo.caster`. Copy one that is close to it: most start in the client
   with a clear screen, and `first_login` starts in a shell.
2. Add `<name>` to `DEMOS` in `record.py`, and record it.
3. Add it to a page. It plays once when it is scrolled into view and stays on the last frame.
   Set `data-autoplay` to `"false"` to wait for a click instead:

   ```html
   <div data-asciinema-cast="demos/<name>_demo.cast"></div>
   ```

4. Look at it with `uv run --group docs zensical serve`.

## Writing tapes

- IDs are different in every run. Complete them with `Tab`, once for the first in the list and
  twice for the second.
- `Sleep 0.5` before `Enter`, so that a viewer can read the command before its output appears, and
  `Sleep 0.7` after completing an ID.
- After a command that takes time, `Wait` for text that is not on the screen yet. A `Sleep` alone
  records nonsense when the machine is slow.
- Keep tapes at 100 by 30, which is readable at the width of a docs page. `clear` before output
  that would push the command off the screen.
- Do not show the host: `uname`, for example, prints its kernel.

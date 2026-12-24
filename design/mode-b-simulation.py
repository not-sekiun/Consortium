# ruff: noqa: E731, E741
# Fake gRPC: each connection is two in-memory queues. Compares a worker written against
# "register a template" (A), "register a generator" (B), and A plus create_generator (C).
import asyncio
import inspect
import itertools
from types import SimpleNamespace as Msg


class Stream:
    def __init__(self):
        self.up, self.down, self.open = asyncio.Queue(), asyncio.Queue(), True

    async def send(self, kind, **kw):
        await self.up.put(Msg(kind=kind, **kw))

    async def commands(self):
        while (m := await self.down.get()) is not None:
            yield m

    async def close(self):
        self.open = False
        await self.up.put(None)
        await self.down.put(None)


async def build(parameters, step):  # the author's real work, identical everywhere
    await step("render")
    await asyncio.sleep(0.02)
    await step("store")
    return f"HOST={parameters['host']}".encode()


# ---- workers, raw stream, no SDK
async def run_build(stream, m):
    async def step(name):
        await stream.send("step", build_id=m.build_id, name=name)

    try:
        await stream.send(
            "finished", build_id=m.build_id, payload=await build(m.parameters, step)
        )
    except Exception as e:
        await stream.send("failed", build_id=m.build_id, error=str(e))


async def worker_a(stream):
    await stream.send(
        "register_template", label="acme.agents.recon", options={"host": "10.0.0.5"}
    )
    builds = {}
    async for m in stream.commands():
        if m.kind == "start":
            builds[m.build_id] = asyncio.create_task(run_build(stream, m))
        elif m.kind == "cancel" and m.build_id in builds:
            builds[m.build_id].cancel()


async def worker_b(stream):
    await stream.send(
        "register_generator", label="acme.agents.recon", options={"host": "10.0.0.5"}
    )
    current = None
    async for m in stream.commands():
        if m.kind == "start":
            current = asyncio.create_task(run_build(stream, m))
        elif m.kind == "cancel" and current:
            current.cancel()


async def worker_c(stream):
    await stream.send(
        "register_template",
        label="acme.agents.recon",
        options={"host": "10.0.0.5"},
        create_generator=True,
    )
    builds = {}
    async for m in stream.commands():
        if m.kind == "start":
            builds[m.build_id] = asyncio.create_task(run_build(stream, m))
        elif m.kind == "cancel" and m.build_id in builds:
            builds[m.build_id].cancel()


# ---- server
ids = itertools.count(1)


class Generator:
    def __init__(self, server, label, parameters):
        self.server, self.label, self.parameters = server, label, parameters
        self.state, self.steps, self.payload, self.build_count = "IDLE", [], None, 0

    async def start(self):
        t = self.server.templates.get(self.label)  # looked up by label on each start
        if t is None:
            raise RuntimeError("provider is disconnected")
        if self.state == "RUNNING":
            raise RuntimeError("already running")
        self.state, self.steps, self.payload = "RUNNING", [], None
        self.build_count += 1
        self.build_id = next(ids)
        self.done = asyncio.Event()
        self.server.builds[self.build_id] = (self, t.stream)
        await t.stream.down.put(
            Msg(kind="start", build_id=self.build_id, parameters=self.parameters)
        )

    def settle(self, state):
        self.state = state
        self.server.builds.pop(self.build_id)
        self.done.set()


class Server:
    def __init__(self):
        self.templates, self.generators, self.builds = {}, [], {}

    def visible(self):
        return [l for l, t in self.templates.items() if not t.hidden]

    def create(self, label, **p):
        g = Generator(self, label, {**self.templates[label].options, **p})
        self.generators.append(g)
        return g

    async def serve(self, stream):
        while (m := await stream.up.get()) is not None:
            if m.kind == "register_template":
                self.on_template(stream, m)
            elif m.kind == "register_generator":
                self.on_generator(stream, m)
            else:
                self.on_build(m)
        self.on_disconnect(stream)

    def on_build(self, m):
        g, _ = self.builds.get(m.build_id, (None, None))
        if g is None:
            return
        if m.kind == "step":
            g.steps.append(m.name)
        elif m.kind == "finished":
            g.payload = m.payload
            g.settle("COMPLETED")
        elif m.kind == "failed":
            g.settle("ERRORED")

    def on_template(self, stream, m):
        self.templates[m.label] = Msg(stream=stream, options=m.options, hidden=False)
        if getattr(m, "create_generator", False) and not any(
            g.label == m.label for g in self.generators
        ):
            self.create(m.label)

    def on_disconnect(self, stream):
        for g, s in list(self.builds.values()):
            if s is stream:
                g.settle("ERRORED")
        for label, t in list(self.templates.items()):
            if t.stream is stream:
                del self.templates[label]
                if t.hidden:
                    self.drop_unused(label)

    # only the spec's Mode B needs these
    def on_generator(self, stream, m):
        self.templates[m.label] = Msg(stream=stream, options=m.options, hidden=True)
        old = next((g for g in self.generators if g.label == m.label), None)
        if old is None:
            self.create(m.label)
        elif old.state != "RUNNING":
            old.parameters = dict(m.options)

    def drop_unused(self, label):
        self.generators = [
            g for g in self.generators if g.label != label or g.build_count
        ]


async def connect(server, worker):
    s = Stream()
    ts = [asyncio.create_task(server.serve(s)), asyncio.create_task(worker(s))]
    await asyncio.sleep(0.01)
    return s, ts


async def disconnect(c):
    await c[0].close()
    await asyncio.gather(*c[1])


async def finish(g):
    await asyncio.wait_for(g.done.wait(), 1)
    return g.state


async def scenario(name, worker):
    r, sv = {}, Server()
    c = await connect(sv, worker)
    r["generators right after connect"] = len(sv.generators)
    r["templates listed"] = len(sv.visible())
    g = sv.generators[0] if sv.generators else sv.create("acme.agents.recon")
    await g.start()
    r["build"] = (await finish(g), g.payload, g.steps)
    if sv.visible():
        g2 = sv.create("acme.agents.recon", host="10.0.0.9")
        await asyncio.gather(g.start(), g2.start())
        await asyncio.gather(finish(g), finish(g2))
        r["two at once"] = (g.payload, g2.payload)
    else:
        r["two at once"] = "not possible"
    await g.start()
    await asyncio.sleep(0.005)
    await disconnect(c)
    r["killed mid-build"] = g.state
    try:
        await g.start()
    except RuntimeError as e:
        r["start while offline"] = str(e)
    n = len(sv.generators)
    c = await connect(sv, worker)
    await g.start()
    r["after worker restart"] = (
        await finish(g),
        f"{len(sv.generators) - n} duplicates",
    )
    await disconnect(c)
    print(f"\n{name}")
    [print(f"  {k:32}{v}") for k, v in r.items()]


async def main():
    for n, w in (
        ("A: template", worker_a),
        ("B: generator (spec)", worker_b),
        ("C: template + create_generator", worker_c),
    ):
        await scenario(n, w)
    size = lambda *f: sum(len(inspect.getsource(x).splitlines()) for x in f)
    print(
        "\nworker lines  A",
        size(worker_a),
        " B",
        size(worker_b),
        " C",
        size(worker_c),
        " shared",
        size(build, run_build),
    )
    print(
        "server lines only B needs",
        size(Server.on_generator, Server.drop_unused),
        "+ hidden flag and its checks;  only C needs 1",
    )


asyncio.run(main())

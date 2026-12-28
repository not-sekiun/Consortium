# The normal Consortium image plus what recording needs. record.py builds and tags both.
# Debian's asciinema is version 2, whose recordings the docs' player can read. It cannot read
# version 3's.
FROM consortium-docs-demos:base

USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends asciinema tmux \
    && rm -rf /var/lib/apt/lists/*

# The made-up person and files on web-01, the machine that the demo agent runs on.
RUN useradd --create-home --shell /bin/bash deploy \
    && mkdir /home/deploy/backups \
    && printf 'host,role,address\nweb-01,web,10.20.0.11\ndb-01,database,10.20.0.12\n' \
        > /home/deploy/inventory.csv \
    && printf '#!/bin/sh\nrsync -a /srv/www/ /home/deploy/backups/\n' > /home/deploy/backup.sh \
    && chown -R deploy:deploy /home/deploy
USER consortium

# For the harness demos. The normal image leaves out the harness's dependencies.
RUN uv sync --locked --no-cache --no-dev --all-packages --group harness-ollama

# The client warns about unmounted directories when this is set, which is noise in a demo.
ENV RUNNING_IN_DOCKER= \
    LANG=C.UTF-8
RUN printf 'PS1="\\[\\e[1;32m\\]\\342\\235\\257\\[\\e[0m\\] "\n' > /home/consortium/.bashrc

# The docs start the client with `uv run`, which looks for updates that the lab cannot reach.
RUN printf 'uv() { shift; python "$@"; }\n' >> /home/consortium/.bashrc \
    && mkdir /consortium/tools \
    && printf '#!/bin/sh\napt-get update\napt-get upgrade --yes\n' > /consortium/tools/patch.sh

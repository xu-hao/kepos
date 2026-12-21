FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --user-group --create-home --shell /bin/bash runner \
    && install -d -o runner -g runner /workspace

COPY pyproject.toml /tmp/pyproject.toml
RUN python -c 'from pathlib import Path; import subprocess, sys, tomllib; deps = tomllib.loads(Path("/tmp/pyproject.toml").read_text("utf-8"))["project"]["optional-dependencies"]["dev"]; subprocess.check_call([sys.executable, "-m", "pip", "install", "--no-cache-dir", *deps])' \
    && rm -f /tmp/pyproject.toml

USER runner
WORKDIR /workspace

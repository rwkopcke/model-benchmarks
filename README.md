# Model Benchmarks

A reproducible harness for benchmarking AI coding models on Python
implementation tasks in an OpenCode multi-agent development workflow.

## Setup

Install the locked development environment with:

```sh
uv sync --locked
```

Ty 1.4.0 must already be in the uv cache. The verification gate performs no
sync and no downloads. `--locked` intentionally fails if `uv.lock` is stale.
Changes to tool versions, including the ty pin, or dependencies require
deliberate user authorization. `uv check` is experimental in uv 0.13.13.

## Verification

Run the complete development gate from the project root:

```sh
uv run --locked --no-sync --offline ruff format --check .
uv run --locked --no-sync --offline ruff check .
uv run --locked --no-sync --offline mypy
uv check --locked --no-sync --offline --ty-version 1.4.0
uv run --locked --no-sync --offline pytest -q
```

## Current limitations

This repository has completed M0 and is at milestone M1. It has no model
adapter and no candidate execution capability, and the restricted sandbox is
not yet installed or validated. Candidate-generated code must not be executed
on the host.

Generated benchmark artifacts belong in `results/`, which is excluded from
Git.

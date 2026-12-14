# Model Benchmarks

A reproducible harness for benchmarking AI coding models on Python
implementation tasks in an OpenCode multi-agent development workflow.

## Setup

Install the locked development environment with:

```sh
uv sync
```

## Verification

Run the complete development gate from the project root:

```sh
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv check
uv run pytest -q
```

## Current limitations

This repository is at milestone M0. It has no model adapter and no candidate
execution capability, and the restricted sandbox is not yet installed or
validated. Candidate-generated code must not be executed on the host.

Generated benchmark artifacts belong in `results/`, which is excluded from
Git.

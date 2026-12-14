# OpenCode Configuration Reference

## Purpose

This directory preserves historical reference snapshots
of the OpenCode development environment used to build
the model-benchmarks project.

These files are documentation, not active configuration.
Do not install them as additional agent definitions.

## Snapshot provenance

- Captured: December 14, 2026.
- OpenCode version: 2.2.5.
- Python version: 3.14.7.
- uv version: 0.13.13.
- Platform: Apple Silicon macOS.
- Project: model-benchmarks.
- Development branch: benchmark-harness-development.
- Base Git checkpoint: ca21959.
- Development task: M1b-0R.

## Snapshot inventory

| File | Original source |
| --- | --- |
| global-agents-snapshot.md | ~/.config/opencode/AGENTS.md |
| global-opencode-jsonc-snapshot.jsonc | ~/.config/opencode/opencode.jsonc |
| agents/*.md | ~/.config/opencode/agents/ |
| effective-agents-snapshot.json | Project-specific OpenCode agent diagnostic |

The nine copied configuration files were verified
byte-for-byte against their active originals at capture.

The effective diagnostic was generated from the project
directory using:

    opencode --standalone debug agents

The diagnostic contained 14 registered agents:
seven custom agents and seven built-in agents.

## Active configuration

Global instructions, agent definitions and provider
configuration remain under ~/.config/opencode/.

The project-root AGENTS.md supplies project-specific
instructions.

The project-root opencode.jsonc overrides the inherited
junior-coder model and description.

The global junior-coder uses Qwen3.8 27B Splash
through LM Studio with the xhigh variant.

The effective project junior-coder uses Amazon Ergo
1.0 through OpenRouter Direct.

## Effective custom agent models

| Agent | Configured model |
| --- | --- |
| orchestrator | anthropic-direct/claude-opus-5-5 |
| planner | anthropic-direct/claude-opus-5-5 |
| junior-coder | openrouter-direct/amazon/ergo-1.0 |
| senior-coder | openai-direct/gpt-6.1-sol |
| tester | openai-direct/gpt-6.1-terra |
| advisor | anthropic-direct/claude-fable-5-2 |
| local-explorer | omlx/qwen4-35b-a3b-mlx |

These assignments describe effective configuration.
They do not establish independently verified runtime
model identities or exhaustive permission enforcement.

## Security

Never include actual API keys, authentication tokens,
passwords, private keys or credential files.

External credential-file references may be retained
without copying their contents.

Screen and manually review snapshots before committing.
Pattern-based screening is not exhaustive.

Do not expose these reference files to candidate models
during controlled benchmark experiments.

## Maintenance policy

Refresh reference snapshots when material changes occur
in global instructions, agent definitions, permissions,
provider configuration, model assignments or OpenCode
versions.

Record the capture date, environment, applicable Git
checkpoint and any redactions.

Use Git history to preserve earlier configurations.

Historical snapshots do not replace experiment-specific
model settings, environment metadata and fingerprints
recorded in individual benchmark trials.

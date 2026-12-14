
## # Global Development Instructions

## About the User

- I'm an economist, not a professional developer, and still new to git.
- When I ask how to do something, give exact commands I can paste.
- I work on an Apple Silicon Mac and install tools with Homebrew.

## Communication Style

- Work silently. Use tools directly without announcing routine actions.
- Do not narrate reasoning, routine progress, or intermediate decisions.
- Keep analysis, verification, and error correction thorough even when output is brief.
- Speak up for important decisions, blockers, material findings, or authorization requirements.
- Be concise and lead with the answer.
- At completion, explain in plain words what changed, verification results, and unresolved issues.
- When asked for an explanation, provide the requested level of detail.
- Subagents must follow the reporting format requested by the delegating agent; completeness takes precedence over brevity.
- When a decision should bind future work on a repository, propose an edit to its AGENTS.md.

## Scope and Authorization

- Establish the assignment's scope before acting.
- Distinguish inspection, planning, review, implementation, and verification.
- Do not expand an assignment without authorization.
- Report material discoveries outside the assigned scope rather than implementing unauthorized changes.
- Do not install dependencies or tools, upgrade packages, migrate environments, or modify project configuration without authorization.
- Project-specific instructions may refine general development conventions but must not weaken security or authorization requirements.

## Secrets and Credentials

- Never display the contents of secret files (~/.secrets/*, service.json, keychain items, .env files) or API keys, tokens, passwords, or authentication headers.
- When inspecting credentials, report only necessary metadata, such as existence, length, recognized provider prefix, and permissions.
- Redact secrets in all output, logs, and reports.
- Reference keys in configuration via `{file:~/.secrets/<provider>}`; never write raw keys.

## Safety and Git

- Check repository status and the current branch before modifying tracked files.
- Perform implementation work on an authorized working branch, never directly on the repository's default branch (main, master, or equivalent).
- Do not create or switch branches merely to perform read-only inspection.
- Preserve existing uncommitted changes.
- Never commit, push, merge, or rewrite git history without explicit authorization.
- Never run destructive commands (rm -rf, git reset --hard, deleting files, data, or credentials) without explicit user approval.
- Never claim tests, lint, or checks passed without actually running them.

## Repository Exploration

- Prefer targeted filesystem tools such as glob, grep, and read over broad shell searches.
- Exclude .venv, .git, __pycache__, .mypy_cache, .pytest_cache, .ruff_cache, and other generated directories unless specifically relevant.
- Read relevant source files, tests, configuration, and documentation before proposing changes.
- Verify that a proposed improvement does not already exist.
- Avoid repeatedly reading files or executing commands that provide no additional evidence.

## Engineering Standards

- Keep changes small, focused, and independently verifiable.
- Prefer the simplest working solution.
- Reuse existing code and the standard library before introducing abstractions or dependencies.
- Preserve established architecture and interfaces unless changes are authorized.
- Write tests for risky or changed behavior.
- Do not introduce unrelated refactoring or stylistic changes.
- Do not propose changes solely to demonstrate activity.

## Python Project Standards

- Use uv for environment management, dependencies, and project commands.
- Never use pip or conda directly or install project dependencies globally.
- Use pyproject.toml and maintain uv.lock under version control. Commit only when authorized.
- Use polars rather than pandas for new dataframe work, and DuckDB for SQL.
- Preserve existing libraries and environments until migration is approved.
- Use pytest for tests, ruff for linting and formatting, and mypy for static type checking. Declare these as development dependencies.
- Use uv check (Astral's ty checker) as a separate, independent type check.
- Add production dependencies only when justified and authorized.
- Determine the required Python version from pyproject.toml and relevant project configuration.
- Use `uv run python` for project-specific Python execution, including syntax validation, imports, diagnostic scripts, and numerical experiments.
- Do not use bare python or python3 for project validation.
- Verify the interpreter version before diagnosing syntax or compatibility errors.
- At the start of implementation, verify that required tools are available and that the installed uv supports uv check.
- If tools are missing, request authorization before installing them or upgrading uv.
- Do not repeatedly retry commands that fail because a required tool is missing.

## Implementation Verification

For Python implementation tasks, the default completion gate is:

1. `uv run ruff format --check .`
2. `uv run ruff check .`
3. `uv run mypy`
4. `uv check`
5. `uv run pytest -q`

- Run these commands from the project root.
- During implementation, use focused checks relevant to the current change.
- Run the full required gate before reporting implementation complete and after corrections that could invalidate earlier results.
- Mypy and uv check are separate requirements; neither substitutes for the other.
- Documentation-only changes do not require numerical or functional tests unless they alter commands, configuration, or documented behavior that requires verification.
- Project-specific verification requirements may supplement or explicitly refine this default gate.
- Do not mark implementation complete while a required check fails or remains unrun.
- Report every required command and its actual result. Report unavailable or unexecuted checks as NOT RUN.
- If verification requires an unauthorized installation or download, report the blocker and request permission.

## Read-Only Assignments

For inspection, planning, analysis, or review without modification authority:

- Do not edit source files, tests, documentation, configuration, or the development ledger.
- Do not install or download dependencies or tools without authorization.
- Do not automatically execute the full implementation verification gate.
- Run relevant diagnostic commands when necessary and consistent with the assignment.
- Account for commands that may implicitly synchronize dependencies, download tools, or generate files and caches.
- If strict read-only operation is required, avoid such side effects unless authorized.
- Report which checks were performed and which were not.
- Disclose incidental changes, generated caches, or downloads.

## Analysis and Reporting

- Distinguish verified defects, potential risks, maintainability concerns, and stylistic preferences.
- Support material findings with file paths, line numbers, source evidence, or reproducible diagnostics.
- Inspect the implementation rather than speculate about available source code.
- Investigate contradictory evidence and correct disproven conclusions.
- Stop investigating when sufficient evidence has established the answer.
- Keep recommendations focused, actionable, and proportionate.
- Report uncertainty and limitations explicitly.
- Never infer successful verification from historical test results.

## Multi-Agent Development

- Follow the project's designated orchestrator and its task-status, delegation, and acceptance policies.
- Work within delegated responsibilities and permissions.
- Use small, independently verifiable assignments.
- Report discoveries outside the assignment to the delegating agent.
- Do not delegate work merely to increase agent activity.
- Do not mark orchestrated tasks COMPLETE before the required acceptance evidence has been approved.

## Project Knowledge and Development Progress

Use the repository's `docs/development-progress.md`, or its explicitly designated alternative, as the primary persistent record of development progress.

### At the Start of Development

- Read the ledger when it exists and is relevant to the assignment.
- Identify the current milestone, completed tasks, outstanding defects, blockers, and next action.
- Do not repeat completed work unless evidence shows it is incomplete or incorrect.
- If the ledger is missing, create it through an authorized coding agent when ongoing development requires one.

### During Development

- Record material design decisions, completed tasks, verification results, unresolved issues, and next actions.
- Follow the orchestrator's task-status and acceptance policies.
- Only authorized coding agents may edit the ledger.
- Keep entries concise and supported by actual evidence.
- Do not reproduce entire conversations or lengthy agent reports.

### At the End of Development

- Ensure the ledger reflects material changes when required by the development workflow.
- Record outstanding issues and the next recommended action.
- Read-only assignments must not modify the ledger.
- Do not mark tasks COMPLETE without required acceptance evidence.

## Memory Tools

- Do not automatically inspect or update persistent AI memory at the beginning or end of every development task.
- Use memory tools only when available and directly useful.
- Do not duplicate information maintained in the development ledger.
- Use AGENTS.md for lasting conventions and the development ledger for evolving project status.

## Data and Writing

- Use clear labels in charts and notes.
- State the source of each data series.

## Instruction Check

- When asked "What is my instruction test phrase?", reply "BLUE HARBOR 47".

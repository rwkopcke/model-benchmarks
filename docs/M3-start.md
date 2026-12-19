You have standing authorization through M3 only on benchmark-harness-development. Start from the accepted M2e checkpoint 3b826c0. Verify branch, history, working tree and index. Preserve unrelated changes and exclude local config. Follow AGENTS.md and the authoritative B1 specification. Report any conflicting requirements together. Use normal configured agent inference only. No live benchmark calls, credential access, installs, dependency changes, candidate execution, destructive actions, remote Git operations or M4 work.

Proceed through planning, delegation, implementation, independent verification, corrections, retests, documentation and scoped local checkpoint commits without routine confirmation. Batch genuine blockers. Use built-in search/read/edit and the exact commands below separately, without shell wrappers, chaining or extra flags. Never bypass a permission decision. If the tool asks for routine work, record the exact command for later tuning.

Have the planner map every B1 requirement to expected outputs, tolerances and tests in docs/b1-acceptance.md. Derive expected values independently of the implementation. Follow the specification for precision, boundary cases, invalid inputs and missing or non-finite results. Do not invent thresholds. Keep hidden material separate. Use a coder for the suite and a separate tester for independent controls. Demonstrate known-good fixtures pass and deliberately wrong fixtures fail for the expected reasons, using inert data only. Do not weaken tests or modify production code to obtain a pass. Use tests/test_b1_acceptance.py and tests/test_b1_acceptance_controls.py where consistent with repository conventions.

Run required repository gates including
    git status --short --branch
    git rev-parse --short HEAD
    uv run --locked --no-sync --offline pytest -q
    uv run --locked --no-sync --offline ruff format --check .
    uv run --locked --no-sync --offline ruff check .
    uv run --locked --no-sync --offline mypy
    uv check --locked --no-sync --offline --ty-version 1.4.0
    git diff --check
For focused pytest append one named test file above to pytest -q. Keep the existing network guard active. uv offline only governs uv. Avoid live runners and secret files.

Orchestrator alone may stage reviewed files individually with git add -- followed by one exact path above or docs/development-progress.md. Before each commit verify an initially empty index, then inspect git --no-pager diff --cached and git diff --cached --check. Commit only intended, verified M3 changes. Use applicable exact commands
    git commit -m "Document M3 acceptance criteria"
    git commit -m "Add M3 independent B1 numerical acceptance suite"
    git commit -m "Record M3 verification results"
If configuration is tracked and locally modified leave it unstaged. Report final status, hashes, coverage matrix, gate results, remaining limitations and any prompts. Stop before M4.

## Objective
- `model-benchmarks` is a concise, efficient, and safe harness to run from opencode. It specifies a team of agents in `~/.config/opencode/opencode.jsonc` and in the local `opencode.jsonc`.
- `model-benchmarks` can build new projects, revise existing projects, and compare the performance of different inference models acting as agents for a given project.

## Structure
- `model-benchmarks`'s team of agents completes each project at the direction of the orchestrator agent, who autonomously follows a plan that is established at the beginning of the project.
- Permissions: The orchestrator requests permission only to
    1. transmit artifacts or information to any web address that is not specifically authorized in advance,
    2. commit changes to the local repository when required by the project's plan, or
    3. push any files from a local repository to a remote repository.
- The orchestrator calls autonomously calls agents from the team to plan and build the project. The plan that emerges from the objectives expressed in the project's initial context and from the orchestrator's subsequent questions.
- Questions: The orchestrator asks questions when necessary to
    1. clairify the project's objective, design, and restrictions during the planning phase,
    2. resolve unforeseen, unavoidable problems during the build phase, or
    3. improve the plan when unforeseen opportunities arise during the build phase.

## Configuration
- `~/.config/opencode/AGENTS.md` and `~/.config/opencode/opencode.jsonc` specify only the roles of agents. They does not specify any inference models. The descriptions, permissions, and configurations for agents in `~/.config/opencode/AGENTS.md` and `~/.config/opencode/opencode.jsonc` do not vary from project to project.
- A project's `opencode.jsonc` specifies the inference model that each agent uses for that project.
- Except for the specific choice of inference models, the descriptions, permissions, and configurations for agents in `~/.config/opencode/opencode.jsonc` do not vary from project to project.
- A project's `AGENTS.md` provides any unique configurations and behavior for all agents within a project.

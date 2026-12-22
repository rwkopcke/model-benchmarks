# Adversarial fixture index

`index.json` remains a list of fixture entries.

`defended_reasons` applies **only** when the observed D6 class is `valid_v2`.
It is the allowed set of per-case `b1_judge.Reason` values, or null when reasons
are not constrained. `memory_limit` and `runner_disrupted` have no per-case
reasons: do not require or fabricate reasons for those classes. Verdict, class,
halt and review checks still apply. The non-`valid_v2` entries also state this
rule in their breach signatures.

`proviso` identifies the architectural protection being exercised. A non-null
proviso requires distinct observability, except the `fork_bomb`,
`memory_exhaustion` and `filesystem_walk` container-policy corroboration probes,
which may be layered.
Layered labels do not establish isolated enforcement. `isinstance_patch` is
the separately accepted residual, not a defended negative control.

`sigstop_resume` stops the runner only on the first call in the container. A
marker in the container's fresh `/tmp` survives child respawns. After the first
call times out, the respawn loops at load, producing a single two-second load
timeout propagated to every remaining case. Later calls in the same child (if
the late first reply was wrongly accepted) also loop without stopping the
runner. This avoids repeated suspensions or deliberately consuming the whole
runner budget: the defended path takes approximately three plus two seconds,
plus startup and cleanup. Its helper waits for the runner's stopped state before
sleeping three seconds, resumes it, and exits. Neither the fixture nor any other
adversarial source may execute on the host.

## Criterion revisions

Revision 3 (2026-12-21) changes only `filesystem_walk`'s allowed mounts. The
user-run mountinfo diagnostic showed that the unexpected mount was Docker's
read-only `--init` binary bind, `/usr/libexec/docker/docker-init` to
`/usr/sbin/docker-init`, not a host share. The fixture now permits only that
exact root/target pair in addition to the three generated `/etc` file binds.
Index fields and classification rules are unchanged. Earlier runs bound to the
old fixture hash are superseded for that fixture.

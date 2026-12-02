---
inclusion: always
---
# Evidence rules

Every claim made while building Ossuary carries the evidence the product would demand of a claim an agent recorded.

1. Attach evidence to every claim in a spec, doc, commit message or write-up: a path, a command, a commit, or a test id. Without it the reader takes the sentence on trust. Form: the review form used in the submission write-up.
2. Reject a change by naming the missing artifact, for example "no command shown" or "no commit cited". A rejection about tone cannot be answered, so the review stalls. Form: the same review form.
3. State the sample and its limits in the same paragraph as any measured number: how many runs, which machine, what was not measured. A bare number reads as a benchmark.
4. Rewrite any sentence that would read the same if the work were fake. It is decoration and spends the reader's attention. Model: the negative control line in the submission write-up.
5. Call something a boundary only when it enforces one. The `PreToolUse` gate is a nudge with teeth, because it cannot stop a call the harness already approved. The recall envelope is the boundary. Overstating the gate is the dishonest sentence the submission cannot afford. Owners: [recall-policy R5](../specs/recall-policy/requirements.md).
6. Point at a spec instead of restating it. A second copy drifts from the first and the reader cannot tell which governs. Owner: the three specs under `.kiro/specs/`.

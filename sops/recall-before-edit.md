# Recall before edit

Use this when the edit gate has blocked you. The block message names the path and the commit, in the form `BLOCKED: no recall for <path> at <commit7> — call recall_claims first`.

1. Read the block message. Note the path and the commit.
2. Call `recall_claims` for the path or the belief.
3. Read the state. `VALID` at the current HEAD: proceed. Any other state is not current, so read the cited code.
4. If the belief is wrong, `record_claim` the corrected one with `supersedes`, then `supersede_claim`. Then call `recall_claims` for the path again, because the gate reads the recall, not the record.
5. Edit.
6. If the gate blocks again, stop and report the message verbatim. Working around the gate by another tool, another path or a shell edit is the failure the gate exists to prevent.

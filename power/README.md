# evidence-workflow

A power that teaches an agent to anchor a remembered fact about code to a commit and a file hash, and to recheck it before relying on it. It holds one skill and one script, `bin/check-claim`. It needs `git` and `python3`, makes no network call and starts no server. The Ossuary app is optional. When its MCP tools are present the skill prefers them.

## Install

    kiro-cli powers install <path-to-this-folder>

In Kiro IDE: Powers panel, Add Custom Power, then Import power from a folder, or from a GitHub URL for the repository. The power installs for the user into `~/.kiro/powers/installed/evidence-workflow/`, not into a project.

## Uninstall

    kiro-cli powers uninstall evidence-workflow

## Example

Run inside a repository. The belief was recorded at commit `31794ca` against the blob `ee36a43...` of `payments/service.py`; a later commit changed that file.

    $ check-claim payments/service.py 31794ca ee36a433ca52a1425881bb5ae2ad34fbd573eccf
    STALE payments/service.py first change cf3f549 service: switch default provider to V2
    $ check-claim payments/service.py HEAD "$(git rev-parse HEAD:payments/service.py)"
    VALID payments/service.py b4dbbf18ef659eb6091afde9fa7c11187529824a

Exit status is 0 for `VALID`, 1 for `STALE` or `GONE`, 2 for a usage error.

## Limits

`check-claim` compares one file's hash at HEAD with the recorded hash. It does not see symbols, run tests, read uncommitted edits or keep a record of beliefs. The Ossuary app does the first two and the last.

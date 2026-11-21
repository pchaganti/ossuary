---
inclusion: always
---
# Verification

Nothing is reported as working until a command has run and its output is on the page.

1. Claim no behaviour without the command and its output, first line to last. A summary of output cannot be checked against anything. Form: the PASS, FAIL and BLOCKED marks in [UI acceptance checks](../../docs/ui-acceptance-checks.md).
2. Paste a failing test verbatim, and name a skipped test as skipped. A paraphrased failure hides the line that matters, and a silent skip reads as a pass. Owner: [UI acceptance checks](../../docs/ui-acceptance-checks.md).
3. Cite properties by number from dossier section 9, and report a property that does not pass as not proved. Prose about "tests passing" cannot say which property held. Owner: [dossier section 9](../../docs/ossuary-dossier.md).
4. Assert the gate's deny string character for character, with the em dash written as U+2014 in the test. A restyled dash or hyphen passes review and fails the Gateway's string match. Owners: [recall-policy R16](../specs/recall-policy/requirements.md), `scripts/check_docs.py` for prose copies.
5. Treat a green suite with no output pasted as unrun. Silence is not evidence, and it is the failure this product exists to catch. Owner: rule 1.
6. Build tests on the fake `ctx` and the generated repository. A test that needs the network or a model gives a different answer on a different day. Owners: [backend routes prompt](../../prompts/04-backend-routes.md), [validity-engine histories](../specs/validity-engine/requirements.md).
7. Run `python3 scripts/check_docs.py` after editing markdown and paste its last line. The development hook runs it on save, and its output is the evidence that tone and links held. Owner: [spectral-tone](spectral-tone.md).

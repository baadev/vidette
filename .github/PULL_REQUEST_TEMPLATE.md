## What and why

<!-- One paragraph. Link the issue: Closes #NNN -->

## How it was verified

<!-- What you ran and what you saw: tests, `vidette eval` on which dataset (name and size),
     a fake or a real camera or model. "Not verified" is an acceptable answer; a missing
     one is not. -->

## Budget impact

<!-- compute / storage / latency: measured if possible, reasoned if not, "none" if none.
     See docs/project/principles.md -->

## Checklist

- [ ] Conventional Commit title (`feat:`, `fix:`, `docs:`, …) and DCO sign-off (`git commit -s`)
- [ ] `make lint` and `make test` pass; new pure logic has tests
- [ ] Docs in the same PR: ROADMAP status, the relevant `docs/` page, CHANGELOG
- [ ] Status honesty: nothing designed is presented as working; no number without a
      `vidette eval` result, its dataset and its size
- [ ] Privacy: `make privacy` passes; no credentials, real addresses, names, or footage,
      frames or faces of real people, in code, docs, fixtures or screenshots
- [ ] No new network destination, telemetry or weakened security default (or an ADR says why)

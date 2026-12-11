# Review council (owner decision, 2026-12-09)

Members and GitHub accounts (each uses its own gh config: GH_CONFIG_DIR=$HOME/.config/gh-<account>):
- Jean-Claude Van Damme: login bt0r-bot01, gh config ~/.config/gh-bt0r-bot-01 (goose, local GPU: queue it)
- Chuck Norris: login bt0r-bot02, gh config ~/.config/gh-bt0r-bot-02 (claude)
- Jackie Chan (owner calls it "Antigravity Reviewer"): login bt0r-bot03, gh config ~/.config/gh-bt0r-bot-03 (antigravity)
Logins have no dash; mapping follows the GitHub profile names (2026-12-09).

All three share the same SOUL.md: reviewers only, never commit or push. They check code quality, tests (unit, integration, functional, e2e) and that the implementation matches the ticket, and post APPROVE or REQUEST CHANGES on GitHub with inline comments and a proposed fix for each finding.

Vote count, on the current head commit only (a new commit voids all votes):
- 3 APPROVE: merge automatically (after the Verify list and the "ask owner first" list).
- 2 APPROVE: owner decides (needs-you item).
- 1 APPROVE or fewer: rejected; grouped fixes go back to the dev chain, then a new round.
Monet still reviews visibly changed UI (no vote). Two rejected rounds: ask the owner.
SOUL backups: */SOUL.md.bak-2026-12-09-council.
- 2026-12-09: bt0r-bot03 hidden by GitHub (404 for others, cannot read private repos). Jackie Chan reviews from the local clone and reports its verdict via Orca only; Clawd Francis counts that verdict (owner decision). Remove once reinstated.

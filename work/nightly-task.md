REQUEST (verbatim): Nocturnal task run 11. Process one issue labeled "ready-for-dev" through the dev chain, then have it validated by Claude, merge, and release.
GOAL / CONTEXT: Open issues labeled ready-for-dev: ArchangeSDR #4 (visible version number), popino.app #72 (SensCritique import: 310/326 products skipped at matching, not pagination), popino.app #64 (already in flight as PR #71, waiting on review — do not touch). Choose ONE issue (ArchangeSDR #4 or popino.app #72) and implement it.
RESOURCES: repos github.com/bt0r/ArchangeSDR and github.com/bt0r/popino.app.
LIMITS: do not touch PR #71 branch feat/issue-64-journal-delete. Do not start work on popino.app #64.
DONE WHEN: code implemented with tests, committed Karma-style, pushed on a new branch, PR opened against the repo's default branch.
EFFORT: medium
REPORT: in English, STATUS line first, 300 words at most

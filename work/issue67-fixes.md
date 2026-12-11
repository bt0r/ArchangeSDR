REQUEST (verbatim): Lance le traitement du ticket https://github.com/bt0r/popino.app/issues/67

GOAL / CONTEXT: Your PR #69 (head cd84d3c7) got a code review from Claude Expert. Verdict: CHANGES REQUESTED. Fix exactly these defects on the same branch/PR, then push and update the PR.

RESOURCES: repo github.com/bt0r/popino.app, branch of PR #69, local checkout ~/Projects/popino.app (your worktree popino-issue67). Reviewer ran make mobile-lint and make mobile-test clean on cd84d3c7; keep them green.

DEFECTS TO FIX (from the review):

[IMPORTANT] mobile/src/app/import.tsx:37 + mobile/src/features/import/components/ImportPanel.tsx:55 — the footer is rendered inside the ScrollView, so it scrolls with the content. The ticket requires a fixed footer outside the ScrollView (as on master). The border and horizontal padding also add to the container's 16 px padding. Fix: the screen renders a <View flex:1> with the ScrollView (intro, Tabs, steps, conversion) and the panel footer as a sibling, e.g. by splitting ImportPanel into a body and a footer.

[IMPORTANT] mobile/src/features/import/senscritique.ts:216-223 — a GraphQL `errors` response on page 0 of both universes gives total 0, so the user sees "Aucune note… vérifie qu'il est bien public". The old code threw `unavailable`. Fix: call parseCollection(response) (or check `errors`) before first.set, and add a test asserting `unavailable` is thrown.

[IMPORTANT] mobile/src/features/import/components/SenscritiquePanel.tsx:24 — `unavailable` maps to `imports.failed`, so `imports.senscritique.unavailable` (defined in all 4 locales) is never shown. The ticket's error table requires it. Fix: map it to `imports.senscritique.unavailable` and test it in import.test.tsx.

[MINOR] docs/decisions.md:106 — the D100 rationale says the per-tab state "évite qu'un import bloqué verrouille l'onglet de l'autre service", but the tabs are locked during an import; also the title differs from the one the ticket asks for. Reword to match the ticket's wording.

[MINOR] No Tabs unit test for `disabled`; only the screen test covers it. Add a Tabs unit test.

[MINOR] senscritique.ts: the `done` count includes unrated products. Doesn't matter with action: RATING — leave as is unless trivially fixable.

LIMITS: Fix only these defects; no other refactors. Keep all 4 locales in sync; remove nothing else.

DONE WHEN: All three IMPORTANT defects fixed with tests, MINOR ones fixed, make mobile-lint and make mobile-test green on the new head, PR #69 updated (same PR, new commits, Karma commit messages).

REPORT: in English, STATUS line first, 300 words max: new head SHA, what was fixed, test/check output evidence.
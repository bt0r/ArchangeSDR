REQUEST (verbatim): Lance le traitement du ticket https://github.com/bt0r/popino.app/issues/67

GOAL / CONTEXT: The ticket #67 ("Import : onglets par service et progression de l'import SensCritique (suite de #38)") is a complete, spec-level description written by the owner. Read it in full first:
  gh issue view 67 --repo bt0r/popino.app
It covers: (1) split the import screen into per-service tabs using the existing Tabs component, (2) fix the SensCritique universe bug (currently UNIVERSE_TVSHOW=2 is wrong; 2=Livres, 4=Séries — correct: movies=1, series=4) with a failing-first regression test, (3) add import progress feedback for SensCritique (use the collection filters/universe/action args documented in the ticket), (4) new/renamed i18n keys in fr, en, de, es (exact texts in the ticket), (5) update docs/domain/import-export.md § SensCritique (D99).

RESOURCES: repo github.com/bt0r/popino.app, branch master (ticket references master d7d15f3). Files listed in the ticket's "état actuel" table. Local checkout: ~/Projects/popino.app if present.

LIMITS: Do not recreate components that already exist (Tabs, SettingsSection, Button, Notice, SearchField, RatingIcon, RATING_OPTIONS, useTheme, SCREEN_TOP) — reuse them. Follow the ticket's texts, names and element order literally. Remove the listed obsolete i18n keys. Do not touch unrelated screens or refactor beyond the ticket.

DONE WHEN:
- SensCritique universe filter correct (movies=1, series=4); books (universe 2) NOT imported; regression test that fails on the current code passes after the fix.
- Import screen split into per-service tabs; SensCritique import shows progress.
- All i18n keys added in fr/en/de/es exactly as specified; obsolete keys removed.
- docs/domain/import-export.md updated.
- Tests added and the repo's check command (make check) green on the final commit.
- PR opened against master; you own the PR until it is ready to merge (watch checks/reviews, fix what fails or is asked), then report.

EFFORT: large

REPORT: in English, STATUS line first, 300 words at most. First line must be STATUS: DONE | BLOCKED | QUESTION, then what changed, evidence (test/check command + result), PR link, what was not verified.
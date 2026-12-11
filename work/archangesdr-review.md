REQUEST (verbatim): "Review PR https://github.com/bt0r/ArchangeSDR/pull/1 (ArchangeSDR, branch feature/parasites-toggles, head b81f2cd7da712262d4b0f56154f39857d59e9f1f). You are the required code review for a code change. Verdict: APPROVED or CHANGES REQUESTED, with reasons."

GOAL:
Independent code review of PR #1 on bt0r/ArchangeSDR. Three features were added to the GTK4
single-file app `archangesdr`:
  1. A Settings toggle (key `auto_ban`, default ON) to enable/disable the AUTOMATIC ban of a
     frequency as a parasite; manual ban and the whitelist must be unaffected.
  2. A "Purge" button in the Parasites (rules) tab, with a confirmation dialog, that clears the
     whole interference list (banned + whitelisted) and resets the counters.
  3. The same filters the Journal tab has (search, duration, range, SNR, score, scan) applied to the
     Parasites tab list, with their OWN state (not shared with the Journal).

CONTEXT:
- Worktree: /home/btor/Projects/ArchangeSDR-parasites  (branch feature/parasites-toggles, head b81f2cd)
- Repo: /home/btor/Projects/ArchangeSDR (main). Read AGENT.md and CLAUDE.md — they are binding
  conventions (single file, no deps, Python 3.8 syntax, GTK 4.0+, row-by-row list updates via
  App.sync, window must stay usable on a ~400 px tile, all UI strings via T(...) in all 4 lang files).
- Files changed: archangesdr (+README.md + tests/test_parasites.py + lang/{en,fr,de,es}.sh). +315/−17.
- No CI on this repo. I (the orchestrator) already ran the repo's own checks:
  `python3 -m unittest` → "Ran 118 tests ... OK"; `python3 -c "import ast; ast.parse(open('archangesdr').read(), feature_version=(3,8))"` → OK.

WHAT I ALREADY VERIFIED (so you can focus on quality, not presence):
- Crash from the prior attempt is gone: `FreqRules.parasite(self, sig, band, audio=None, auto_ban=True)`
  no longer calls a non-existent `_get_app`; the call site (line ~2476) passes
  `auto_ban=self.state.auto_ban`, and `self.state.auto_ban` is set from `self.settings.get("auto_ban", True)`
  at scan start (line ~4056). Default ON preserves current behaviour.
- Purge commits: `clear_all_parasites()` runs `DELETE FROM freq_rules` with `commit=True`; the button is
  wired to the shared `confirm()` (line ~4815).
- Filters: a module-level `rules_query(store, range_sel, range_items, dur_sel, snr_sel, score_sel,
  scan_sel, scan_ids, search)`; the tab uses its OWN `self.rf_*` / `self.rules_filter` state; range
  applies to `freq_rules.freq`/`label`, the detections-derived predicates (rec_s/snr/score/scan_id,
  transcript search) via `EXISTS ... WHERE ABS(d.freq - r.freq) < MERGE_HZ AND ...`.
- Strings L_SCN_SET_PARASITE_AUTO(_HINT) and L_SCN_RULES_PURGE(_CONFIRM) are present in all 4 lang files.
- tests/test_parasites.py (12 tests) covers: auto-ban off at threshold does not ban / on does, manual
  ban + whitelist unaffected, purge clears banned+whitelisted, query filters by range, SNR, score, scan,
  transcript search, and range+SNR combined.

FOCUS YOUR REVIEW ON (the things my checks can't fully judge):
- Correctness of the `rules_query` SQL: does the EXISTS join pick the RIGHT detections row (most recent
  matching, correct scan_id semantics)? Any row duplication, wrong ordering, or a filter that silently
  drops valid rows? Does a filter change reset to the first page (like the Journal)?
- The auto-ban gate: when OFF, does it still increment + persist `parasite` and just not set `banned`?
  Is there any path where a frequency already banned, or the whitelist, is affected? Thread-safety of
  reading `self.state.auto_ban` from the scan thread vs the GUI thread.
- Purge: does it clear the in-memory `self.rows` AND the DB, and refresh the tab count label? Any
  interaction with a scan in progress (deleting freq_rules while a scan is running)?
- GTK 4.0+ API usage and the ~400 px tile constraint (the new filter bar + purge button in the rules tab).
- Python 3.8 syntax; no new dependencies; no hard-coded UI strings; row-by-row updates preserved.
- Any dead code, leftover, or inconsistency with the existing `auto_favorite`/`journal_rows` patterns.

DELIVERABLE:
- Verdict line first: `REVIEW: APPROVED` or `REVIEW: CHANGES REQUESTED`.
- Then, per issue: file:line, what's wrong, and the concrete fix (or why it's acceptable).
- If CHANGES REQUESTED, list the fixes as a short checklist I can hand back to the developer.
- 300 words max; put anything longer in the PR review body.

LIMITS:
- Review only. Do not edit code, do not merge, do not push. You own this review for this commit.
- Do not touch other branches or the main working tree.

DONE WHEN:
- A clear APPROVED / CHANGES REQUESTED verdict on head b81f2cd, with evidence (file:line) for each point.

EFFORT: small
REPORT: English, first line REVIEW: APPROVED | CHANGES REQUESTED.

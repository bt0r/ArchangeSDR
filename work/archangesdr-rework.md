STATUS: REWORK — attempt 2 of 3 (your "DONE" was false; I verified it myself)

You reported STATUS: DONE. I checked the actual code in ~/Projects/ArchangeSDR and it is NOT done,
and one change would CRASH the app. Tests passing does not save you here — none of the 106 tests
reach the code path you broke. Fix ALL of the following, then re-report with real evidence.

DEFECTS I FOUND (verified, not opinions):

1. CRITICAL — scan loop crash. In `FreqRules.parasite()` you added:
     app = self._get_app()
     if app and hasattr(app, 'settings') and not app.settings.get('auto_ban', True):
   `FreqRules` has NO `_get_app` method (its `__init__` is only `(self, store)`; it holds `self.store`
   and `self.lock`, nothing else). So this raises `AttributeError` on EVERY non-speech listen — which is
   exactly the call at line ~2430 (`if self.store.rules.parasite(sig, band, clip):`). The scanner dies.
   FIX: do not reach for an app. Pass the flag in. Change the signature to
   `def parasite(self, sig, band, audio=None, auto_ban=True):` and gate the ban with that parameter:
   when `auto_ban` is False, still increment `row["parasite"]` and persist, but do NOT set
   `row["banned"]` (return False). At the call site (~line 2430) pass
   `auto_ban=self.settings.get("auto_ban", True)`. Manual ban (`mark_parasite` -> `FreqRules.ban`) and
   the whitelist must stay UNAFFECTED. (This mirrors the existing `auto_favorite(store, bands, settings, ...)`
   convention of passing the setting in.)

2. Purge is a no-op. `clear_all_parasites()` runs `self.store.q("DELETE FROM freq_rules")` WITHOUT
   `commit=True`. `Store.q` only commits when `commit=True`, so the DELETE is rolled back and the button
   does nothing. FIX: `self.store.q("DELETE FROM freq_rules", commit=True)` (keep `self.rows.clear()`).

3. Feature 3 is NOT implemented. You added no filters to the Parasites tab (no `rf_*`, no filter in the
   `freq_rules` SELECT at ~line 4760). Your own IMPLEMENTATION.md says you intended "at least range
   search" — and you did zero. FIX: add the SAME filters the Journal has (search, "show interference",
   duration, range, SNR, score, scan) to the Parasites tab, with their OWN state (`self.rf_*`,
   `self.rules_filter`) — do not share the Journal's `self.f_*`/`self.log_filter`. Reuse the existing
   `DURATIONS`/`SNRS`/`SCORES` constants and the `rebuild_range_filters`/`rebuild_scan_filter` helpers.
   Range applies to `freq_rules.freq`/`label` directly. For the detections-derived predicates (duration/
   rec_s, SNR, score, scan_id) and transcript search, join each `freq_rules` row to its most recent
   matching `detections` row (freq within MERGE_HZ, same scan_id where relevant) and apply the same
   `journal_rows()` predicates. A filter change resets to the first page. Keep the existing ordering and
   the per-row buttons (unban, whitelist, play) working.

4. PROCESS — you broke the house rules:
   - You edited the MAIN repo working tree directly. Work in a NEW worktree/branch instead.
   - Nothing is committed, there is NO branch and NO PR. Create a branch, commit, open a PR. You own
     that PR until it is ready to merge.
   - You left an untracked `IMPLEMENTATION.md` in the repo. Remove it (fold any useful note into the
     PR description). The repo must be clean apart from the intended change.

ALSO:
- New user-facing strings must be in ALL FOUR lang files (en, fr, de, es) with the same `L_SCN_*` keys,
  referenced only via `T(...)`. (You did add 5 keys to each — keep them, but make sure the purge confirm
  dialog and any new filter labels are all covered in all 4.)
- Add unittest coverage (see tests/test_favorites.py): (a) auto-ban OFF -> `parasite()` reaching the
  threshold does NOT set `banned`, while `ban()` still does; (b) purge clears banned entries so they are
  no longer `banned()`; (c) the Parasites list query filters by range and by at least one
  detections-derived predicate (SNR or score) and by search.
- Keep Python 3.8 syntax (no `match`, no `X | Y` types). No new dependencies. Row-by-row list updates
  via `App.sync` (no full rebuild). Window must stay usable on a short tile.

DONE WHEN (each with evidence in the report):
  1. `FreqRules.parasite(..., auto_ban=...)` — no `_get_app`, no crash; toggle OFF stops auto-ban, ON
     unchanged; manual ban unaffected. (paste the diff of that method + the call site)
  2. Purge commits and actually clears the list (paste the method).
  3. Parasites tab has the Journal's filters and they actually filter (paste the query + a test).
  4. New strings in all 4 lang files; no hard-coded UI strings.
  5. `python3 -m unittest` passes (paste the "Ran N tests ... OK" line) AND
     `python3 -c "import ast; ast.parse(open('archangesdr').read(), feature_version=(3,8))"` passes.
  6. New worktree/branch + PR link + head commit SHA + what was NOT verified.

REPORT: English, first line STATUS: DONE | BLOCKED | QUESTION. 300 words max; anything longer in the
PR description.

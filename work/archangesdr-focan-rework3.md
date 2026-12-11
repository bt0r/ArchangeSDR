REQUEST (verbatim): "Je te laisse tester cette PR sur cette machine, lance le nouveau build d'archangeSDR et je vais tester l'interface" — and the review verdict: "REVIEW: CHANGES REQUESTED (head b81f2cd)".

GOAL: Claude Expert reviewed PR #1 (head b81f2cd, branch feature/parasites-toggles) and returned CHANGES REQUESTED with two IMPORTANT (must-fix) findings. Fix both, plus the cheap minor items listed, on the SAME branch, then re-run the checks and report. This is your 3rd and final attempt on this branch — do it cleanly.

CONTEXT:
- Worktree: /home/btor/Projects/ArchangeSDR-parasites (branch feature/parasites-toggles, head b81f2cd). Work HERE; do not touch the main repo tree.
- The app is a single file `archangesdr`; lang strings live in lang/{en,fr,de,es}.sh.
- load_lang (archangesdr:388) reads single-quoted bash values, so a literal "\n" inside the value is NOT unescaped — it is shown verbatim in the UI. (Expert verified by printing T("L_SCN_RULES_PURGE_CONFIRM").)

=== IMPORTANT (must fix) ===

1) lang/{en,fr,de,es}.sh — L_SCN_RULES_PURGE_CONFIRM: remove the "\n".
   Current (all 4 files) contains a literal backslash-n between the two sentences, which renders as visible text in the confirm dialog.
   Fix: make it ONE line with a space (or split into two keys if you prefer). Keep the same meaning, same 4 languages.
   - en: 'Are you sure you want to purge all parasites? This action cannot be undone.'
   - fr: 'Êtes-vous sûr de vouloir purger tous les parasites ? Cette action ne peut être annulée.'
   - de: 'Möchtest du wirklich alle Parasiten entfernen? Diese Aktion kann nicht rückgängig gemacht werden.'
   - es: '¿Está seguro de que quiere purgar todos los parásitos? Esta acción no se puede deshacer.'
   (Adjust wording only if you need to; the point is: no "\n", one line.)

2) archangesdr:3731 update_ranges_btn() — the Parasites range filter goes stale after range edits.
   The journal's range filter follows range edits here via `if hasattr(self, "f_range"): self.rebuild_range_filters()`.
   The Parasites one (`self.rebuild_rules_range`) is only called at build time (archangesdr:3688), so it is stale after adding/renaming a band or applying a region preset.
   Fix: inside update_ranges_btn, add (mirroring the journal line):
       if hasattr(self, "rf_range"):
           self.rebuild_rules_range()

=== MINOR (fix these too — they are cheap and Expert flagged them) ===

3) archangesdr:4671 — the rules_rows() docstring says "its most recent detection"; the SQL (rules_query EXISTS) actually means "ANY detection meeting the predicates". Fix the docstring to say "any detection" (not "most recent").

4) lang PARASITE_AUTO_HINT hard-codes "3". Use %d and pass BAN_PARASITE (like L_SCN_RULES_HINT does), in all 4 lang files + the caller. If that is awkward, at minimum fix the broken DE and FR wording below:
   - FR is broken: "elle est automatiquement bannie de nouveau être écoutée" → make it grammatical, e.g. "elle est automatiquement bannie et ne sera plus écoutée (sauf si mise sur liste blanche)."
   - DE is wrong: "von der Liste entfernt" means "removed from the list"; it should mean "banned/gesperrt".

5) archangesdr:4818 — add a blank line before `def journal_rows(self):` (currently the def directly follows the purge_parasites lambda line).

6) archangesdr:5389 — remove the whitespace-only line (a line with only spaces) in the settings build.

RESOURCES:
- Repo/worktree: /home/btor/Projects/ArchangeSDR-parasites
- Branch: feature/parasites-toggles (head b81f2cd)
- PR: https://github.com/bt0r/ArchangeSDR/pull/1
- Tests: tests/test_parasites.py (12 tests)

LIMITS:
- Single file `archangesdr`; do NOT split into a package.
- No new dependencies.
- Python 3.8 syntax only (no `match`, no `X | Y` types, no `list[int]`).
- GTK 4.0+ API; all UI strings via T('L_SCN_*') present in ALL FOUR lang files (en/fr/de/es).
- Do not change the auto-ban gate semantics (Expert verified it is correct: still counts + persists parasite, never touches banned/whitelisted rows, manual ban unchanged).
- Do not edit, merge, or push to main. Push to the branch only.

DONE WHEN (all must be true, with evidence):
1. Both IMPORTANT fixes applied (no "\n" in the 4 PURGE_CONFIRM values; update_ranges_btn rebuilds rf_range).
2. The minor items addressed (or explicitly noted as skipped with a reason).
3. `python3 -c "import ast; ast.parse(open('archangesdr').read(), feature_version=(3,8))"` passes.
4. `python3 -m unittest` passes (report the exact "Ran N tests ... OK" line).
5. Committed on feature/parasites-toggles and pushed to origin (report the new head SHA).
6. All 4 lang files still contain every L_SCN_* string used (no missing key).

EFFORT: small (1 bot, ~15 tool calls).

REPORT: in English, STATUS line first (DONE | BLOCKED | QUESTION), then what changed, the two checks' output, the new head SHA, and anything not verified. 300 words max.

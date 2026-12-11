REQUEST (verbatim):
"pour le projet ArchangeSDR, j'aimerais que tu lances les développement d'une nouvelle feature :
* Dans "Paramètre" j'aimerais avoir la possibilité de choisir si on active ou non l'ajout automatique en parasite
* Dans "Parasites" j'aimerais avoir la possibilité de purger les parasites (pour pouvoir repartir de zéro)
* Dans "Parasites" j'aimerais avoir les mêmes filtres que ceux présent dans "Journal des détections""

GOAL:
Add three features to the ArchangeSDR GTK4 app (single-file Python, `archangesdr`), all around the
"Parasites" (interference / banned-frequencies) area:
  1. A Settings toggle to enable/disable the AUTOMATIC ban of a frequency (the "auto-add as parasite").
  2. A "Purge" action in the Parasites tab to clear the parasite list and start from zero.
  3. The same filters that exist in the "Journal des détections" tab, applied to the Parasites tab list.

CONTEXT / WHERE THINGS ARE (verified against the code at commit 74e261f):
- Repo: /home/btor/Projects/ArchangeSDR  (git, branch main, clean). Work on a NEW worktree/branch.
- One Python file: `archangesdr` (5756 lines). Tests: `tests/` (unittest). Lang: `lang/{en,fr,de,es}.sh`.
- The Parasites tab is the "rules" tab: `self.rules_list`, `self.rules_page`, `self.rules_page_n`,
  `self.rules_tab_label`. Built in the `tabs` setup (~line 3610-3618) and refreshed in `refresh_lists`
  (~line 4757-4768). Row builder: `rule_row(freq, mode, lbl, n, banned, white, last, reason, audio)`
  (~line 4862). Hint label: `L_SCN_RULES_HINT` (line 3615).
- The banned/whitelisted state lives in table `freq_rules` (schema ~line 1645):
  columns key, freq, label, mode, parasite, banned, whitelisted, last_seen, reason, audio.
  Accessor class `FreqRules` (~line 1810): methods `banned`, `whitelisted`, `parasite(sig,band,audio)`,
  `voice(freq)`, `set_whitelisted`, `ban`, `forget(freq)`.
- The AUTOMATIC ban happens in `FreqRules.parasite()` (~line 1849): it increments `parasite` and, when
  `parasite >= BAN_PARASITE` (constant = 3, line 178), sets `banned`. It is CALLED from the scan loop at
  line 2430: `if self.store.rules.parasite(sig, band, clip):`.
- MANUAL ban (the bug button on a journal row) is `mark_parasite` (~line 4690) -> `FreqRules.ban()`.
  This must KEEP working regardless of the new toggle (it is a deliberate user action).
- Settings: dict `self.settings`, persisted via `save_settings(self.settings)` / `load_settings()`.
  Per-section helpers exist: `favorites_conf(settings)` (line 559), `recording_conf()` (line 236),
  `transcription_conf()` (line 2032). `App.save(**fields)` (line 3437) updates + persists.
  A settings toggle to copy: `auto_fav` CheckButton in `build_settings()` (~line 5267-5270) using key
  `favorites_conf(self.settings)["auto"]`.
- The Journal filters (to replicate in Parasites) are built in `build_journal()` (~line 4429-4462):
  `self.f_search` (SearchEntry), `self.f_parasites` (CheckButton "show interference"),
  `self.f_dur` (dropdown, DURATIONS=(0,5,15,30,60,300)), `self.f_range` (dropdown, rebuilt by
  `rebuild_range_filters`), `self.f_snr` (dropdown, SNRS=(0,10,20,30)), `self.f_score` (dropdown,
  SCORES=(0,1.0,1.5,2.0)), `self.f_scan` (dropdown, rebuilt by `rebuild_scan_filter`).
  They are APPLIED in `journal_rows()` (~line 4702) which builds a SQL `where`/`args` list against the
  `detections d` table: kind, rec_s, label/freq range, snr, score, scan_id, and a transcript search
  (`store.search_transcripts`). `self.log_filter` caches (cond,args) and resets the page on change.
- `detections` table has: id, scan_id, freq, mode, label, first_seen, last_seen, hits, snr, score,
  kind, reason, audio, params, recording, rec_s, device. NOTE: `freq_rules` does NOT have snr/score/
  rec_s/scan_id — those live on the matching `detections` row. So to filter the parasite list by
  duration/snr/score/scan/search, join each `freq_rules` row to its most recent matching `detections`
  row (by freq within MERGE_HZ, same scan_id where relevant) and apply the same predicates.

HARD CONSTRAINTS (read AGENT.md and CLAUDE.md first — they are binding):
- Python >= 3.8 syntax ONLY (no `match`, no `X | Y` types, no `list[int]` at runtime). Check:
  `python3 -c "import ast; ast.parse(open('archangesdr').read(), feature_version=(3, 8))"`.
- No new dependencies. GTK 4.0+ API; newer GTK calls behind a version check (see existing patterns).
- Lists are updated row-by-row via `App.sync` (key, signature, builder) — do NOT rebuild the whole
  list on every refresh. A filter change must go back to the first page (like `log_filter`).
- The window must stay usable on a short tile (~400 px). New fixed-height widgets go inside a
  scrolled column. Check: `win.measure(Gtk.Orientation.VERTICAL, -1)[0]`.
- Every new user-facing string goes in ALL FOUR lang files (`lang/en.sh`, `fr.sh`, `de.sh`, `es.sh`)
  with the same `L_SCN_*` key, and is referenced only via `T("L_SCN_...")`. Never hard-code a string.
- External programs are optional and probed; a missing one must never crash the app.
- Do not split the single file into a package. Do not add a build step.

WHAT TO BUILD:

1) SETTINGS — toggle for automatic parasite ban
   - New setting key (default ON, to preserve current behaviour). Suggested: `self.settings["auto_ban"]`
     default `True` (mirror the `favorites_conf` helper pattern — you may add a tiny `auto_ban_on(settings)`
     helper or read the key directly). Default must be ON so existing users keep today's behaviour.
   - Add a CheckButton in `build_settings()` (near the other toggles, e.g. under the Recordings section
     or a new "Parasites"/"Interference" section) that reads and writes that key via `self.save(...)`,
     with a label + hint string (new `L_SCN_*` keys in all 4 lang files).
   - Wire the gate: the automatic ban must respect the toggle. Cleanest place is `FreqRules.parasite()`
     or its call site (line 2430): when auto-ban is OFF, do NOT set `banned` (you may still keep counting,
     or stop counting — pick one and document it). MANUAL ban (`mark_parasite` -> `FreqRules.ban`) and the
     whitelist ("Not interference") must be UNAFFECTED by the toggle.
   - Pass the setting into the scan path (the scan loop has access to `self.settings`); do not read the
     settings file on every hit.

2) PARASITES TAB — Purge
   - Add a "Purge" control to the Parasites tab (a button in the tab header area, next to the hint, is
     the natural spot). It must clear the parasite list so the user "repart de zéro".
   - Decide the exact scope and STATE IT IN YOUR REPORT: I expect it to clear the banned entries
     (reset `parasite` counters and `banned`) so frequencies are listened to again. Confirm whether it
     also clears the whitelist ("Not interference") entries — if ambiguous, purge BOTH banned and
     whitelisted (full reset) and say so, OR keep whitelist and say so. A full reset of `freq_rules`
     (banned + counters, keep or drop whitelist — your documented choice) is acceptable.
   - Because this is a destructive, irreversible action, require a CONFIRMATION dialog (Gtk.MessageDialog
     or the app's existing confirm pattern) before purging. New `L_SCN_*` strings for the button + the
     confirm dialog (all 4 lang files).
   - After purging, refresh the list and the tab count label (`rules_tab_label`).

3) PARASITES TAB — same filters as the Journal
   - Add the same set of filter controls to the Parasites tab that the Journal has: search, "show
     interference/parasites" equivalent, duration, range, SNR, score, scan. Reuse the existing dropdown
     constants (DURATIONS, SNRS, SCORES) and the range/scan rebuild helpers.
   - Give the Parasites tab its OWN filter state (do not share `self.f_*` / `self.log_filter` with the
     Journal — they are separate tabs; name them e.g. `self.rf_*` and `self.rules_filter`).
   - Apply them in the Parasites list query (the `freq_rules` SELECT at ~line 4760). For predicates that
     live on `detections` (snr, score, rec_s/duration, scan_id) and transcript search, join each
     `freq_rules` row to its most recent matching `detections` row and filter. Range filter applies to
     `freq_rules.freq`/`label` directly. A filter change resets to the first page.
   - Keep the existing ordering and the per-row buttons (unban, whitelist, play) working.

TESTS (REQUIRED — the repo is test-driven; a green `python3 -m unittest` is part of DONE):
- Extend/add unittest coverage (see `tests/test_favorites.py` for the pattern: `from tests.support import app`).
  Add tests for at least:
   - the auto-ban toggle: with it OFF, `FreqRules.parasite()` reaching the threshold does NOT set `banned`
     (and manual `ban()` still sets it); with it ON, behaviour is unchanged.
   - purge: after banning a few frequencies, purging clears them (and, per your documented choice, the
     whitelist) so they are no longer `banned()`.
   - filters: the Parasites list query filters by range and by at least one detections-derived predicate
     (snr or score) and by search, returning the expected rows.
- Run the FULL suite: `python3 -m unittest` (about 40 s) and the 3.8 syntax check above. Both must pass.

LIMITS:
- Do not touch unrelated features. Do not change the detection/processing code. Do not add dependencies.
- Do not rename existing keys/strings. Do not modify `tests/baseline.json`.
- Keep the single-file layout. Do not start a PR merge yourself — you own the branch + PR until it is
  ready to merge (watch checks, fix what fails, then report).

DONE WHEN (each must have evidence in the report):
  1. Settings toggle exists, persists, defaults ON, and gates the automatic ban (manual ban unaffected).
  2. Purge control exists in the Parasites tab, has a confirmation, and clears the list (scope stated).
  3. Parasites tab has the same filters as the Journal and they actually filter the list (incl. at least
     one detections-derived filter + search + range).
  4. New strings present in all 4 lang files; no hard-coded UI strings.
  5. `python3 -m unittest` passes (paste the summary line) AND the 3.8 `ast.parse` check passes.
  6. Branch + PR link, head commit SHA, and a short note of what was NOT verified.

EFFORT: medium
REPORT: English, first line `STATUS: DONE | BLOCKED | QUESTION`, then result, evidence (test output,
checks), not-verified, next step. 300 words max; anything longer in a file or the PR description.

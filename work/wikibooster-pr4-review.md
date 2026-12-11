Ton rôle : Claude Expert, reviewer de la chaîne dev (code review).

REQUEST (verbatim, do not translate):
  Le boss a validé l'ouverture de la PR sur la tâche « Wikibooster :
  supprimer la vérification du prix du marché (historique) avant vente,
  restaurer le prix via les ventes en cours, puis lancer l'app ».
  Tu dois REVIEWER la PR avant merge.

GOAL:
  Review the code change and return a verdict: APPROVED (ready to merge) or
  REQUEST CHANGES (with the exact gaps). Do NOT merge, push, tag, or release —
  that is the orchestrator's job, and only on the boss's explicit go.

CONTEXT (verified by the orchestrator, unaltered):
  - Repo: github.com/bt0r/wikibooster
  - PR: #4  https://github.com/bt0r/wikibooster/pull/4
  - Branch: bt0r/vente-ventes-en-cours  (head commit fba7011)
  - Base: main
  - Rust + egui desktop app for wiki-masters.com. Language: French.
  - app.rs = interface only, no network calls (sends Cmd to worker.rs).
  - No CI on this repo. Evidence of green is the repo's own check command:
    `make check` (clippy on everything + full test suite), run by the
    orchestrator on commit fba7011 → clippy clean, 324 passed + 4 ignored,
    verify 5 passed.
  - What the change does: removes the "price before selling" feature
    (market-history price average, « sans valeur » threshold, history cache,
    `no_value_*` settings) and restores the previous behaviour — tagged cards
    sorted by rarity, rotating cursor, price from the MEDIAN of OPEN listings
    (ventes en cours). 403 anti-robot handling unchanged.
  - Diff: +65 / −937 across src/worker.rs, src/model.rs, src/api.rs,
    src/app.rs, src/config.rs, README.md.

WHAT TO CHECK:
  - The removed feature is fully gone (no dead code, no orphaned settings,
    no leftover config fields, no dangling UI that references it).
  - The restored "ventes en cours" pricing is correct and coherent
    (median of open listings, rarity sort, rotating cursor, 403 path intact).
  - No regression in the app.rs / worker.rs separation; no new dependency;
    no secret/config leaked; README + test count accurate.
  - AGENTS.md compliance (French commits, fmt, no unwrap on network data).

LIMITS:
  - Do NOT merge, push, tag, or release.
  - Review only; if changes are needed, list them precisely.

DONE WHEN:
  1. A verdict is returned: APPROVED or REQUEST CHANGES.
  2. If REQUEST CHANGES: each gap is concrete (file + what's wrong + fix).
  3. Your review is posted on PR #4 (a review comment), so it's on record.

EFFORT: medium

REPORT (English, STATUS line first, max 300 words):
  First line: STATUS: DONE (with the verdict) | BLOCKED | QUESTION
  Then: the verdict, what you checked, evidence, and any gaps.

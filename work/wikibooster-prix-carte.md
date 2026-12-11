Ton nom d'agent : Claudy Focan

REQUEST (verbatim, do not translate):
  Wikibooster (dans ~/Projects)
  * Supprime la derniere fonctionnalités qui permet d'aller verifier le prix
    du marché d'une carte avant qu'elle soit vendu. Garde la fonctionnalité
    qu'on avait avant qui permet de récupérer le prix d'une carte via les
    ventes en cours plutôt que sur l'historique de marché
  * Lance l'application wikibooster

GOAL:
  Remove the LATEST pricing feature — the one that checks a card's market
  price (from market history) before it is sold — and RESTORE the previous
  behaviour that retrieves a card's price from the ACTIVE sales in progress
  ("ventes en cours") instead of from market history. Then launch the app.

CONTEXT / FACTS (verified by the orchestrator, unaltered):
  - Repo: /home/btor/Projects/wikibooster  (branch: main, clean)
  - Rust + egui (eframe 0.36) desktop app for wiki-masters.com. Workspace
    Cargo: crate `wikibooster` + crate `verify/` (binaire `wikibooster-verify`).
  - `app.rs` = interface only, NEVER does network calls: it sends `Cmd` to the
    worker (`worker.rs`, tokio on its own thread) and collects events per frame.
    Keep that separation.
  - Language of the whole project: FRENCH (code comments, Journal messages, UI,
    README, commit messages).
  - Display is available: DISPLAY=:0 (wayland-1). A release binary already
    exists at target/release/wikibooster. Launch path: `make run`
    (== `cargo build --release --workspace` then `./target/release/wikibooster`).
  - Relevant git history (newest first):
      9461163 Version 0.3.0
      41d3bb1 Merge pull request #3 from bt0r/bt0r/version
      9bf2121 Fenêtre : le titre et la barre d'état portent la version
      49fe8bb Merge pull request #2 from bt0r/bt0r/vente-prix
      686e74e Format : tout à plat avec cargo fmt
      c4de0ec Vente : tri par prix moyen avec cache et dédoublonnage,
              rotation du curseur par tranche, « sans valeur » sur toutes les
              cartes, 403 remonté
    The `vente-prix` PR / commit c4de0ec is the current "prix moyen (market
    history)" pricing system. The "ventes en cours" behaviour is the one that
    predates it.

RESOURCES:
  - Repo path (absolute): /home/btor/Projects/wikibooster
  - Read README.md (section « L'API, telle qu'elle est réellement ») and
    AGENTS.md BEFORE touching any module.
  - Likely files: src/worker.rs, src/api.rs, src/cache.rs, src/app.rs,
    src/collection.rs, src/model.rs.

LIMITS (do not touch / do not do):
  - NEVER work directly on `main`. Create a branch (or worktree) per task;
    everything goes through a branch then merge/PR.
  - `make check` (clippy on everything incl. tests, then the test suite) MUST
    pass before any commit: zero clippy warnings, no broken/disabled tests.
  - Format only the files you touch (`cargo fmt`); do not increase `make
    fmt-check` drift. Do not mix a mass reformat into a feature commit.
  - Do NOT push, tag, or publish a release without explicit request.
  - Do NOT bypass human verification, and do NOT let the 403 anti-robot
    handling regress (it must still surface to open the verify window).
  - No new network calls in app.rs; keep the app.rs / worker.rs split.
  - Do NOT commit config.toml, cookies.json, dump.json, *.session.
  - Do NOT add dependencies.

DONE WHEN (all must be true, with evidence):
  1. The "check market price (market history) before selling" feature is
     REMOVED from the codebase.
  2. The previous "price from active sales (ventes en cours)" behaviour is
     RESTORED and is what the app uses.
  3. `make check` passes (clippy clean + all tests green) — show the output.
  4. README.md updated in the same commit to reflect the behaviour change
     (and the test count in the « Tests » section kept accurate).
  5. The app is LAUNCHED: `make run` (or `./target/release/wikibooster` after a
     release build) starts on DISPLAY=:0 without crashing. Report how you
     launched it and that it came up (e.g. PID / a screenshot if you can).
  6. A branch with the commit(s) exists; report the branch name and commit SHA.

EFFORT: medium

REPORT (in English, STATUS line first, max 300 words):
  First line: STATUS: DONE | BLOCKED | QUESTION
  Then: what you changed (file-level), the evidence for each DONE WHEN point
  (command + result), what you did NOT verify, and the next step.
  If you cannot tell which code is the "avant" (ventes en cours) vs the
  "dernière" (historique de marché) feature, or removing one breaks the other,
  STOP and report STATUS: QUESTION with what you found — do not guess.

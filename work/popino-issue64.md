REQUEST (verbatim): the owner's exact words, untranslated
« Vérifie qu'il n'y a aucune tâche en cours [...] traite une nouvelle tâche [...] Tu récupère une issue avec le label "ready-for-dev" d'un des repositories [...] et lance son développement à @Claudy Focan [...] Une fois le développement effectué, commit et push le code sur une nouvelle PR. Pour chaque ticket traité, fais le valider par @Claude. Si le ticket est validé par @Claude, merge la PR et créer une nouvelle release de l'application en respectant les bonnes pratiques du projet. »

GOAL / CONTEXT:
- No task in progress (all items Done, workers idle) — GPU free.
- Picked issue: bt0r/popino.app #64 « Profil : pouvoir supprimer une note déjà enregistrée (swipe + confirmation) » (labels: enhancement, ready-for-dev). chillax-tv and wikibooster have no ready-for-dev issues; ArchangeSDR #4 also open but only one task at a time.
- Full issue spec: read it with `gh issue view 64 -R bt0r/popino.app`. It is highly detailed (journal.delete sync operation, migration, tests S10–S20, mobile swipe UI). Follow it exactly; do not invent scope.

RESOURCES:
- Repo: bt0r/popino.app (local clone ~/Projects/popino.app, branch master). GitHub via gh as bt0r.
- Issue #64 includes design mockups in docs/design/maquettes/issue-64/ at commit ae6737c.

LIMITS:
- Do not touch the four other repos. Do not merge; do not create the release — orchestrator does that after Claude validates.

DONE WHEN:
- Dev complete per issue's « Critères de fin »: server migration + journal.delete handling, pull propagation, mobile swipe+confirmation UI, API tests S10–S16/S18–S20 + invalid_entry (cargo test green), mobile tests, docs + openapi updated.
- Committed with Karma commits, pushed on a new branch, PR opened against master, checks/tests output in the report.

EFFORT: large

REPORT: in English, STATUS line first, 300 words at most. Include PR URL, branch, head commit, test commands run with results.

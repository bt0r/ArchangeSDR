REQUEST (verbatim): "J'aimerais qu'avant de défausser des cartes, tu vérifies leurs prix sur le marché. Si une carte vaut plus de 10 wikibidous, tu lui ajoutes l'étiquette 'A vendre/échanger' qui a le tag_id=02c375c4-592a-4396-99b0-fdd1b4c84e20"

GOAL:
In the wikibooster card-game app, before a card is discarded/trashed ("défausser des cartes"), check that card's current market price. If the card's market price is strictly greater than 10 wikibidous, add the tag with tag_id `02c375c4-592a-4396-99b0-fdd1b4c84e20` (label "A vendre/échanger") to that card. Cards priced at 10 wikibidous or less are left unchanged. Do not discard a card that has been tagged this way unless the existing discard flow already handles it — the point is to flag valuable cards before they are trashed.

CONTEXT:
- Repo: bt0r/wikibooster (local path ~/Projects/wikibooster, remote git@github.com:bt0r/wikibooster.git).
- This is a card game with a "market" where cards have prices denominated in "wikibidous".
- Cards carry tags identified by a tag_id (UUID). The target tag_id is 02c375c4-592a-4396-99b0-fdd1b4c84e20 ("A vendre/échanger").
- There is already a "défausser" (discard/trash) action and existing pricing/market logic. Prior related work: PR #4 "Vente : le prix revient des ventes en cours, plus de l'historique de marché" (merged to main), and branch bt0r/vente-ventes-en-cours. Current version 0.3.0.
- Start from branch `main` (base-branch main).

APPROACH (investigate first, then implement the minimal change):
1. Locate the discard/trash ("défausser") code path and the market-price lookup for a card.
2. Locate how tags are attached to a card (the tag_id field / tag model).
3. Insert the check: on the discard path, for each card about to be discarded, fetch its current market price; if price > 10, attach tag_id 02c375c4-592a-4396-99b0-fdd1b4c84e20 to the card (idempotently — do not add the tag twice).
4. Keep the change SOLID/KISS/DRY/YAGNI: the smallest change that satisfies the request. Do not redesign the market or discard flow.

RESOURCES:
- Repo: ~/Projects/wikibooster (branch main).

LIMITS:
- Do not touch unrelated files, do not change the market-pricing logic itself, do not bump the version, do not change CI or repo protection.
- Do not hardcode anything beyond the given tag_id constant.

DONE WHEN (all must be true):
- A pull request is opened against `main` containing the logic above.
- The repository's test suite passes (run the repo's own test command on this commit and capture the output).
- The PR is ready to merge per the repo's normal process.

OWNERSHIP:
You own the pull request you open until it is ready to merge: watch its checks and reviews, fix what fails or is asked, then report.

REPORT:
End with a STATUS line first: `STATUS: DONE | BLOCKED | QUESTION`, then result, evidence (test command + output, PR link), what was not verified, and next step. 300 words max.

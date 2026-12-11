# Investigation: SensCritique import imports only a fraction of the collection

Owner tested the merged import (#67, PR #69 merged 2026-12-07, master c713af5) with username `btor`.
Screenshot shows: Ratings imported 1, Already rated 15, Skipped 310 (total seen = 326).

## Owner's hypothesis
"there is no pagination" — likely wrong: pagination code exists in
`mobile/src/features/import/senscritique.ts` (`fetchRatedProducts` loops
offset += PAGE_SIZE=100 while offset < total). But what the app actually
received is what matters.

## Evidence gathered live (2026-12-08, public endpoint, no auth)
Direct POST https://apollo.senscritique.com/ with the app's exact query
(UserCollection, universe: "movie", action: RATING, limit 100, offset 0/100/200):

- offset 0 → total=265, products returned: 100 (L'Invitation, May, …)
- offset 100 → total=265, products returned: 100 (Soul, Vice-versa 2, …)
- offset 200 → total=265, products returned: 65 (Cube, Shéhérazade, …)
- tvShow universe → total=61, products returned: 61 in ONE page (limit 100)
- limit=300 → server returns ALL 265 movie products in one page (server caps
  pages at ~300 but honours limit)
- offset=265 (beyond total) → 0 products, total still 265

So: movies total 265 + tvShow 61 = 326 rated products. The screenshot's
1 + 15 + 310 = 326 — the app DID see every product. **Pagination is not the
bug; every product was fetched.** The gap is downstream: only 16 matched a
Popino work (1 imported + 15 already rated), 310 skipped as
"work not found or uncertain".

## Working theory (to confirm)
The matching step (title+year must match exactly ONE Popino work) is rejecting
almost everything — possibly a matching-key mismatch (case, accents, year
normalization, or Popino's catalogue simply not covering SensCritique titles),
or a regression in matching introduced by #67's refactor. The old pre-#67
flow imported via an archive; compare behaviour.

## What the ticket must cover
1. Root-cause why 310/326 are skipped: log/sample the skipped titles vs Popino
   catalogue; decide whether matching is too strict or catalogue coverage is
   the issue.
2. Report to the owner what fraction of HIS profile SHOULD match Popino.
3. If matching is correct-by-design, this is expected behaviour and the ticket
   becomes a UX/expectation item (report explains skips), not a bug.

## Deliverable requested by owner
Create a GitHub issue on bt0r/popino.app, refined with this evidence, and add
the `ready-for-dev` label.
## Fixes

- **Purge confirmation** reads as one sentence again. It showed a literal `\n` in all four languages.
- **Parasites range filter** follows range edits: after you add, rename or remove a range, the Parasites range dropdown lists it without a restart.
- Hint wording in French and German corrected (the German one said the frequency was "removed from the list" where it is banned).

## Update

```bash
cd ArchangeSDR
git pull
./install.sh
```

Then restart ArchangeSDR. Settings, ranges and history are kept.

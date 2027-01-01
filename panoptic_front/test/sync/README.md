# Data-sync suite

Headless tests of the frontend sync path with the real `dataStore`, `columnStore`, `FilterManager`,
`SortManager`, `GroupManager` and `CollectionManager` (only API and unrelated stores are stubbed).

Covers:

- a source-deletion delta removes deleted contents from the collection without a reload;
- `FilterManager.updateSelection` treats deleted slots as removed, never updated;
- overlapping `sync()` calls apply queued deltas in sequence order;
- a large deletion requests a real reload once, a small one stays on the deletion mask;
- a deletion still running does not reload when another job ends or it progresses;
- jobs ending together coalesce their catch-up and reload decision.

Run:

```sh
node test/sync/build.mjs
node --test test/sync/.build/suite.mjs
```

# Cluster map suite

Headless tests over the pure modules of the cluster map view (`src/components/dendroview/`).

```sh
npm test   # runs this suite with test/group and test/map
```

`build.mjs` bundles `suite.ts` with vite into `test/dendro/.build/` (git-ignored).

| path | what it is |
| --- | --- |
| `specs/tree.ts` | the tree (`dendroTree.ts`) and the Gilbert curve (`gilbert.ts`) |
| `specs/screen.ts` | screen geometry (`dendroScreen.ts`) |
| `specs/map.ts` | tree cuts and map building (`dendroMap.ts`) |
| `specs/selection.ts` | selection rules |
| `specs/flat.ts` | flat mode (`dendroFlat.ts`) |
| `specs/nav.ts` | navigation (`dendroNav.ts`) |

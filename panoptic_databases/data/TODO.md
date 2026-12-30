# data.db: TODO

The only place for what is open in `data.db`. A point leaves this list when it is solved; a decision then goes
into [CONTRACT.md](CONTRACT.md).

## Outside the core, when the backend uses it

- Before opening an original file, check that its path stays inside the folder of its source: on Windows, a name with
  `\` could lead out of it.
- Sign the commit that writes `width`, `height`, `format` and `size` with the source `system`: any other is refused.
- Open an existing `data.db` with `create=False` (there is no `upgrade=False`).
- `Reader.changes_since` returns None when everything must be loaded again.
- An import creates each content once, even when several files hold it: `register_contents` gives one id per hash.
- Leave the imports out of the undo of the user: undoing one also hides what others added to its contents. Offer to
  delete the imported contents instead, a commit that can itself be undone.
- When an import finds a deleted content by its hash, bring it back with `Restore`.
- Block the use of the project during a compaction or an erase: the core does not do it.
- Recommend to the plugins, in their documentation, the names `label`, `confidence` and `model` in the `info` of a
  subcontent, with labels as text, not tag ids. The UI offers to copy them into properties, where they can be filtered.

# panoptic.db contract

What `panoptic.db` is and does. If something is not here, it does not exist.
Nothing is added here or in the code without David's approval. Every rule needed is here, in as few words as possible.

## 1. What it stores

What an installation of Panoptic knows outside any project. There is one file per installation. It belongs to the
application: it is not in a project, and plugins do not use it.

| Object | What it is |
|---|---|
| user | an id, a name, a description, and an optional password hash |
| project | a project known here: its id, its folder, its name, and the names of the plugins it does not use |
| plugin | an installed plugin: its name, its folder, and where it came from: a kind and a location |
| setting | a JSON value, by owner and key. The owner is a text given by the caller, such as a user id |

Ids, folders, kinds, locations and hashes are texts given by the caller. The core does not look inside them.

## 2. Rules

1. **Nothing here is history.** No commit, no undo. A write replaces what was there.
2. **A write with any invalid data is refused as a whole.** It then writes nothing. Values are checked, never converted.
   Invalid:
   - an id, folder, kind, location, hash, owner, key or plugin name that is not a text, or is an empty one.
     A read refuses a bad id or owner too;
   - a name of a user or a project without at least one visible character; a description that is not a text, `None` included;
   - a value that JSON cannot hold or would change, such as a tuple; a text with characters that cannot be stored.
3. **Adding never replaces, changing never adds.** Adding what is already there is refused, and so is changing what is not.
4. **Two users never have the same name, and two projects never have the same folder.** Texts are compared as they are given.
5. **An id never changes**, nor does the name of a plugin.
6. **Changing a user leaves their password.** It is set apart.
7. **Only a hash of a password is stored**, made by the caller. It is never in an error message. Once removed or replaced, it is
   gone from the file, at the latest when the last connection closed is one that can write.
8. **Setting some values of an owner leaves the others.** `None` removes the setting.
9. **Nothing is removed unless it is asked.** Removing a user removes the settings they own. Removing a project or a plugin
   removes only its line here, never a file. Removing what is not there is accepted.
10. **The plugins a project does not use are only names:** they may not be installed, and removing a plugin leaves them.
11. **A new file is empty.**
12. **Only this code writes the file**, and it reads no other file.
13. **One connection is used by one thread at a time.** Any number of connections can read while one writes.

## 3. Operations

| Operation | Does |
|---|---|
| `add_user(user, name, description)` | adds a user, without a password |
| `set_user(user, name, description)` | sets the name and the description of a user |
| `set_password(user, hash)` | sets the password hash of a user, or removes it (`None`) |
| `remove_user(user)` | removes a user and the settings they own |
| `add_project(project, folder, name, excluded_plugins)` | adds a project |
| `set_project(project, folder, name, excluded_plugins)` | sets everything of a project but its id |
| `remove_project(project)` | removes a project |
| `add_plugin(plugin, folder, kind, location)` | adds a plugin |
| `set_plugin(plugin, folder, kind, location)` | sets everything of a plugin but its name |
| `remove_plugin(plugin)` | removes a plugin |
| `set_settings(owner, values)` | sets or removes some values of an owner (rule 8) |

Reads: the users, the projects and the plugins, each in the order they were added; one of them by its id or name; the password
hash of a user, which is never given with the users; the settings of an owner.

## 4. Not in the core

What owners, keys and kinds mean, the default user, hashing and checking passwords, sessions, who may do what, installing
plugins, opening projects and checking that a folder exists. A file of another format is refused: converting an old one is a
separate step.

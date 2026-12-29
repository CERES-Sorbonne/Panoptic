# 02: Storage

Status 2026-11-06: proposal. This note covers `panoptic.db`. The four databases of a project
(`data.db`, `media.db`, `vectors.db`, `project.db`) are described in
[panoptic_db/README.md](../panoptic_db/README.md).

## panoptic.db

The install-wide database in `~/.panoptic`, outside any project.

```sql
CREATE TABLE panoptic_config (key TEXT PRIMARY KEY, value TEXT) STRICT;  -- JSON
CREATE TABLE users (
  id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE,
  description TEXT, password_hash TEXT
) STRICT;
CREATE TABLE user_data (                 -- per user, shared by every project (file explorer history…)
  user_id TEXT NOT NULL, key TEXT NOT NULL, data TEXT,
  PRIMARY KEY (user_id, key)
) STRICT;
CREATE TABLE projects (
  id TEXT PRIMARY KEY, path TEXT NOT NULL, name TEXT NOT NULL,
  excluded_plugins TEXT                  -- JSON list of plugin names
) STRICT;
CREATE TABLE plugins (
  name TEXT PRIMARY KEY,
  install_path TEXT NOT NULL,            -- the plugin's folder and venv (note 09 §2)
  source_type TEXT NOT NULL, source_path TEXT NOT NULL,
  version TEXT,                          -- the installed version the description belongs to
  description TEXT                       -- JSON: functions, params, hooks (note 00 §8.3)
) STRICT;
```

Today's `legacy_migrations` table (0.x projects) is left out: migration is out of scope for now.

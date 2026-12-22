import sqlite3
from pathlib import Path
from typing import Optional

from panoptic.core.databases.project.create import PROJECT_CONFIG_SHEMA
from panoptic.core.databases.project.models import ProjectConfig
from panoptic_datadb.sqlite_file import FOREIGN, READ_ONLY, open_conn


def get_project_config(path: str | Path) -> Optional[ProjectConfig]:
    if not Path(path).exists():
        return None

    # Any version: the config table is the same in all of them
    conn = open_conn(FOREIGN, path, READ_ONLY)
    try:
        return PROJECT_CONFIG_SHEMA.get(conn.cursor())
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()

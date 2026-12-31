from dataclasses import dataclass


@dataclass
class ProjectState:
    id: str
    folder: str
    name: str
    excluded_plugins: list[str]
    loaded: bool
    missing: bool   # its folder, or its project.db, cannot be read now

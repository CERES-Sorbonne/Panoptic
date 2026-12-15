"""A scan creates files and paths only (opti/sql-changes.md §6 step 3). Tests about instances
create them explicitly with this helper: one instance per path, as a scan did before."""
from panoptic.core.databases.data.models import Instance, UpsertCommit


def add_instance_per_path(project, source: str = 'import') -> list[int]:
    """One instance per path that has none yet, ids in path id order. Returns the new ids."""
    have = {i.file_id for i in project.get_instances()}
    paths = sorted((f for f in project.get_files() if f.id not in have), key=lambda f: f.id)
    if not paths:
        return []
    ids = project.allocate_instances(len(paths))
    if isinstance(ids, int):
        ids = range(ids, ids + 1)
    commit = UpsertCommit()
    for iid, f in zip(ids, paths):
        commit.instances[iid] = Instance(id=iid, file_id=f.id, sha1=f.sha1)
    project.apply_upsert_commit(source, commit)
    return list(ids)

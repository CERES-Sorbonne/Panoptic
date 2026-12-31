"""Everything a Panoptic plugin imports.

    from panoptic.plugin import APlugin, Task, ActionContext, Clusters, Group

The shapes of the data are those of `panoptic.panoptic_databases` (a `CONTRACT.md` for each file)."""
from panoptic.core.actions.progress import ProgressReporter
from panoptic.core.actions.results import (
    ActionError, Clusters, Done, Exported, MapCreated, Ranking, Started, Value, VectorTypeCreated,
)
from panoptic.core.plugin.plugin import APlugin
from panoptic.core.plugin.plugin_interface import PluginProjectInterface
from panoptic.core.task.task import Task, TaskCancelled
from panoptic.models.action_models import (
    ActionContext, ActionResult, FilePath, FolderPath, Group, InputFile, Notif, NotifType, OwnVectorType, PropertyId,
    Score, ScoreList,
)
from panoptic.panoptic_databases.vectors.reader import VectorType

__all__ = [
    'APlugin', 'PluginProjectInterface', 'Task', 'TaskCancelled',
    'ActionContext', 'ActionError', 'ActionResult', 'Group', 'Notif', 'NotifType', 'ProgressReporter', 'Score', 'ScoreList',
    # what an action returns
    'Clusters', 'Done', 'Exported', 'MapCreated', 'Ranking', 'Started', 'Value', 'VectorTypeCreated',
    # the types of its parameters
    'FilePath', 'FolderPath', 'InputFile', 'OwnVectorType', 'PropertyId', 'VectorType',
]

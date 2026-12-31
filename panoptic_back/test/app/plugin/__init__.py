"""A plugin that uses each part of the interface, for the tests."""
import numpy as np
from pydantic import BaseModel

from panoptic.plugin import (
    ActionContext, ActionError, APlugin, Clusters, Group, MapCreated, OwnVectorType, Task, Value, VectorTypeCreated,
)


class Params(BaseModel):
    size: int = 4


class VectorsTask(Task):
    def __init__(self, plugin, type_id, contents):
        super().__init__()
        self.plugin, self.type_id, self.contents = plugin, type_id, contents

    def start(self):
        rng = np.random.default_rng(0)
        size = self.plugin.params.size
        self.plugin.project.put_vectors(self.type_id, {
            c: rng.normal(k % 3 * 5, 1, size).astype(np.float32) for k, c in enumerate(self.contents)})


class TestPlugin(APlugin):
    """For the tests"""

    def __init__(self, project, plugin_path, name):
        super().__init__(name=name, project=project, plugin_path=plugin_path)
        self.params = Params()
        self.events = []
        for fn in (self.vectors, self.clusters, self.points, self.label, self.told, self.refuse, self.dim):
            self.add_action_easy(fn)
        project.on_new_contents(lambda ids: self.events.append(['new_contents', len(ids)]))
        project.on_folder_delete(lambda ids: self.events.append(['folder_delete', ids]))
        project.on_vector_type_delete(lambda i: self.events.append(['vector_type_delete', i]))

    def vectors(self, ctx: ActionContext) -> VectorTypeCreated:
        type_id = self.project.add_vector_type({'size': self.params.size})
        self.project.run_task(VectorsTask(self, type_id, self.project.contents_of(ctx)))
        return VectorTypeCreated(type_id)

    def clusters(self, ctx: ActionContext) -> Clusters:
        ids = self.project.contents_of(ctx)
        return Clusters([Group(content_ids=ids[::2], name='even'), Group(content_ids=ids[1::2], name='odd')])

    def points(self, ctx: ActionContext) -> MapCreated:
        type_id = max(self.project.vector_types())
        with self.project.vectors() as reader:
            read_at, matrix = reader.sequence(), reader.matrix(type_id)
        ids = np.frombuffer(matrix.ids, np.int64)
        xy = np.frombuffer(matrix.data, '<f4').reshape(len(ids), -1)
        return MapCreated(self.project.add_points_map('test', ids, xy[:, 0], xy[:, 1], type_id, read_at))

    def label(self, ctx: ActionContext, name: str = 'x') -> Value:
        contents = self.project.contents_of(ctx)
        tags = self.project.ensure_property('label', 'label', 'multi_tags', group='test', readonly=True)
        score = self.project.ensure_property('score', 'score', 'number', group='test')
        self.project.set_values(tags, {c: [name, 'all'] for c in contents}, color=3)
        self.project.set_values(score, {c: 0.5 for c in contents})
        return Value([tags, score])

    def told(self, ctx: ActionContext) -> Value:
        return Value(self.events)

    def dim(self, ctx: ActionContext, vectors: OwnVectorType = None) -> Value:
        return Value(vectors.dim)

    def refuse(self, ctx: ActionContext) -> Value:
        raise ActionError('No')


plugin_class = TestPlugin

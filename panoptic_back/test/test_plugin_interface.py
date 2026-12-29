"""Writes made by a plugin through PluginProjectInterface.

They bypass Project, so the interface itself must tell the project's data follower,
otherwise connected clients never fetch the new delta.
"""
from enum import Enum

import pytest
from pydantic import BaseModel, ValidationError

from panoptic.core.databases.datadb.models import DataCommit, Sha1Value
from panoptic.core.plugin.plugin import APlugin
from panoptic.core.project.project import Project


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / 'proj')
    p.start()
    yield p
    p.close()


@pytest.fixture
def fired(project):
    calls = []
    project.follower.subscribe(lambda change: calls.append(change.sequence))
    return calls


def test_plugin_writes_fire_on_commit(project, fired):
    plugin = project.make_plugin_interface('plugin')

    prop = plugin.add_property('score', 'number', 'sha1')
    assert len(fired) == 1

    sha1 = 'abc' + '0' * 37   # a 40-hex image the project knows (data.db refuses others)
    from panoptic_datadb import codec
    with project._data_writer() as w:
        from panoptic_datadb.table_ids import CONTENTS
        from panoptic_datadb.writer import Create
        fid = w.writer.register_contents([codec.hash_from_hex(sha1)])[codec.hash_from_hex(sha1)]
        w.writer.commit('import', None, [Create(CONTENTS, fid, {'hash': codec.hash_from_hex(sha1)})])
    assert len(fired) == 2   # the project's own write
    plugin.apply_commit(DataCommit(sha1_values=[Sha1Value(property_id=prop.id, sha1=sha1, value=3)]))
    assert len(fired) == 3


def test_add_property_group(project, fired):
    plugin = project.make_plugin_interface('plugin')

    group = plugin.add_property_group('Colors')
    prop = plugin.add_property('color_H', 'number', 'sha1', property_group_id=group.id)

    assert [(g.id, g.name) for g in plugin.get_property_groups()] == [(group.id, 'Colors')]
    assert next(p for p in project.get_properties() if p.id == prop.id).property_group_id == group.id
    assert len(fired) == 2


class Mode(Enum):
    fast = 'fast'
    slow = 'slow'


class Params(BaseModel):
    mode: Mode = Mode.fast
    size: int = 1


class ParamsPlugin(APlugin):
    def __init__(self, name, project, plugin_path):
        super().__init__(name=name, project=project, plugin_path=plugin_path)
        self.params = Params()


def test_update_params_validates_and_saves_enums(project):
    plugin = ParamsPlugin('plugin', project.make_plugin_interface('plugin'), '')

    plugin.update_params({'mode': 'slow', 'size': '3'})
    assert plugin.params == Params(mode=Mode.slow, size=3)
    assert plugin.project.load_params() == {'mode': 'slow', 'size': 3}

    reloaded = ParamsPlugin('plugin', project.make_plugin_interface('plugin'), '')
    reloaded.start()
    assert reloaded.params == Params(mode=Mode.slow, size=3)

    with pytest.raises(ValidationError):
        plugin.update_params({'mode': 'unknown'})
    assert plugin.params.mode == Mode.slow

from enum import Enum

import pytest

from panoptic.core.plugin.action_registry import ActionRegistry
from panoptic.models.action_models import ActionContext


class Model(Enum):
    clip = "openai/clip"
    dino = "facebook/dino"
    siglip = "google/siglip"


def create(ctx, model: Model = Model.clip, high_resolution: bool = False, keep_ratio: bool = True):
    """Create a vector type.
    @model: the model
    @high_resolution: dino only
    @keep_ratio: siglip only
    """
    return dict(model=model, high_resolution=high_resolution, keep_ratio=keep_ratio)


@pytest.fixture
def registry():
    registry = ActionRegistry()
    registry.easy_add('ML', create, ['vector_type'], visible_if={
        'high_resolution': {'model': [Model.dino]},
        'keep_ratio': {'model': [Model.siglip.value]},
    })
    return registry


def test_conditions_are_sent_to_the_ui(registry):
    params = {p.name: p for p in registry.get_all()['ML.create'].params}
    assert params['model'].visible_if is None
    assert params['high_resolution'].visible_if[0].model_dump() == {'param': 'model', 'values': ['facebook/dino']}
    assert params['keep_ratio'].visible_if[0].model_dump() == {'param': 'model', 'values': ['google/siglip']}


@pytest.mark.parametrize("model,expected", [
    ('facebook/dino', (True, True)),     # keep_ratio hidden: its default
    ('google/siglip', (False, False)),   # high_resolution hidden: its default
    (None, (False, True)),               # model left to its default (clip): both hidden
])
def test_hidden_params_keep_their_default(registry, model, expected):
    inputs = {'high_resolution': True, 'keep_ratio': False}
    if model:
        inputs['model'] = model
    res = registry.call('ML.create', ActionContext(ui_inputs=inputs))
    assert (res['high_resolution'], res['keep_ratio']) == expected


def test_unknown_parameter_is_rejected():
    with pytest.raises(ValueError, match='typo'):
        ActionRegistry().easy_add('ML', create, visible_if={'typo': {'model': ['x']}})


def cluster(ctx, nb_clusters: int = 10, percent: float = 50.0, assign: bool = True):
    return dict(nb_clusters=nb_clusters, percent=percent, assign=assign)


@pytest.mark.parametrize("inputs,expected", [
    ({'nb_clusters': 4, 'percent': 12.5, 'assign': False}, (4, 12.5, False)),
    # the browser sends a number field it cannot parse as a string: emptied, or mid-typing
    ({'nb_clusters': '', 'percent': ' ', 'assign': ''}, (10, 50.0, True)),
    ({'nb_clusters': '-', 'percent': 'nan', 'assign': 'maybe'}, (10, 50.0, True)),
    ({'nb_clusters': ' 7 ', 'percent': '2.5', 'assign': 'false'}, (7, 2.5, False)),
    ({'nb_clusters': '3.0', 'percent': '3', 'assign': 'True'}, (3, 3.0, True)),
])
def test_number_and_bool_inputs_sent_as_strings(inputs, expected):
    registry = ActionRegistry()
    registry.easy_add('ML', cluster, ['group'])
    res = registry.call('ML.cluster', ActionContext(ui_inputs=inputs))
    assert (res['nb_clusters'], res['percent'], res['assign']) == expected
    assert type(res['nb_clusters']) is int and type(res['percent']) is float

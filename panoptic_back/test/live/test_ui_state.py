"""What a user keeps in a project (tabs, ui data) and across projects (user data)."""
import pytest

from live_client import RequestFailed


def test_tabs_belong_to_their_user(alice, bob):
    alice.put('/tabs/t1', {'state': {'name': 'one'}, 'selection': [1]})
    alice.put('/tabs/t1', {'state': {'name': 'two'}})   # the selection left out is kept
    tab, = alice.get('/tabs')
    assert (tab['id'], tab['state'], tab['selection']) == ('t1', {'name': 'two'}, [1])
    assert bob.get('/tabs') == []
    for write in (lambda: bob.put('/tabs/t1', {'state': {}}), lambda: bob.delete('/tabs/t1')):
        with pytest.raises(RequestFailed) as refused:
            write()
        assert refused.value.status == 404
    assert alice.get('/tabs') == [tab]
    alice.delete('/tabs/t1')
    with pytest.raises(RequestFailed) as refused:
        alice.delete('/tabs/t1')
    assert refused.value.status == 404 and alice.get('/tabs') == []


def test_ui_data_is_per_user(alice, bob):
    alice.post('/ui_data', {'a/b': {'zoom': 3}, 'c': [1], 'd': False})
    assert alice.get('/ui_data') == {'a/b': {'zoom': 3}, 'c': [1], 'd': False} and bob.get('/ui_data') == {}
    alice.post('/ui_data', {'c': None, 'd': True})   # null forgets the key, the others stay
    assert alice.get('/ui_data') == {'a/b': {'zoom': 3}, 'd': True}


def test_user_data_follows_the_user_of_the_connection(alice, bob):
    alice.post('/user_data', {'key': 'lang', 'data': 'fr'}, project=False)
    assert alice.get('/user_data/lang', project=False) == 'fr'
    assert bob.get('/user_data/lang', project=False) is None


def test_ui_writes_are_not_commits(alice, bob, synced):
    before = synced(alice, bob).sequence
    alice.put('/tabs/t', {'state': {}})
    alice.post('/ui_data', {'k': 1})
    assert synced(alice, bob).sequence == before and alice.get('/history')['undo'] == []

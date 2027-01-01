"""The backend from end to end, through its routes, on new projects."""
import io
import json
import random
import shutil
import struct
from pathlib import Path

import pytest
from PIL import Image

from app.client import Client, Copy, Refused
from server_harness import SocketRecorder


def refused(status, call, *args, **more):
    with pytest.raises(Refused) as e:
        call(*args, **more)
    assert e.value.status == status, e.value


def synced(copy: Copy) -> Copy:
    """The copy moved by a delta is the project loaded now."""
    now, loaded = copy.follow().view(), Copy(copy.client).view()
    for part in now:
        for name in now[part].keys() | loaded[part].keys():
            assert now[part].get(name) == loaded[part].get(name), (part, name)
    return copy


def with_instances(client, n=4) -> list[int]:
    contents = sorted(Copy(client).rows['content'])[:n]
    done = client.commit(instances=[{'id': -k, 'contents': [c]} for k, c in enumerate(contents, 1)])
    return list(done['ids']['instances'].values())


# --- Import

def test_import(client, images):
    copy = Copy(client)
    folder, made = images
    assert {row[0].strip('"') for row in copy.rows['content'].values()} == set(made['sha1_to_paths'])
    assert len(copy.rows['file']) == len(made['files']) and not copy.rows['instance']
    assert {f['name'] for f in copy.small['folders'].values()} == {'set', 'a', 'b', 'deep'}
    widths = copy.column('width')
    assert set(widths) == set(copy.rows['content']) and min(widths.values()) == 48
    assert client.run('count.rows')['values'] == {
        'instances': 0, 'contents': 27, 'subcontents': 0, 'files': 30, 'contents_with_instance': 0}
    assert client.run('count.images')['values'] == {'contents': 27, 'small': 27, 'types': {'1': 27}}
    counts = client.run('count.folders', {'level': 'content'})['values']
    assert max(counts.values()) == 27 and len(counts) == 4
    assert client.get('/history')['undo'] == []


def test_scan_again(client, images, tmp_path):
    folder = tmp_path / 'other'
    shutil.copytree(images[0] / 'a', folder)
    client.run('import.folder', {'path': str(folder)})
    copy = Copy(client)
    source, = (i for i, s in copy.small['file_sources'].items() if s['root_url'].endswith('other'))
    (folder / 'img_a00.png').unlink()
    Image.new('RGB', (30, 30), 'red').save(folder / 'new.png')
    client.run('import.resync', {'source_id': source})
    status = client.get(f'/sources/{source}')
    assert len(status['missing']) == 1 and status['last_scan']['finished_at'] and not status['last_scan']['error']
    synced(copy)
    assert len(copy.rows['content']) == 28


def test_a_deleted_file_is_not_imported_again(client, images):
    copy = Copy(client)
    file_id = min(copy.rows['file'])
    client.commit(delete={'files': [file_id]})
    source = min(copy.small['file_sources'])
    client.run('import.resync', {'source_id': source})
    assert file_id not in synced(copy).rows['file'] and len(copy.rows['file']) == 29


# --- Changes

def test_commit_undo_redo(client):
    copy = Copy(client)
    ids = with_instances(client)
    contents = sorted(copy.rows['content'])[:4]
    done = client.commit(
        property_groups=[{'id': -1, 'name': 'group'}],
        properties=[{'id': -1, 'name': 'text', 'dtype': 'text', 'mode': 'instance', 'property_group_id': -1},
                    {'id': -2, 'name': 'tags', 'dtype': 'multi_tags', 'mode': 'content'}],
        tags=[{'id': -1, 'property_id': -2, 'value': 'red', 'color': 1},
              {'id': -2, 'property_id': -2, 'value': 'blue', 'parents': [-1]}],
        values=[{'property_id': -1, 'ids': ids, 'values': ['a', 'b', None, 'd']},
                {'property_id': -2, 'ids': contents[:2], 'values': [[-1], [-1, -2]]}])
    text, tags = done['ids']['properties']['-1'], done['ids']['properties']['-2']
    red, blue = done['ids']['tags']['-1'], done['ids']['tags']['-2']
    synced(copy)
    assert copy.values[text] == {ids[0]: 'a', ids[1]: 'b', ids[3]: 'd'}
    assert copy.values[tags] == {contents[0]: [red], contents[1]: [red, blue]}
    before = json.dumps(copy.view(), sort_keys=True, default=str)

    client.commit(add_tags=[{'property_id': tags, 'ids': contents, 'tags': [blue]}])
    client.commit(merge_tags=[red, blue])
    assert synced(copy).values[tags] == {c: [red] for c in contents}
    client.post('/undo'), client.post('/undo')
    assert json.dumps(synced(copy).view(), sort_keys=True, default=str) == before
    client.post('/redo'), client.post('/redo')
    assert synced(copy).values[tags] == {c: [red] for c in contents}

    client.commit(delete={'properties': [tags], 'instances': 'all'})
    assert tags not in synced(copy).small['properties'] and not copy.rows['instance']
    assert len(client.get('/deleted/tag_lists')) == 1   # the property is hidden with it
    client.post('/undo')
    assert len(synced(copy).rows['instance']) == 4
    commit = client.get('/commits')[0]
    client.post('/commits/active', {'id': commit['id'], 'active': True})
    assert not synced(copy).rows['instance']


def test_refusals(client):
    copy = Copy(client)
    width = next(i for i, p in copy.small['properties'].items() if p['name'] == 'width')
    refused(400, client.commit, values=[{'property_id': width, 'ids': [1], 'values': [3]}])
    refused(400, client.commit, instances=[{'id': -1, 'contents': [999]}])
    refused(422, client.commit, instances=[{'id': -1, 'contents': [1], 'other': 1}])
    refused(404, client.post, '/commits/active', {'id': 999, 'active': False})
    refused(400, client.get, '/columns/999', raw=True)
    refused(404, client.get, '/images/999', raw=True)
    refused(400, client.post, '/undo')
    assert synced(copy).view() == copy.view()


def test_random_changes(client):
    """Whatever is changed, undone or erased, a client that follows has what a new one loads."""
    rng = random.Random(4)
    copy = Copy(client)
    contents = sorted(copy.rows['content'])
    done = client.commit(properties=[
        {'id': -k, 'name': f'p{k}', 'dtype': dtype, 'mode': mode} for k, (dtype, mode) in enumerate(
            [('text', 'instance'), ('number', 'content'), ('multi_tags', 'instance'), ('tag', 'content'),
             ('checkbox', 'content'), ('date', 'instance'), ('weighted_multi_tags', 'content')], 1)])
    text, number, multi, tag, check, date, weighted = done['ids']['properties'].values()
    client.commit(tags=[{'id': -10 * p - k, 'property_id': p, 'value': f't{k}'} for p in (multi, tag, weighted)
                        for k in range(1, 5)])
    instances = with_instances(client, 10)

    def tag_of(pid):
        tags = [i for i, t in copy.small['tags'].items() if t['list_id'] == copy.small['properties'][pid]['tag_list_id']]
        return rng.choice(tags)

    def write():
        pid = rng.choice([p for p in (text, number, multi, tag, check, date, weighted) if p in copy.small['properties']])
        mode = copy.small['properties'][pid]['mode']
        rows = sorted(copy.rows['instance' if mode == 'instance' else 'content'])
        make = {text: lambda: rng.choice('abc'), number: lambda: rng.random(), check: lambda: rng.random() < .5,
                date: lambda: '2024-01-0%d' % rng.randint(1, 9), multi: lambda: [tag_of(multi)],
                tag: lambda: tag_of(tag), weighted: lambda: [[tag_of(weighted), 0.5]]}[pid]
        ids = rng.sample(rows, min(3, len(rows)))
        client.commit(values=[{'property_id': pid, 'ids': ids,
                               'values': [make() if rng.random() < .8 else None for _ in ids]}])

    def delete():
        part, rows = rng.choice([('instances', copy.rows['instance']), ('contents', copy.rows['content']),
                                 ('files', copy.rows['file'])])
        client.commit(delete={part: [rng.choice(sorted(rows))]})

    def drop_property():
        client.commit(delete={'properties': [rng.choice([text, number])]})

    def tag_change():
        ids = rng.sample([i for i, t in copy.small['tags'].items()
                          if t['list_id'] == copy.small['properties'][multi]['tag_list_id']], 2)
        client.commit(**rng.choice([{'delete': {'tags': ids[:1]}}, {'merge_tags': ids}]))

    steps = [write] * 8 + [delete, drop_property, tag_change, tag_change] + [lambda: client.post('/undo')] * 4 + \
            [lambda: client.post('/redo')] * 2 + [lambda: client.run('data.eraseDeleted')]
    done = 0
    for _ in range(150):
        try:
            rng.choice(steps)()
            done += 1
        except Refused as e:
            assert e.status == 400
        except (IndexError, KeyError, ValueError):   # nothing left of the kind
            pass
        if rng.random() < .4:
            synced(copy)
    synced(copy)
    assert done > 80 and contents and instances


def test_sockets(server, client):
    """A change is told to every client of the project, that reads the delta; each user undoes their own."""
    app = lambda method, path, body=None, who=client: who.call(method, path, body, project=False)
    bob_id = app('POST', '/users', {'name': 'Bob'})['id']
    sockets, clients = [], []
    for name in ('one', 'two'):
        sockets.append(SocketRecorder(server.url, name))
        sockets[-1].connect()
        clients.append(Client(server.url, name))
        clients[-1].api.project_id = client.api.project_id
        app('POST', '/load', {'id': client.api.project_id}, clients[-1])
    one, two = clients
    app('POST', '/connect_user', {'user_id': bob_id}, two)
    copy, mark = Copy(two), sockets[1].mark()
    pid = one.commit(properties=[{'id': -1, 'name': 'p', 'dtype': 'number', 'mode': 'content'}])['ids']['properties']['-1']
    told = sockets[1].wait_for('changed', lambda e: e['store'] == 'data', since=mark)
    assert told['project_id'] == client.api.project_id and pid in synced(copy).small['properties']
    refused(400, two.post, '/undo')
    two.commit(values=[{'property_id': pid, 'ids': [1], 'values': [5]}])
    one.post('/undo'), one.post('/redo')
    assert synced(copy).values[pid] == {1: 5}
    assert [c['author'] for c in client.get('/commits')[:2]] == [bob_id, 'default']
    app('POST', '/close', {'id': client.api.project_id}, one)
    for socket in sockets:
        socket.disconnect()
    app('DELETE', f'/users/{bob_id}')


# --- Images, vectors, plugins

def test_images(client, images):
    copy = Copy(client)
    ids = sorted(copy.rows['content'])
    for size in (None, 32, 200, 1000, 4000):
        response = client.get(f'/images/{ids[0]}' + (f'?size={size}' if size else ''), raw=True)
        full = max(copy.column('width')[ids[0]], copy.column('height')[ids[0]])
        assert max(Image.open(io.BytesIO(response.content)).size) == (min(64, full) if size == 32 else full)
    assert Image.open(io.BytesIO(client.get(f'/images/{ids[0]}/original', raw=True).content)).format in ('PNG', 'JPEG')
    data = client.post('/small_images/16', {'ids': [*ids[:3], 999]}, raw=True).content
    n, = struct.unpack_from('<i', data)
    assert struct.unpack_from('<6i', data, 4) == (*ids[:3], 768, 768, 768) and len(data) == 4 + 24 + 3 * 768 and n == 3
    colors = client.get('/colors')
    assert colors['ids'] == ids and all(0 <= c < 2 ** 24 for c in colors['colors'])

    new = client.post('/image_types', {'name': 'tiny', 'format': 'webp', 'max_width': 40, 'max_height': 40})
    client.run('thumbnails.generate', {'type_ids': [new['id']]})
    assert {t['name']: t['image_count'] for t in client.get('/image_types')} == {'large': 27, 'tiny': 27}
    client.call('DELETE', f"/image_types/{new['id']}")
    refused(404, client.run, 'thumbnails.generate', {'type_ids': [new['id']]})


@pytest.fixture
def plugin(server, client):
    host = Client(server.url)
    host.post('/plugins', {'name': 'tester', 'location': str(Path(__file__).parent / 'plugin'), 'kind': 'path'},
              project=False)
    # a project already open takes it when its plugins are set
    host.post('/update_project', {'id': client.api.project_id, 'excluded_plugins': []}, project=False)
    client.idle()
    assert [(p['name'], p['running']) for p in client.get('/plugins_info')] == [('tester', True)]
    yield client
    host.call('DELETE', '/plugins/tester', project=False)


def test_plugin(plugin):
    client, copy = plugin, Copy(plugin)
    ids = sorted(copy.rows['content'])
    client.post('/plugin_params', {'plugin': 'tester', 'params': {'size': 100}})
    created = client.run('tester.vectors')
    assert created['kind'] == 'vector_type_created'
    type_id = created['vector_type_id']
    vector_type, = client.get('/vector_types')['vector_types']
    assert (vector_type['dim'], vector_type['vector_count'], vector_type['source']) == (100, 27, 'tester')
    client.post('/default_vectors', {'id': type_id})
    assert client.get('/vector_types')['default_vector_id'] == type_id
    assert client.run('tester.dim', {'vectors': type_id})['value'] == 100
    refused(404, client.run, 'tester.dim', {'vectors': 999})
    assert len(client.run('tester.clusters', content_ids=ids[:5])['groups'][0]['content_ids']) == 3

    map_id = client.run('tester.points')['map_id']
    kept, = client.get('/maps')
    assert (kept['id'], kept['count'], kept['out_of_date']) == (map_id, 27, False)
    data = client.get(f'/maps/{map_id}/points', raw=True).content
    assert list(struct.unpack_from('<27i', data)) == ids and len(data) == 27 * 12

    tags, score = client.run('tester.label', {'name': 'y'}, content_ids=ids[:2])['value']
    names = {i: t['value'] for i, t in synced(copy).small['tags'].items()}
    assert {names[t] for t in copy.values[tags][ids[0]]} == {'y', 'all'} and copy.values[score] == {i: .5 for i in ids[:2]}
    refused(400, client.commit, values=[{'property_id': tags, 'ids': [ids[0]], 'values': [None]}])
    client.post('/undo')   # the four commits of the action at once
    assert tags not in synced(copy).small['properties']
    refused(400, client.post, '/undo')

    client.commit(delete={'folders': [min(copy.small['folders'])]})
    client.idle()
    client.call('DELETE', f'/vector_types/{type_id}')
    events = client.run('tester.told')['value']
    assert [e[0] for e in events] == ['folder_delete', 'vector_type_delete'] and len(events[0][1]) == 4
    client.post('/plugin/stop', {'name': 'tester'})
    refused(404, client.run, 'tester.told')


def test_dendro(plugin):
    pytest.importorskip('scipy')
    client = plugin
    ids = sorted(Copy(client).rows['content'])
    type_id = client.run('tester.vectors')['vector_type_id']
    ask = lambda **more: client.run('dendro.tree', {'vector_type_id': type_id, 'content_ids': ids + ids[:2], **more})
    first = ask()
    again = ask()
    assert again.headers['X-Dendro-Key'] == first.headers['X-Dendro-Key']
    head = struct.unpack_from('<8i', first.content)
    assert head[1:3] == (0, 27) and len(again.content) == len(first.content)
    body = {'key': int(first.headers['X-Dendro-Key'])}
    kept = client.post('/dendro/score', {**body, 'pos': [[0, 3]]}, raw=True).content
    assert len(kept) == 27 * 4
    assert client.get('/maps') == []
    refused(404, client.post, '/dendro/score', {'key': 99, 'pos': [[0, 3]]}, raw=True)


# --- Erase

def test_erase(client):
    copy = Copy(client)
    ids = with_instances(client)
    content = min(copy.rows['content'])
    client.commit(delete={'instances': ids[:1], 'contents': [content]})
    erased = client.run('data.eraseDeleted')
    assert erased['count'] >= 2
    synced(copy)
    assert client.run('count.images')['values']['small'] == 26
    commits = client.get('/commits')
    client.run('data.compact', {'commit_id': commits[0]['id']})
    assert not any(c['switchable'] for c in client.get('/commits'))
    assert client.get('/history')['undo'] == []
    client.run('data.clean')
    assert client.run('data.integrity')['count'] == 0
    refused(400, client.post, '/undo')


def test_source_delete_purges_and_raw_delete_stays_undoable(client):
    copy = Copy(client)
    sid, = copy.small['file_sources']
    contents = set(copy.rows['content'])
    files = set(copy.rows['file'])
    # another deleted object, unrelated to the source: it stays listed and restorable
    pid = client.commit(properties=[
        {'id': -1, 'name': 'keep', 'dtype': 'text', 'mode': 'instance'}])['ids']['properties']['-1']
    client.commit(delete={'properties': [pid]})

    # a raw commit delete is still a soft delete that can be undone
    client.commit(delete={'sources': [sid]})
    synced(copy)
    assert not copy.small['file_sources'] and not copy.rows['content'] and not copy.rows['file']
    client.post('/undo')
    synced(copy)
    assert sid in copy.small['file_sources']
    assert set(copy.rows['content']) == contents and set(copy.rows['file']) == files

    # the action is the permanent path
    history_before = [e['id'] for e in client.get('/history')['undo']]
    result = client.run('source.delete', {'source_id': sid})
    assert result is None
    synced(copy)
    assert not copy.small['file_sources'] and not copy.small['folders']
    assert not copy.rows['content'] and not copy.rows['file']
    # the purge left no undo entry of its own
    assert [e['id'] for e in client.get('/history')['undo']] == history_before
    assert client.run('data.integrity')['count'] == 0
    assert [d['id'] for d in client.get('/deleted/properties')] == [pid]
    client.post('/undo')   # the unrelated deleted property is still restorable; the source is not
    state = synced(copy).small
    assert pid in state['properties'] and not state['file_sources'] and not copy.rows['content']


def test_source_purge_action_erases_a_soft_deleted_source(client):
    copy = Copy(client)
    sid, = copy.small['file_sources']
    contents = set(copy.rows['content'])
    client.commit(delete={'sources': [sid]})
    synced(copy)
    assert not copy.rows['content']
    done = client.run('source.purge', {'source_id': sid})
    assert done['kind'] == 'maintenance' and done['reload'] is True and done['count'] == len(contents) + 1
    synced(copy)
    assert not copy.small['file_sources'] and not copy.rows['content']
    refused(400, client.post, '/undo')
    assert client.run('data.integrity')['count'] == 0
    again = client.run('source.purge', {'source_id': sid})
    assert again['count'] == 0 and again['reload'] is False


# --- CSV

def upload(client, text: str) -> dict:
    return client.call('POST', '/uploads', files={'file': ('values.csv', text.encode())})


def test_csv(client):
    copy = Copy(client)
    a, b, *_ = with_instances(client)
    contents = sorted(copy.rows['content'])
    text = ('id;content_id;note[text];n[number];when[date];t[multi_tags];width[number];bad[zones]\n'
            f'{a};;hello;1,5;2024-01-02;"red,blue";3;\n{b};;;x;;;;\n'
            f'500;{contents[5]};new;2;;red;;\n500;{contents[6]};other;2;;;;\n501;;;;;;;\n{a};;bye;1,5;;;;\n')
    sent = upload(client, text)
    assert sent['key'] == 'id' and sent['ignored'] == {'6': 'width'} and list(sent['errors']) == ['7']
    options = {'upload_id': sent['upload_id'], 'ignore_empty': True}
    checked = client.run('import.check', options)['value']
    assert checked['missing_rows'] == [[4, '501', 'no_content']]
    preview = checked['preview']
    assert (preview['created'], preview['attached'], preview['failed']) == (1, 1, 1)
    assert preview['conflicts'] == [[3, 'note'], [5, 'note']], preview
    before = json.dumps(synced(copy).view(), sort_keys=True, default=str)
    client.run('import.csv', options)
    synced(copy)
    assert copy.rows['instance'][500] == contents[5:7]
    assert copy.column('note') == {a: 'hello', 500: 'new'} and copy.column('n') == {a: 1.5, 500: 2}
    names = {i: t['value'] for i, t in copy.small['tags'].items()}
    assert {names[t] for t in copy.column('t')[a]} == {'red', 'blue'}
    assert not (client.folder / 'imports' / sent['upload_id']).exists()

    # what is exported is imported back without a change
    done = client.run('export.data', {'properties': [i for i, p in copy.small['properties'].items()], 'name': 'out',
                                      'copy_images': True, 'content_id_column': True})
    out = Path(done['path'])
    assert len(list((out / 'images').iterdir())) == 5 and done['missing_images'] == 0
    again = client.run('import.check', {'upload_id': upload(client, (out / 'data.csv').read_text())['upload_id']})
    assert again['value']['missing_rows'] == []
    assert not any(v for v in again['value']['preview'].values()), again

    client.post('/undo')
    assert json.dumps(synced(copy).view(), sort_keys=True, default=str) == before


def test_csv_by_path_and_tags(client):
    copy = Copy(client)
    sent = upload(client, 'path;kind[tag]\na/img_a00.png;x\nset/b/img_b01.png;"y, z"\nno.png;x\n')
    options = {'upload_id': sent['upload_id'], 'relative': True}
    assert client.run('import.check', options)['value']['missing_rows'] == [[2, 'no.png', 'path_not_found']]
    client.run('import.csv', options)
    synced(copy)
    assert len(copy.column('kind')) == 2 and {t['value'] for t in copy.small['tags'].values()} == {'x', 'y, z'}
    pid, = (i for i, p in copy.small['properties'].items() if p['name'] == 'kind')
    sent = upload(client, 'x;3;\nnew;4;x\n')
    client.run('import.tags', {'upload_id': sent['upload_id'], 'property_id': pid})
    tags = {t['value']: t for t in synced(copy).small['tags'].values()}
    assert tags['new']['parents'] == [tags['x']['id']] and tags['new']['color'] == 4

    done = client.run('export.data', {'properties': [pid], 'level': 'content'})
    text = (Path(done['path']) / 'data.csv').read_text()
    assert text.splitlines()[0] == 'content_id;kind[tag]' and len(text.splitlines()) == 28
    sent = upload(client, text)
    assert not any(client.run('import.check', {'upload_id': sent['upload_id']})['value']['preview'].values())


# --- Projects, users, interface

def test_projects(server, client, tmp_path):
    socket = SocketRecorder(server.url, 'browser')
    socket.connect()
    client.api.connection_id = 'browser'
    app = lambda method, path, body=None: client.call(method, path, body, project=False)
    project_id = client.api.project_id
    client.call('PUT', '/tabs/t1', {'name': 'tab'})
    client.call('PUT', '/tabs/t1/selection', [1, 2])
    client.post('/ui_data', {'a': 1, 'b': None})
    assert client.get('/tabs') == [{'id': 't1', 'state': {'name': 'tab'}, 'selection': [1, 2]}]
    assert client.get('/ui_data') == {'a': 1}
    before = Copy(client).view()
    app('POST', '/close', {'id': project_id})
    app('POST', '/load', {'id': project_id})
    assert Copy(client).view() == before and client.get('/tabs')
    assert client.get('/history') == {'undo': [], 'redo': []}

    copied = tmp_path / 'copied'
    app('POST', '/close', {'id': project_id})
    shutil.copytree(client.folder, copied)
    refused(409, app, 'POST', '/import_project', {'folder': str(copied)})
    app('POST', '/import_project', {'folder': str(copied), 'moved': True})
    row, = (p for p in app('GET', '/projects') if p['id'] == project_id)
    assert row['folder'] == str(copied)
    refused(400, app, 'POST', '/create_project', {'name': 'x', 'folder': str(copied)})
    socket.disconnect()

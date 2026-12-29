"""Random histories of sources, folders, files, contents, instance lists, tag parents, groups and `writer`, against
an independent model of the contract that computes everything again from zero.

Each history runs with two writers and on a twin that is never compacted; two clients follow the changes."""
import collections
import json
import random

import pytest

from harness import Db
from test_stress import Front, loaded
from panoptic_db.data import compaction, resolver
from panoptic_db.data.codec import ValueTypeError
from panoptic_db.data.errors import WriteError
from panoptic_db.data.reader import Reader
from panoptic_db.data.schema import open_data_db
from panoptic_db.data.table_ids import (
    CONTENTS, FILES, FILE_SOURCES, FOLDERS, INSTANCES, PROPERTIES, PROPERTY_GROUPS, TABLES, TAGS, TAG_LISTS,
)
from panoptic_db.data.writer import Create, Delete, Restore, Update, Value, Writer

OBJ = (FILE_SOURCES, FOLDERS, FILES, CONTENTS, INSTANCES, TAG_LISTS, TAGS, PROPERTY_GROUPS, PROPERTIES)


class Model:

    def __init__(s):
        s.commits = {}

    def raw(s, extra=()):
        o = {}
        v = {}
        s.held = {}   # the fields of every object created, deleted or not
        for cid in sorted(s.commits):
            on, chs = s.commits[cid]
            if on:
                for c in chs:
                    s.app(o, v, s.held, c)
        for c in extra:
            s.app(o, v, s.held, c)
        return (o, v)

    @staticmethod
    def app(o, v, held, c):
        k = c[0]
        if k == 'create':
            o[c[1:3]] = held[c[1:3]] = dict(c[3])
        elif k == 'update':
            if c[1:3] in held:
                held[c[1:3]] = {**held[c[1:3]], **c[3]}
                if o[c[1:3]] is not None:
                    o[c[1:3]] = held[c[1:3]]
        elif k == 'restore':
            if c[1:3] in held:
                o[c[1:3]] = held[c[1:3]]
        elif k == 'delete':
            o[c[1:3]] = None
        else:
            v[c[1:3]] = c[3]

    @staticmethod
    def alive(o):
        memo = {}

        def al(t, i):
            k = (t, i)
            if k in memo:
                return memo[k]
            f = o.get(k)
            r = f is not None
            memo[k] = False
            if r:
                if t == FOLDERS:
                    r = al(FILE_SOURCES, f['source_id']) and (f.get('parent') is None or al(FOLDERS, f['parent']))
                elif t == FILES:
                    r = al(FOLDERS, f['folder_id']) and al(CONTENTS, f['content_id'])
                elif t == CONTENTS:
                    r = f.get('parent_id') is None or al(CONTENTS, f['parent_id'])
                elif t == TAGS:
                    r = al(TAG_LISTS, f['list_id'])
                elif t == PROPERTIES:
                    r = f.get('tag_list_id') is None or al(TAG_LISTS, f['tag_list_id'])
            memo[k] = r
            return r
        return {k for k in o if al(*k)}

    @staticmethod
    def tagtree(o, al):
        kept = {}
        cut = set()

        def reach(a, b):
            todo = [a]
            seen = set()
            while todo:
                x = todo.pop()
                if x == b:
                    return True
                if x in seen:
                    continue
                seen.add(x)
                todo += kept.get(x, [])
            return False
        for c in sorted((i for t, i in al if t == TAGS)):
            for p in sorted((p for p in o[TAGS, c].get('parents') or () if (TAGS, p) in al)):
                if reach(p, c):
                    cut.add((c, p))
                else:
                    kept.setdefault(c, []).append(p)
        return cut

    def view(s, extra=()):
        o, v = s.raw(extra)
        al = s.alive(o)
        cut = s.tagtree(o, al)
        out = {t: {} for t in OBJ}
        for t, i in al:
            f = o[t, i]
            if t == FILE_SOURCES:
                r = (f['dtype'], f.get('name'), f['root_url'])
            elif t == FOLDERS:
                r = (f['source_id'], f.get('parent'), f['name'])
            elif t == FILES:
                r = (f['folder_id'], f['content_id'], f['name'], f.get('created_at'))
            elif t == CONTENTS:
                r = (f.get('parent_id'),)
            elif t == INSTANCES:
                r = tuple((c for c in f.get('contents') or () if (CONTENTS, c) in al))
            elif t == TAGS:
                r = (f['list_id'], f.get('value'), tuple((p for p in f.get('parents') or () if (TAGS, p) in al and (i, p) not in cut)))
            elif t == PROPERTIES:
                g = f.get('property_group_id')
                r = (f['dtype'], f['mode'], f.get('name'), f.get('writer'), f.get('tag_list_id'), g if (PROPERTY_GROUPS, g) in al else None)
            else:
                r = (f.get('name'),)
            out[t][i] = r
        cells = {}
        for (p, r), x in v.items():
            if x is None or (PROPERTIES, p) not in al:
                continue
            f = o[PROPERTIES, p]
            if (INSTANCES if f['mode'] == 'instance' else CONTENTS, r) not in al:
                continue
            if f['dtype'] == 'tag' and (TAGS, x) not in al:
                continue
            cells[p, r] = x
        out['cells'] = cells
        return (out, al, cut)

    def erase(s, gone):
        for c in s.commits.values():
            new = []
            for ch in c[1]:
                if ch[0] == 'value':
                    _, p, r, x, mode, dt = ch
                    if (PROPERTIES, p) in gone or (INSTANCES if mode == 'instance' else CONTENTS, r) in gone:
                        continue
                    if dt == 'tag' and (TAGS, x) in gone:
                        ch = ('value', p, r, None, mode, dt)
                else:
                    if ch[1:3] in gone:
                        continue
                    if ch[0] in ('create', 'update'):
                        f = dict(ch[3])
                        if f.get('contents'):
                            f['contents'] = [x for x in f['contents'] if (CONTENTS, x) not in gone]
                        if f.get('parents'):
                            f['parents'] = [x for x in f['parents'] if (TAGS, x) not in gone]
                        if (PROPERTY_GROUPS, f.get('property_group_id')) in gone:
                            f['property_group_id'] = None
                        ch = (*ch[:3], f)
                new.append(ch)
            c[1] = new


def seen(conn):
    r = Reader(conn)
    out = {}
    out[FILE_SOURCES] = {i: (x['dtype'], x['name'], x['root_url']) for i, x in r.file_sources().items()}
    out[FOLDERS] = {i: (x['source_id'], x['parent'], x['name']) for i, x in r.folders().items()}
    out[FILES] = {x['id']: (x['folder_id'], x['content_id'], x['name'], x['created_at']) for x in r.files()}
    subs = {x['id']: x['parent_id'] for x in r.subcontents()}
    out[CONTENTS] = {i: (subs.get(i),) for i in r.content_hashes()}
    out[INSTANCES] = {x['id']: tuple(x['contents']) for x in r.instances()}
    out[TAG_LISTS] = {i: (x['name'],) for i, x in r.tag_lists().items()}
    out[PROPERTY_GROUPS] = {i: (x['name'],) for i, x in r.property_groups().items()}
    out[TAGS] = {i: (x['list_id'], x['value'], tuple(x['parents'] or ())) for i, x in r.tags().items()}
    P = {i: x for i, x in r.properties().items() if i > 100}
    out[PROPERTIES] = {i: (x['dtype'], x['mode'], x['name'], x['writer'], x['tag_list_id'], x['property_group_id']) for i, x in P.items()}
    cells = {}
    for p in P:
        c = r.load_column(p)
        cells.update({(p, i): v for i, v in zip(c.ids, c.values)})
    out['cells'] = cells
    return out


class Bad(Exception):
    pass


def validate(m, chs, source):
    """The contract, read naively: raises Bad when the commit must be refused."""
    before, al0, cut0 = m.view()
    o0, _ = m.raw()
    held0 = m.held
    known = set(o0) | {c[1:3] for _, cs in m.commits.values() for c in cs if c[0] != 'value'}
    objs = [c for c in chs if c[0] != 'value']
    after, al, cut = m.view(objs)
    o, _ = m.raw(objs)
    held = m.held
    created = [c[1:3] for c in chs if c[0] == 'create']
    dele = [c[1:3] for c in chs if c[0] == 'delete']
    upd = [c[1:3] for c in chs if c[0] == 'update']
    if len(set(created)) < len(created):
        raise Bad('two creates')
    first = {}
    for c in chs:
        if c[0] in ('create', 'update'):
            first.setdefault(c[1:3], c[0])
        if c[0] == 'create' and c[2] in (c[3].get('parents') or ()):
            raise Bad('own parent')
    if any((first[k] != 'create' for k in created)):
        raise Bad('update before create')
    for k in created:
        if k in known:
            raise Bad('id used')
        if k in dele:
            raise Bad('created and deleted')
    for k in upd:
        if k in dele:
            raise Bad('upd+del')
        if k not in al0 and k not in created:
            raise Bad('update of dead')
    for k in dele:
        if k not in known:
            raise Bad('delete unknown')
    rest = [c[1:3] for c in chs if c[0] == 'restore']
    for k in rest:
        if k in dele or k in upd or k in created:
            raise Bad('restored and written')
        if k not in known:
            raise Bad('restore unknown')
        if k not in held0:
            raise Bad('creation off')
        if k not in al:
            raise Bad('restored in something deleted')

    def need(t, i, w):
        if (t, i) not in al:
            raise Bad(f'{w} {t} {i} not alive')
    allobjs = {}
    for _, cs in list(m.commits.values()) + [(1, chs)]:
        for c in cs:
            if c[0] == 'create':
                allobjs[c[1:3]] = c[3]
    places = collections.Counter()
    for (t, i), f in allobjs.items():
        if t == FILES:
            places[t, f['folder_id'], f['name']] += 1
        if t == FOLDERS:
            places[(t, 'root', f['source_id']) if f.get('parent') is None else (t, f['parent'], f['name'])] += 1
    if any((n > 1 for n in places.values())):
        raise Bad('place taken')
    for c in chs:
        if c[0] in ('create', 'update'):
            t, i, f = c[1:]
            if (t, i) not in al:
                raise Bad('written row not alive')
            if f.get('source_id'):
                need(FILE_SOURCES, f['source_id'], 'source')
            if f.get('parent'):
                need(FOLDERS, f['parent'], 'parent')
                if o[FOLDERS, f['parent']]['source_id'] != f['source_id']:
                    raise Bad('other source')
            if f.get('folder_id'):
                need(FOLDERS, f['folder_id'], 'folder')
            if f.get('content_id'):
                need(CONTENTS, f['content_id'], 'content')
                if o[CONTENTS, f['content_id']].get('parent_id'):
                    raise Bad('file on sub')
            if f.get('parent_id'):
                need(CONTENTS, f['parent_id'], 'content parent')
                if o[CONTENTS, f['parent_id']].get('parent_id'):
                    raise Bad('sub of sub')
            for x in f.get('contents') or ():
                need(CONTENTS, x, 'list content')
            if f.get('list_id'):
                need(TAG_LISTS, f['list_id'], 'list')
            if f.get('tag_list_id'):
                need(TAG_LISTS, f['tag_list_id'], 'list')
            for x in f.get('parents') or ():
                need(TAGS, x, 'tag parent')
                if o[TAGS, x]['list_id'] != o[t, i]['list_id']:
                    raise Bad('other list')
            g = f.get('property_group_id')
            if g:
                need(PROPERTY_GROUPS, g, 'group')
        elif c[0] == 'value':
            _, p, r, x, mode, dt = c
            need(PROPERTIES, p, 'prop')
            need(INSTANCES if mode == 'instance' else CONTENTS, r, 'row')
            w = o[PROPERTIES, p].get('writer')
            if w is not None and w != source:
                raise Bad('writer')
            if dt == 'tag' and x is not None:
                need(TAGS, x, 'tag')
                if o[TAGS, x]['list_id'] != o[PROPERTIES, p]['tag_list_id']:
                    raise Bad('tag list')

    def links(oo, aa):
        return {(i, p) for t, i in aa if t == TAGS for p in oo[TAGS, i].get('parents') or () if (TAGS, p) in aa}
    shown0 = {(i, p) for t, i in al0 if t == TAGS for p in o0[TAGS, i].get('parents') or ()} - cut0
    added = {(c[2], p) for c in chs if c[0] in ('create', 'update') and c[1] == TAGS for p in c[3].get('parents') or ()} - shown0
    added |= {(i, p) for t, i in rest if t == TAGS and (t, i) not in al0 for p in held[t, i].get('parents') or ()}
    L = links(o, al)
    up = collections.defaultdict(set)
    for a, b in L:
        up[a].add(b)

    def reach(a, b):
        todo = [a]
        sn = set()
        while todo:
            x = todo.pop()
            if x == b:
                return True
            if x in sn:
                continue
            sn.add(x)
            todo += up[x]
        return False
    may = any((l in L and reach(l[1], l[0]) for l in added))
    must = bool(added & cut)
    return (may, must)


def run(folder, monkeypatch, seed, steps):
    rng = random.Random(seed)
    d = Db(folder / 'a.db')
    twin = Db(folder / 'b.db')
    other = Writer(open_data_db(folder / 'a.db'))
    wr = [d.writer, other]
    if rng.random() < 0.5:
        monkeypatch.setattr(resolver, '_RANGE_MIN', 1)
        monkeypatch.setattr(resolver, '_RANGE_SHARE', 10 ** 9)
    if rng.random() < 0.3:
        for name in ('SCAN_ROWS_OVER', 'REBUILD_LOG_MIN_KEYS', 'REBUILD_LOG_OVER'):
            monkeypatch.setattr(compaction, name, 0)
    m = Model()
    o = []
    for t in OBJ:
        for i, ch in d.conn.execute('SELECT k1,changes FROM entity_log WHERE table_id=? AND commit_id>0', (t,)):
            f = json.loads(ch)
            f.pop('hash', None)
            f.pop('kind', None)
            o.append(('create', t, i, f))
    m.commits[d.setup] = [1, o]
    fast, late = (Front(d.conn), Front(d.conn))
    base = 0
    folded = set()   # objects compacted with their creation off: the twin still knows it, the file does not
    uniq = [0]
    ids = collections.defaultdict(list)
    for c in o:
        ids[c[1]].append(c[2])
    freed = collections.defaultdict(set)

    def nid(t):
        if freed[t] and rng.random() < 0.6:
            return freed[t].pop()
        a = wr[rng.random() < 0.5].reserve_ids(TABLES[t].table, 1)[0]
        b = twin.writer.reserve_ids(TABLES[t].table, 1)[0]
        assert a == b, (a, b)
        return a

    def pick(t, al, dead=0.08):
        pool = [i for i in ids[t] if (t, i) in al]
        if rng.random() < dead or not pool:
            pool = ids[t]
        return rng.choice(pool) if pool else 1

    def change(al, o, new):
        k = rng.choices(['src', 'fol', 'fil', 'con', 'sub', 'ins', 'list', 'tag', 'grp', 'prop', 'usrc', 'uins', 'utag', 'ulist', 'uprop', 'ugrp', 'del', 'val', 'back'], [1, 3, 4, 2, 2, 2, 0.5, 2, 0.7, 1, 1, 3, 5, 0.4, 3, 0.4, 5, 6, 3])[0]

        def P(t, dead=0.08):
            fresh = [c[2] for c in new if c[0] == 'create' and c[1] == t]
            return rng.choice(fresh) if fresh and rng.random() < 0.5 else pick(t, al, dead)

        def mk(t, f):
            return ('create', t, nid(t), f)
        nm = lambda: 'n%d' % rng.randrange(5)
        if k == 'src':
            return mk(FILE_SOURCES, {'dtype': rng.choice(['local', 'iiif']), 'root_url': '/' + nm()})

        def fsrc(f):
            for c in new:
                if c[:3] == ('create', FOLDERS, f):
                    return c[3]['source_id']
            return (o.get((FOLDERS, f)) or {}).get('source_id') or 1
        if k == 'fol':
            if rng.random() < 0.35 or not ids[FOLDERS]:
                return mk(FOLDERS, {'source_id': P(FILE_SOURCES), 'name': ''})
            p = P(FOLDERS)
            return mk(FOLDERS, {'source_id': fsrc(p), 'parent': p, 'name': nm()})
        if k == 'fil':
            return mk(FILES, {'folder_id': P(FOLDERS), 'content_id': P(CONTENTS), 'name': nm(), 'created_at': rng.choice([None, 5])})
        if k == 'con':
            return mk(CONTENTS, {})
        if k == 'sub':
            return mk(CONTENTS, {'parent_id': P(CONTENTS)})
        lst = lambda t, n: list(dict.fromkeys((P(t, 0.02) for _ in range(rng.randrange(n)))))
        if k == 'ins':
            return mk(INSTANCES, {'contents': lst(CONTENTS, 4)})
        if k == 'list':
            return mk(TAG_LISTS, {'name': nm()})
        if k == 'tag':
            return mk(TAGS, {'list_id': P(TAG_LISTS, 0.02), 'value': nm(), **({'parents': lst(TAGS, 3)} if rng.random() < 0.4 else {})})
        if k == 'grp':
            return mk(PROPERTY_GROUPS, {'name': nm()})
        if k == 'prop':
            x = {'dtype': rng.choice(['number', 'tag']), 'mode': rng.choice(['instance', 'content'])}
            if x['dtype'] == 'tag':
                x['tag_list_id'] = P(TAG_LISTS)
            if rng.random() < 0.3:
                x['writer'] = 'w'
            if ids[PROPERTY_GROUPS] and rng.random() < 0.4:
                x['property_group_id'] = P(PROPERTY_GROUPS)
            return mk(PROPERTIES, x)
        if k == 'usrc':
            return ('update', FILE_SOURCES, P(FILE_SOURCES), rng.choice([{'name': nm()}, {'root_url': '/' + nm()}]))
        if k == 'uins':
            return ('update', INSTANCES, P(INSTANCES), {'contents': lst(CONTENTS, 5)})
        if k == 'utag':
            t = P(TAGS)
            l = (o.get((TAGS, t)) or {}).get('list_id')
            same = [i for i in ids[TAGS] if (TAGS, i) in al and o[TAGS, i]['list_id'] == l and (i != t)]
            if rng.random() < 0.25:
                return ('update', TAGS, t, {'value': nm()})
            ps = rng.sample(same, min(len(same), rng.randrange(3)))
            old = (o.get((TAGS, t)) or {}).get('parents') or []
            if rng.random() < 0.3:
                ps = list(dict.fromkeys(ps + [p for p in old]))
            return ('update', TAGS, t, {'parents': ps})
        if k == 'ulist':
            return ('update', TAG_LISTS, P(TAG_LISTS), {'name': nm()})
        if k == 'uprop':
            return ('update', PROPERTIES, P(PROPERTIES), rng.choice([{'name': nm()}, {'writer': rng.choice([None, 'w'])}, {'property_group_id': rng.choice([None, *ids[PROPERTY_GROUPS]])}]))
        if k == 'ugrp' and ids[PROPERTY_GROUPS]:
            return ('update', PROPERTY_GROUPS, P(PROPERTY_GROUPS), {'name': nm()})
        if k == 'del':
            t = rng.choices(OBJ, [1, 3, 3, 4, 3, 0.4, 4, 1, 0.7])[0]
            return ('delete', t, P(t, 0.15) if rng.random() < 0.98 else 10 ** 6)
        if k == 'back':
            dead = sorted((t, i) for t in OBJ for i in ids[t] if (t, i) not in al and (t, i) not in folded)
            x = rng.choice(dead) if dead and rng.random() < 0.8 else (TAGS, P(TAGS))
            return ('restore' if x not in folded else 'delete', *x)
        cand = [i for i in ids[PROPERTIES] if o.get((PROPERTIES, i)) and o[PROPERTIES, i]['dtype'] in ('number', 'tag')]
        fresh = [c for c in new if c[0] == 'create' and c[1] == PROPERTIES]
        if fresh and rng.random() < 0.5:
            p, f = (fresh[0][2], fresh[0][3])
        elif cand:
            p = rng.choice(cand)
            f = o[PROPERTIES, p]
        else:
            return mk(TAG_LISTS, {'name': 'z'})
        x = rng.choice([None, 1, 2, 3])
        if f['dtype'] == 'tag' and x:
            same = [i for i in ids[TAGS] if (TAGS, i) in al and o[TAGS, i]['list_id'] == f['tag_list_id']]
            x = rng.choice(same) if same and rng.random() < 0.95 else P(TAGS)
        return ('value', p, P(INSTANCES if f['mode'] == 'instance' else CONTENTS), x, f['mode'], f['dtype'])

    def eng(c):
        if c[0] == 'create':
            f = dict(c[3])
            if c[1] == CONTENTS:
                uniq[0] += 1
                if f.get('parent_id'):
                    f.update(x0=uniq[0] % 9000, y0=uniq[0] // 9000, x1=9999, y1=9999)
                else:
                    f['hash'] = b'\x01' + b'%020d' % uniq[0]
            return Create(c[1], c[2], f)
        if c[0] == 'update':
            return Update(*c[1:])
        if c[0] == 'delete':
            return Delete(*c[1:])
        if c[0] == 'restore':
            return Restore(*c[1:])
        return Value(*c[1:4])
    for n in range(steps):
        kind = rng.choices(['w', 'flip', 'compact', 'erase1', 'erase', 'vac'], [30, 22, 1.5, 2, 0.7, 1])[0]
        where = (seed, n, kind)
        try:
            view, al, cut = m.view()
            o, _ = m.raw()
            if kind == 'w':
                chs = []
                for _ in range(rng.choice([1, 1, 1, 2, 3, 4, 6])):
                    chs.append(change(al, o, chs))
                sn = set()
                chs = [c for c in chs if c[0] != 'update' or not (c[1:3] in sn or sn.add(c[1:3]))]
                sn = set()
                chs = [c for c in chs if c[0] != 'value' or not (c[1:3] in sn or sn.add(c[1:3]))]
                src = rng.choice(['ui', 'ui', 'w'])
                try:
                    may, must = validate(m, chs, src)
                    bad = None
                except Bad as e:
                    bad = str(e)
                    may = must = False
                e = [eng(c) for c in chs]
                g = None
                if rng.random() < 0.2:
                    c = [i for i, (on, _) in m.commits.items() if on and i > base and d.conn.execute('select 1 from commits where id=?', (i,)).fetchone()]
                    if c:
                        g = rng.choice(c)
                res = []
                for w in (wr[rng.random() < 0.5], twin.writer):
                    try:
                        r = w.commit(src, None, e, group_id=g)
                        res.append(None if r is None else r.id)
                    except (WriteError, ValueTypeError) as x:
                        res.append(('refused', str(x)))
                assert res[0] == res[1], res
                ref = isinstance(res[0], tuple)
                for c in chs:
                    if c[0] == 'create' and (not ref):
                        ids[c[1]].append(c[2])
                if bad and (not ref):
                    raise AssertionError(('ACCEPTED', bad, chs))
                if ref and (not bad) and (not (may and 'inside itself' in res[0][1])):
                    raise AssertionError(('REFUSED', res[0][1], chs))
                if must and (not ref):
                    raise AssertionError(('LOOP ACCEPTED', chs))
                if res[0] is None:
                    assert m.view(chs)[0] == view
                elif not ref:
                    m.commits[res[0]] = [1, chs]
            elif kind == 'flip':
                c = [i for i in m.commits if i > base]
                if c:
                    i = rng.choice(c[-12:] if rng.random() < 0.6 else c)
                    on = not m.commits[i][0]
                    a = sorted((x.id for x in wr[rng.random() < 0.5].set_commit_active(i, on)))
                    b = sorted((x.id for x in twin.writer.set_commit_active(i, on)))
                    assert a == b, (a, b)
                    for x in a:
                        m.commits[x][0] = on
            elif kind == 'compact':
                c = [i for i in m.commits if i > base]
                if c:
                    h = compaction.compact(other.conn, rng.choice(c), batch_size=rng.choice([1, 3, 5000]))
                    if h:
                        base = h
                        folded |= {c[1:3] for i, (on, cs) in m.commits.items() if i <= h and not on
                                   for c in cs if c[0] == 'create'}
            elif kind == 'vac':
                compaction.erase(d.conn, [])
            else:
                dead = {(t, i) for t in OBJ for i in ids[t]} - al
                if kind == 'erase1' and dead:
                    allf = {c[1:3]: c[3] for _, cs in m.commits.values() for c in cs if c[0] == 'create'}
                    x = rng.choice(sorted(dead))
                    gone = {x}
                    ref = {FOLDERS: ((FILE_SOURCES, 'source_id'), (FOLDERS, 'parent')), FILES: ((FOLDERS, 'folder_id'), (CONTENTS, 'content_id')), CONTENTS: ((CONTENTS, 'parent_id'),), TAGS: ((TAG_LISTS, 'list_id'),), PROPERTIES: ((TAG_LISTS, 'tag_list_id'),)}
                    while True:
                        more = {k for k, f in allf.items() if k not in gone and any(((t, f.get(a)) in gone for t, a in ref.get(k[0], ())))}
                        if not more:
                            break
                        gone |= more
                    assert gone <= dead, gone - dead
                    keys = [x]
                else:
                    gone, keys = (dead, None)
                if gone:
                    for db in (d, twin):
                        compaction.erase(db.conn, keys)
                    m.erase(gone)
                    folded -= gone
                    for t, i in gone:
                        ids[t] = [x for x in ids[t] if x != i]
                        freed[t].add(i)
                        for db in (d, twin):
                            assert db.conn.execute(f'select 1 from {TABLES[t].table} where id=?', (i,)).fetchone() is None
            want = m.view()[0]
            for name, db in (('a', d), ('twin', twin)):
                got = seen(db.conn)
                for t in want:
                    assert got[t] == want[t], (name, t, {k: (got[t].get(k), want[t].get(k)) for k in got[t].keys() | want[t].keys() if got[t].get(k) != want[t].get(k)})
                db.check()
                o, _ = m.raw()
                own = {k for k in m.held if o[k] is None}
                for t in OBJ:
                    # deleted by a delete, in something alive: alive once restored
                    back = {i for x, i in own if x == t and (t, i) in m.view([('restore', t, i)])[1]}
                    listed, before = [], None
                    while page := Reader(db.conn).deleted(t, before, 3):
                        listed += page
                        before = page[-1]['id']
                    if db is d:
                        listed = [x for x in listed if (t, x['id']) not in folded]
                    assert [x['id'] for x in listed] == sorted(back, reverse=True), ('deleted', name, t)
                    for x in listed:
                        f = m.held[t, x['id']]
                        assert all(x[a] == f[a] for a in f if a != 'parent_id'), (x, f)
            for f, pr in ((fast, 1), (late, 0.12)):
                if rng.random() < pr:
                    f.sync()
                    L = loaded(d.conn)
                    for part in L:
                        assert f.parts[part] == L[part], ('client', pr, part)
        except Exception as e:
            e.add_note(str(where))
            raise
    assert d.conn.execute('pragma integrity_check').fetchone()[0] == 'ok'
    d.close()
    twin.close()
    other.conn.close()


@pytest.mark.parametrize('seed', range(24))
def test_random_objects_against_the_model(tmp_path, monkeypatch, seed):
    run(tmp_path, monkeypatch, seed, 60)

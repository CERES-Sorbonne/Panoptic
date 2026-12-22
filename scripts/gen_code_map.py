#!/usr/bin/env python3
"""Write the code map: one HTML page with a graph of every database table and every class.

    panoptic_back/.venv/bin/python scripts/gen_code_map.py [output.html]

Everything is read from the code:
- tables: the real schemas, created in an in-memory SQLite database;
- Python classes: the `ast` of the backend, panoptic_datadb and the plugin SDK;
- frontend classes: the TypeScript parser of panoptic_front/node_modules.
The page itself is `code_map.html`, next to this script.
"""
import ast
import json
import re
import sqlite3
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / 'panoptic_back'), str(ROOT / 'panoptic_datadb')]

from panoptic.core.databases.entity_schema import EntitySchema  # noqa: E402
from panoptic.core.databases.key_value_shema import KeyValueSchema  # noqa: E402
from panoptic.core.databases.media import create as media  # noqa: E402
from panoptic.core.databases.panoptic import create as panoptic  # noqa: E402
from panoptic.core.databases.project import create as project  # noqa: E402
from panoptic.core.databases.vectors import create as vectors  # noqa: E402
from panoptic_datadb import schema as data, table_ids  # noqa: E402

# --- databases -----------------------------------------------------------------------------------

DATABASES = [
    ('data.db', data.LAYOUT_VERSION, 'User data and its history: files, instances, properties, tags, values',
     data.DDL, 'panoptic_datadb/panoptic_datadb/schema.py'),
    *((d.name, d.version, about, '\n'.join(d.tables.values()), f'panoptic_back/panoptic/core/databases/{p}/create.py')
      for d, about, p in (
        (media.datastore_desc, 'Thumbnails and atlases, by content id. An exportable file also holds export_contents and export_meta', 'media'),
        (vectors.vectors_desc, 'Vectors, maps and trees, by content id. An exportable file also holds export_contents and export_meta', 'vectors'),
        (project.project_db_desc, 'Project settings, tabs, scan history', 'project'),
        (panoptic.panoptic_db_desc, 'Shared by all projects: users, projects, plugins', 'panoptic'))),
]
# What an id column points to, by name, when its comment does not say it. (None: the same file.)
ID_COLUMNS = {
    'property_id': ('data.db', 'properties'), 'instance_id': ('data.db', 'instances'),
    'content_id': ('data.db', 'contents'), 'tag_id': ('data.db', 'tags'),
    'vector_type_id': ('vectors.db', 'vector_types'), 'user_id': ('panoptic.db', 'users'),
}
TYPE_TABLES = {'media.db': 'image_types', 'vectors.db': 'vector_types'}


def column_comments(sql: str) -> dict:
    """{(table, column): comment} of a commented DDL."""
    out, table, last = {}, None, None
    for line in sql.splitlines():
        if m := re.match(r'CREATE TABLE (?:IF NOT EXISTS )?(\w+)', line):
            table, last = m[1], None
        elif line.startswith(')'):
            table = None
        elif table:
            code, _, note = line.partition('--')
            names = re.findall(r'(?:^|,)\s*([a-z]\w*)\s+(?:INTEGER|TEXT|BLOB|REAL|ANY|JSON)', code)
            if names:
                last = names
            if note and last:
                for n in last:
                    out[table, n] = (out.get((table, n), '') + ' ' + note.strip()).strip()
    return out


def read_databases():
    dbs, refs = [], []
    for name, version, about, sql, src in DATABASES:
        conn = sqlite3.connect(':memory:')
        conn.executescript(sql)
        notes = column_comments(sql)
        tables = []
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]
        for t in names:
            cols = []
            for _, c, typ, notnull, default, pk in conn.execute(f'PRAGMA table_info({t})'):
                note = notes.get((t, c), '')
                cols.append({'n': c, 't': typ, 'pk': pk, 'null': not notnull and not pk, 'note': note})
                target = None
                if m := re.search(r'→ (\w+)\.id', note):
                    target = (name, m[1])
                elif m := re.search(r'data\.db (\w+)\.id', note):
                    target = ('data.db', m[1])
                elif m := re.match(r'scans\.id', note):
                    target = (name, 'scans')
                elif c == 'type_id' and name in TYPE_TABLES:
                    target = (name, TYPE_TABLES[name])
                elif c in ID_COLUMNS:
                    target = ID_COLUMNS[c]
                if target:
                    refs.append([f'{name}/{t}', c, f'{target[0]}/{target[1]}'])
            idx = [r[1] for r in conn.execute(f'PRAGMA index_list({t})') if not r[1].startswith('sqlite_')]
            trg = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (t,))]
            tables.append({'id': f'{name}/{t}', 'n': t, 'cols': cols, 'idx': sorted(idx), 'trg': trg})
        dbs.append({'n': name, 'v': version, 'about': about, 'src': src, 'tables': tables})
    known = {t['id'] for d in dbs for t in d['tables']}
    for r in refs:
        assert r[2] in known, f'{r[0]}.{r[1]} points to an unknown table {r[2]}'
    return dbs, refs


# --- Python classes ------------------------------------------------------------------------------

PACKAGES = [('panoptic', 'panoptic_back/panoptic'), ('panoptic_datadb', 'panoptic_datadb/panoptic_datadb'),
            ('panoptic_plugin', 'panoptic_plugin_sdk/panoptic_plugin')]
SKIP = {'tests', 'test', '__pycache__', 'html', 'node_modules'}
SQL_READ = r'\b(?:FROM|JOIN)\s+(?:main\.)?(\w+)'
SQL_WRITE = r'\b(?:INTO|UPDATE|DELETE FROM)\s+(?:main\.)?(\w+)'


class Module:
    def __init__(self, name, path):
        self.name, self.path = name, path
        self.tree = ast.parse(path.read_text())
        self.is_package = path.name == '__init__.py'
        self.names = {}      # name -> ('def', node) or ('import', module, name or None)
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    self.names.setdefault(a.asname or a.name.split('.')[0],
                                          ('import', a.name if a.asname else a.name.split('.')[0], None))
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ''
                if node.level:
                    parts = name.split('.')
                    parts = parts[:len(parts) - node.level + self.is_package]
                    base = '.'.join(parts + ([base] if base else []))
                for a in node.names:
                    self.names.setdefault(a.asname or a.name, ('import', base, a.name))
        for node in self.tree.body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                self.names[node.name] = ('def', node)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                for t in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    if isinstance(t, ast.Name):
                        self.names[t.id] = ('def', node)


def load_modules():
    out = {}
    for pkg, folder in PACKAGES:
        base = ROOT / folder
        for p in sorted(base.rglob('*.py')):
            rel = p.relative_to(base)
            if SKIP & set(rel.parts):
                continue
            parts = [pkg, *rel.with_suffix('').parts]
            if parts[-1] == '__init__':
                parts.pop()
            out['.'.join(parts)] = Module('.'.join(parts), p)
    return out


MODULES = load_modules()


def resolve(mod: str, name: str, depth=0):
    """Where `name` of module `mod` is defined: ('mod', module) or (module, node), or None."""
    m = MODULES.get(mod)
    if m is None or depth > 8:
        return None
    hit = m.names.get(name)
    if hit is None:
        return ('mod', f'{mod}.{name}') if f'{mod}.{name}' in MODULES else None
    if hit[0] == 'def':
        return mod, hit[1]
    _, target, attr = hit
    if attr is None:
        return ('mod', target) if target in MODULES else None
    return resolve(target, attr, depth + 1) or (
        ('mod', f'{target}.{attr}') if f'{target}.{attr}' in MODULES else None)


def resolve_expr(mod, node):
    if isinstance(node, ast.Name):
        return resolve(mod, node.id)
    if isinstance(node, ast.Attribute):
        base = resolve_expr(mod, node.value)
        return resolve(base[1], node.attr) if base and base[0] == 'mod' else None
    if isinstance(node, ast.Subscript):
        return resolve_expr(mod, node.value)
    return None


def references(mod, node):
    """(target, called) for every name under `node` defined in one of the packages. Annotations
    written as strings are read too."""
    called = {id(n.func) for n in ast.walk(node) if isinstance(n, ast.Call)}
    for n in ast.walk(node):
        if isinstance(n, (ast.Name, ast.Attribute)):
            hit = resolve_expr(mod, n)
            if hit and hit[0] != 'mod':
                yield hit, id(n) in called
        note = getattr(n, 'annotation', None) or getattr(n, 'returns', None)
        if isinstance(note, ast.Constant) and isinstance(note.value, str):
            try:
                yield from ((h, False) for h, _ in references(mod, ast.parse(note.value, mode='eval').body))
            except SyntaxError:
                pass


def sql_tables(node, by_name):
    """{table id: writes} named by the SQL strings under `node`."""
    out = {}
    for n in ast.walk(node):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            for pattern, writes in ((SQL_READ, False), (SQL_WRITE, True)):
                for t in re.findall(pattern, n.value):
                    if t in by_name:
                        out[by_name[t]] = out.get(by_name[t], False) or writes
    return out


def doc_of(node):
    return re.sub(r'\s+', ' ', (ast.get_docstring(node) or '').split('\n\n')[0]).strip()[:400]


def signature(fn):
    a = fn.args
    names = [x.arg for x in a.posonlyargs + a.args if x.arg not in ('self', 'cls')]
    names += ['*' + a.vararg.arg] if a.vararg else []
    names += [x.arg for x in a.kwonlyargs]
    names += ['**' + a.kwarg.arg] if a.kwarg else []
    return ', '.join(names)


def python_classes(dbs):
    by_name = {t['n']: t['id'] for d in dbs for t in d['tables']}
    classes, edges, uses = [], {}, {}
    ids = {}
    for mod, m in MODULES.items():
        for node in m.tree.body:
            if isinstance(node, ast.ClassDef):
                ids[id(node)] = f'{mod}.{node.name}'

    def edge(a, b, kind):
        rank = {'uses': 0, 'creates': 1, 'extends': 2}
        if a != b and rank[kind] >= rank.get(edges.get((a, b)), -1):
            edges[a, b] = kind

    def use(cls, table, how):
        rank = {'names': 0, 'reads': 1, 'writes': 2, 'row': 3}
        if rank[how] >= rank.get(uses.get((cls, table)), -1):
            uses[cls, table] = how

    # `X_SCHEMA = EntitySchema(Model, 'table')`: the table's row class, and what X_SCHEMA stands for
    constants = {}
    for db, module in (('media.db', media), ('vectors.db', vectors), ('project.db', project),
                       ('panoptic.db', panoptic)):
        m = MODULES[module.__name__]
        for name, value in vars(module).items():
            if isinstance(value, (EntitySchema, KeyValueSchema)) and name in m.names:
                model = getattr(value, 'model', None) or getattr(value, 'struct_cls', None)
                constants[id(m.names[name][1])] = f'{db}/{value.table}'
                cls = f'{model.__module__}.{model.__qualname__}'
                use(cls, f'{db}/{value.table}', 'row')

    # `CONTENT_VALUES = 2` in table_ids: code that builds its SQL from table ids names them
    by_table_id = {}
    m = MODULES[table_ids.__name__]
    for name in vars(table_ids):
        if name.lower() in by_name and by_name[name.lower()].startswith('data.db/'):
            by_table_id[id(m.names[name][1])] = by_name[name.lower()]

    def tables_of(mod, node, follow):
        found = dict(sql_tables(node, by_name))
        for (tmod, target), _ in references(mod, node):
            if id(target) in constants:
                found.setdefault(constants[id(target)], False)
            elif follow and isinstance(target, (ast.FunctionDef, ast.Assign, ast.AnnAssign)):
                for t, w in tables_of(tmod, target, False).items():
                    found[t] = found.get(t, False) or w
        # writes made through a schema constant: X.upsert(...), X.delete(...), X.set...(...)
        for n in ast.walk(node):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and \
                    re.match(r'upsert|insert|delete|set|ensure', n.func.attr):
                hit = resolve_expr(mod, n.func.value)
                if hit and hit[0] != 'mod' and id(hit[1]) in constants:
                    found[constants[id(hit[1])]] = True
        return found

    for mod, m in MODULES.items():
        rel = str(m.path.relative_to(ROOT))
        for node in m.tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            cid = ids[id(node)]
            fields, methods, seen = [], [], set()

            def field(name, typ, line):
                if name not in seen:
                    seen.add(name)
                    fields.append([name, typ, line])

            for x in node.body:
                if isinstance(x, ast.AnnAssign) and isinstance(x.target, ast.Name):
                    field(x.target.id, ast.unparse(x.annotation), x.lineno)
                elif isinstance(x, ast.Assign) and isinstance(x.targets[0], ast.Name):
                    field(x.targets[0].id, '', x.lineno)
                elif isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    methods.append([x.name, signature(x), x.lineno])
            for x in ast.walk(node):   # attributes set in __init__
                if isinstance(x, ast.FunctionDef) and x.name == '__init__':
                    for s in ast.walk(x):
                        targets = s.targets if isinstance(s, ast.Assign) else \
                            [s.target] if isinstance(s, ast.AnnAssign) else []
                        for t in targets:
                            for a in t.elts if isinstance(t, ast.Tuple) else [t]:
                                if isinstance(a, ast.Attribute) and getattr(a.value, 'id', '') == 'self':
                                    field(a.attr, ast.unparse(s.annotation) if isinstance(s, ast.AnnAssign) else '',
                                          s.lineno)
            classes.append({'id': cid, 'n': node.name, 'm': mod, 'f': rel, 'l': node.lineno,
                            'e': node.end_lineno, 'doc': doc_of(node),
                            'bases': [ast.unparse(b) for b in node.bases], 'fields': fields, 'methods': methods})
            for (_, target), called in references(mod, node):
                if id(target) in ids:
                    edge(cid, ids[id(target)], 'creates' if called else 'uses')
            for b in node.bases:
                hit = resolve_expr(mod, b)
                if hit and hit[0] != 'mod' and id(hit[1]) in ids:
                    edge(cid, ids[id(hit[1])], 'extends')
            if not mod.startswith('panoptic.migration') and not mod.startswith('panoptic_plugin.testing'):
                for (_, target), _ in references(mod, node):
                    if id(target) in by_table_id:
                        use(cid, by_table_id[id(target)], 'names')
                for t, w in tables_of(mod, node, True).items():
                    use(cid, t, 'writes' if w else 'reads')
    return classes, [[a, b, k] for (a, b), k in edges.items()], [[c, t, h] for (c, t), h in uses.items()]


# --- frontend classes ----------------------------------------------------------------------------

TS = r'''
const ts=require('typescript'),fs=require('fs'),path=require('path');
const root=process.argv[1],files=[];
(function walk(d){for(const e of fs.readdirSync(d,{withFileTypes:true})){const p=path.join(d,e.name);
  if(e.isDirectory()){if(!/^(node_modules|tests?|__tests__)$/.test(e.name))walk(p)}
  else if(/\.(ts|vue)$/.test(e.name)&&!/\.(test|spec|d)\.ts$/.test(e.name))files.push(p)}})(root);
const cls=[],defs={},parsed=[];
for(const f of files){let s=fs.readFileSync(f,'utf8');
  if(f.endsWith('.vue')){const m=/<script[^>]*>/.exec(s);if(!m)continue;const a=m.index+m[0].length,b=s.indexOf('</script>',a);
    s=s.slice(0,a).replace(/[^\n]/g,' ')+s.slice(a,b)}
  const sf=ts.createSourceFile(f,s,ts.ScriptTarget.Latest,true,ts.ScriptKind.TS);
  const line=n=>sf.getLineAndCharacterOfPosition(n.getStart()).line+1;
  sf.forEachChild(n=>{if(!ts.isClassDeclaration(n)||!n.name)return;
    const c={f,n:n.name.text,l:line(n),e:sf.getLineAndCharacterOfPosition(n.end).line+1,fields:[],methods:[],bases:[],
      doc:(ts.getJSDocCommentsAndTags(n).map(x=>typeof x.comment==='string'?x.comment:'').find(Boolean)||'')};
    for(const h of n.heritageClauses||[])for(const t of h.types)c.bases.push(t.getText());
    for(const m of n.members){const nm=m.name?m.name.getText():'constructor';
      if(ts.isPropertyDeclaration(m))c.fields.push([nm,m.type?m.type.getText():'',line(m)]);
      else if(ts.isMethodDeclaration(m)||ts.isConstructorDeclaration(m)||ts.isAccessor(m)){
        c.methods.push([nm,(m.parameters||[]).map(p=>p.name.getText()).join(', '),line(m)]);
        if(ts.isConstructorDeclaration(m))for(const p of m.parameters)if(p.modifiers)c.fields.push([p.name.getText(),p.type?p.type.getText():'',line(p)])}}
    c.refs={};(function v(x){if(ts.isIdentifier(x)&&x!==n.name){const k=x.text;
        const made=ts.isNewExpression(x.parent)&&x.parent.expression===x;
        const sup=ts.isExpressionWithTypeArguments(x.parent);
        const member=(ts.isPropertyAccessExpression(x.parent)&&x.parent.name===x);
        if(!member)c.refs[k]=Math.max(c.refs[k]||0,sup?2:made?1:0)}
      ts.forEachChild(x,v)})(n);
    cls.push(c)})}
console.log(JSON.stringify(cls));
'''


def frontend_classes():
    front = ROOT / 'panoptic_front'
    out = subprocess.run(['node', '-e', TS, str(front / 'src')], cwd=front, check=True,
                         capture_output=True, text=True).stdout
    raw = json.loads(out)
    ids, classes, edges = {}, [], []
    for c in raw:
        rel = Path(c['f']).relative_to(ROOT)
        c['m'] = str(rel.relative_to('panoptic_front/src').with_suffix(''))
        c['id'] = f"{c['m']}.{c['n']}"
        c['f'] = str(rel)
        c['doc'] = re.sub(r'\s+', ' ', c['doc'].split('\n\n')[0])[:400]
        assert c['n'] not in ids, f"two frontend classes are named {c['n']}"
        ids[c['n']] = c['id']
    for c in raw:
        for name, k in c.pop('refs').items():
            if name in ids and ids[name] != c['id']:
                edges.append([c['id'], ids[name], ('uses', 'creates', 'extends')[k]])
        classes.append(c)
    return classes, edges


# --- areas ---------------------------------------------------------------------------------------

# (title, row on the page, module prefixes). The first area with a matching prefix takes a module.
AREAS = [
    ('Plugin SDK', 1, ['panoptic_plugin']),
    ('Old-project migration', 1, ['panoptic.migration', 'panoptic.core.panoptic.legacy_migration',
                                  'panoptic.core.databases.datadb.migrate']),
    ('data.db engine', 0, ['panoptic_datadb', 'panoptic.core.databases.datadb']),
    ('Database layer', 0, ['panoptic.core.databases']),
    ('Web routes and API models', 0, ['panoptic.routes', 'panoptic.models', 'panoptic.core.server']),
    ('Tasks, actions, import, plugins', 0, ['panoptic.core.task', 'panoptic.core.actions', 'panoptic.core.importer',
                                   'panoptic.core.exporter', 'panoptic.core.file_source',
                                   'panoptic.core.dendro', 'panoptic.core.plugin']),
    ('App and project', 0, ['panoptic']),
    ('Frontend', 1, ['']),
]
ORDER = ['Web routes and API models', 'App and project', 'Tasks, actions, import, plugins', 'Database layer',
         'data.db engine', 'Frontend', 'Plugin SDK', 'Old-project migration']


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else 'code_map.html')
    dbs, refs = read_databases()
    classes, edges, uses = python_classes(dbs)
    front, front_edges = frontend_classes()
    classes += front
    for c in classes:
        c['a'] = next(ORDER.index(t) for t, _, ps in AREAS if any(c['m'].startswith(p) for p in ps))
    rows = {t: r for t, r, _ in AREAS}
    commit = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    payload = {'dbs': dbs, 'refs': refs, 'classes': classes, 'edges': edges + front_edges, 'uses': uses,
               'areas': [[t, rows[t]] for t in ORDER], 'commit': commit, 'date': date.today().isoformat()}
    text = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c')
    page = (Path(__file__).parent / 'code_map.html').read_text()
    out.write_text(page.replace('/*DATA*/null', text))
    print(f"{out}: {len(dbs)} databases, {sum(len(d['tables']) for d in dbs)} tables, {len(refs)} links, "
          f"{len(classes)} classes, {len(payload['edges'])} class links, {len(uses)} class-table links")
    return payload


if __name__ == '__main__':
    main()

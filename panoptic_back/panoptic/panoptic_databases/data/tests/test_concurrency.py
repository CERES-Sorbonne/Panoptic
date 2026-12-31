"""Several processes write to the same data.db, one of them killed at random moments, while a client follows."""
import multiprocessing
import random
import time

from harness import Db
from test_stress import Front, loaded
from panoptic.panoptic_databases.data import compaction
from panoptic.panoptic_databases.data.codec import ValueTypeError
from panoptic.panoptic_databases.data.errors import WriteError
from panoptic.panoptic_databases.data.schema import open_data_db
from panoptic.panoptic_databases.data.table_ids import CONTENTS, INSTANCES, TAGS
from panoptic.panoptic_databases.data.writer import AddTags, Create, Delete, RemoveTags, Restore, Value, Writer

SECONDS = 3
WRITERS = 3
KILL_EVERY = .4  # seconds, which leaves time to start and to write


def write(path, prop: int, tags: list[int], seed: int, seconds: float) -> None:
    """Random writes until the time is over. What another process has just deleted is refused, the rest must work."""
    rng, conn = random.Random(seed), open_data_db(path)
    writer, end = Writer(conn), time.monotonic() + seconds
    while time.monotonic() < end:
        action = rng.choices(['cell', 'create', 'delete', 'restore', 'switch', 'compact', 'erase'],
                             [12, 2, 3, 3, 5, .3, .3])[0]
        last = conn.execute("SELECT max(id) FROM commits").fetchone()[0]
        table, obj = rng.choice([(INSTANCES, rng.randint(1, 8)), (CONTENTS, rng.randint(1, 8)), (TAGS, rng.choice(tags))])
        try:
            if action == 'cell':
                change = rng.choice([Value, AddTags, RemoveTags])
                writer.commit('ui', None, [change(prop, rng.randint(1, 8), rng.sample(tags, 2))])
            elif action == 'create':
                new = writer.reserve_ids('instances', 1)[0]
                writer.commit('ui', None, [Create(INSTANCES, new, {'contents': [rng.randint(1, 8)]})])
            elif action == 'delete':
                writer.commit('ui', None, [Delete(table, obj)])
            elif action == 'restore':
                writer.commit('ui', None, [Restore(table, obj)])
            elif action == 'switch':
                # not the setup commit, which holds all the objects used here
                writer.set_commit_active(rng.randint(max(2, last - 30), max(2, last)), rng.random() < .5)
            elif action == 'compact':
                compaction.compact(conn, last - 10)
            else:  # an instance made here: the others are needed until the end
                compaction.erase(conn, [(INSTANCES, r[0]) for r in conn.execute(
                    "SELECT id FROM instances WHERE deleted = 1 AND id > 8 LIMIT 1")])
        except (WriteError, ValueTypeError):
            pass
    conn.close()


def test_several_processes_write_at_once(tmp_path):
    path = tmp_path / 'data.db'
    db = Db(path)
    tags = [db.A1, db.A2, db.A3]
    spawn = multiprocessing.get_context('spawn')

    def start(seed, seconds):
        p = spawn.Process(target=write, args=(path, db.TAGS, tags, seed, seconds), daemon=True)
        p.start()
        return p

    first = db.conn.execute("SELECT max(id) FROM commits").fetchone()[0]
    writers = [start(seed, SECONDS) for seed in range(WRITERS)]
    victim, kills, next_kill = start(100, 60), 0, time.monotonic() + KILL_EVERY
    client, syncs = Front(db.conn), 0
    while any(p.is_alive() for p in writers):
        if time.monotonic() > next_kill:
            victim.kill()
            victim.join()
            kills += 1
            victim, next_kill = start(100 + kills, 60), time.monotonic() + KILL_EVERY
        with client.reader.snapshot():
            client.sync()
            assert client.parts == loaded(db.conn)
        syncs += 1
    victim.kill()
    victim.join()

    assert [p.exitcode for p in writers] == [0] * WRITERS
    assert kills and syncs > 10
    assert db.conn.execute("SELECT max(id) FROM commits").fetchone()[0] > first + 100
    assert db.conn.execute("PRAGMA integrity_check").fetchone() == ('ok',)
    db.check()
    client.sync()
    assert client.parts == loaded(db.conn)

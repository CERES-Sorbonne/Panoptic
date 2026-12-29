"""Two clients on one project, both writing and both listening, end on the same state.

The edits are known, not random (as in `test_random_edits.py`), so the end state is checked too: a
write lost for everyone fails here.
"""
import threading
from concurrent.futures import ThreadPoolExecutor

ROUNDS = 20


def tag_named(copy, name: str) -> int | None:
    return next((i for i, t in copy.tags.items() if t['value'] == name), None)


def remove(client, property_id: int, instance_id: int) -> None:
    client.remove(properties=[property_id], instances=[instance_id])


def edit(client, me: str, other: str, text: int, tags: int, rows: list, answer_rows: list, start) -> int:
    """`ROUNDS` rounds of edits, while the other client makes its own. Each round answers a tag the
    other one made, known from the events only. Returns the property only this client writes."""
    file_id = min(client.replica.files)
    start.wait(10)
    own = client.new_property('number', name=me)
    scratch = []
    for n in range(ROUNDS):
        client.set_value(own, rows[n % len(rows)], n)
        client.set_value(text, rows[n % len(rows)], f'{me} {n}')   # the other one writes this cell too
        scratch.append((client.new_property(name=f'scratch {me} {n}'), *client.new_instances(file_id)))
        client.set_value(*scratch[-1], 'x')
        client.new_tags(tags, f'{me} {n}')
        heard = f'{other} {n}'
        client.follow_until(lambda copy: tag_named(copy, heard), f'the tag {heard!r}')
        client.set_value(tags, answer_rows[n % len(answer_rows)], [tag_named(client.replica, heard)])
        if n:   # the other one wrote round n, so it had heard round n - 1: its copy holds these
            remove(client, *scratch.pop(0))
    remove(client, *scratch.pop())
    return own


def last_round(index: int, count: int) -> int:
    """The last round that wrote the row at `index` of `count` rows."""
    return max(n for n in range(ROUNDS) if n % count == index)


def test_two_clients_end_on_the_same_state(alice, bob, synced):
    text, tags = alice.new_property('text'), alice.new_property('multi_tags')
    before = synced(alice, bob)
    rows = sorted(before.instances)
    half = len(rows) // 2
    answer_rows = {'alice': rows[:half], 'bob': rows[half:]}
    start = threading.Barrier(2)
    with ThreadPoolExecutor(2) as pool:
        runs = {me: pool.submit(edit, client, me, other, text, tags, rows, answer_rows[me], start)
                for client, me, other in ((alice, 'alice', 'bob'), (bob, 'bob', 'alice'))}
    errors = [run.exception() for run in runs.values() if run.exception()]
    assert not errors, errors   # both: one that stops makes the other wait in vain

    state = synced(alice, bob)
    assert alice.replica.sequence == bob.replica.sequence
    assert alice.replica.diff(bob.replica) == []
    assert alice.reloads == bob.reloads == 0   # by the deltas, not by loading again

    # and that state is the one they wrote
    cells = state.cells['instance']
    own = {me: run.result() for me, run in runs.items()}
    assert state.properties.keys() == before.properties.keys() | set(own.values())
    assert state.instances.keys() == before.instances.keys()
    assert sorted(t['value'] for t in state.tags.values()) == sorted(
        f'{me} {n}' for me in own for n in range(ROUNDS))
    for index, row in enumerate(rows):
        n = last_round(index, len(rows))
        assert [cells[own[me], row] for me in own] == [n, n]
        assert cells[text, row] in [f'{me} {n}' for me in own]   # the last to write it wins
    for me, other in (('alice', 'bob'), ('bob', 'alice')):
        for index, row in enumerate(answer_rows[me]):
            answered = f'{other} {last_round(index, len(answer_rows[me]))}'
            assert cells[tags, row] == [tag_named(state, answered)]

# Actions and jobs

Everything long a user can start in a project is an **action** on one panel, `project.actions`.
Starting an action gives a **job**. The server owns the job: its progress, its end and its result
outlive the request and the page that asked for them.

## Who calls whom

```
routes  →  project.actions (ActionPanel)  →  project (functions)  →  databases
                     │
                     └→ project.task_manager runs the jobs
```

- The project owns the panel. Actions call the project; the project never calls an action.
- Project functions are plain functions, callable by routes, tasks and plugins. What keeps the
  data safe is in the project and the databases, not in the panel.
- A route goes through the panel when the work can be long. Quick reads and edits call the project.

| File (`panoptic/core/actions/`) | |
|---|---|
| `panel.py` | `ActionPanel`: the buttons, `start` / `run`, unique and exclusive rules |
| `core_actions.py` | the actions of the backend, all in one list |
| `action_job.py` | `ActionJob`: the task that runs an action's function |
| `job.py` | `JobInfo` (on every `Task`), `job_view` (its JSON) |
| `progress.py` | `ProgressReporter`: steps and counters |
| `results.py` | the typed results, `ActionError`, the bridge with `ActionResult` |

## How an action runs

Declared when it is added (`add_core`, or `add_action_easy` in a plugin):

- `run='now'` (a thread of its own) or `'queued'` (behind the other queued work);
- `unique`: started again with the same inputs while it runs, the running job is returned;
- `version` (backend only): the finished result is also reused until `version(project)` moves. The
  counts of levels, tags and folders use the state of data.db;
- `exclusive='group'`: one running action of the group at a time, another one is refused (409);
- `stoppable=False`: once running, it goes to its end, and closing the project waits for it;
- `makes_task`: the function returns the `Task` that does the work, None when there is nothing to do.

## Writing one in a plugin

```python
from panoptic.plugin import ActionContext, ActionError, Clusters

self.add_action_easy(self.cluster, ['group'], unique=True)

def cluster(self, ctx: ActionContext, k: int = 10) -> Clusters:
    ctx.progress.plan('Loading', 'Clustering')
    with ctx.progress.step('Loading', total=len(ids)) as step:
        for batch in batches:
            load(batch)
            step.advance(len(batch))
    if not vectors:
        raise ActionError('Compute vectors first', name='NoData')
    ctx.progress.step('Clustering', f'{k} clusters')
    return Clusters(groups)
```

- Each report also checks for a stop, so work that reports often stops cleanly.
- The return annotation declares the result. A hook refuses one it cannot use, at load time.
- No `from __future__ import annotations` in the file that registers actions: their parameters
  would be lost.

| Hook | Result |
|---|---|
| `group` | `Clusters` |
| `similar`, `text_search` | `Ranking` |
| `map` | `MapCreated` |
| `vector_type` | `VectorTypeCreated` |
| `vector` | `Done`, `Started`, or a task (`makes_task`) |
| `execute` and others | any |

`ActionResult` still works: it is turned into a typed result.

## API

Prefix `/projects/{project_id}`. A job id holds a `#`: encode it in a URL.

| Route | |
|---|---|
| `GET /panel` | the actions a client may start: how each runs, its results, its jobs under way |
| `POST /jobs?user_id=` | `{action, context, origin, wait_ms}` → `{job, result}`. `result` is null when the job is not done after `wait_ms` |
| `GET /jobs` | the listed jobs |
| `GET /jobs/{id}` | one job |
| `GET /jobs/{id}/result` | `{kind, ...}`; 409 while it runs |
| `POST /jobs/{id}/stop` | 409 when it cannot be stopped |
| `DELETE /jobs/{id}` | the client has the result: off the list |

The `jobs` socket event sends `{project_id, jobs}`, the content of `GET /jobs`, when a job moves.

`origin` is any JSON, given back as it is: where the client puts the result (tab, group). After a
reload the client reads `GET /jobs`, finds its own by `user_id` and `origin`, shows the running
ones and fetches the results that wait (`result_kind` not null).

Not listed: a job shorter than 0.5 s, and one whose result was read.

## Limits

- Jobs are in memory. They survive a reload of the page, not a restart of the server or a close of
  the project.
- The server keeps the last 20 results nobody took.
- A job inside one long C call (k-means, UMAP) shows no progress, and takes up to 6 s to stop.

## Not done

- The front still uses `/action_execute` and the `tasks` event, which work as before. Showing a
  result again after a reload needs the front to use `/jobs` and send an `origin`.
- Clusters applied to a tab are not saved with it.
- Opening, closing and migrating a project have no panel: they run before a project exists.
- `panoptic_plugin_sdk` does not know the typed results.

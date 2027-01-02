# Task Coordinator Overview

Task Coordinator ships with PowerCRUD and works with django-q2. PowerCRUD uses it for background bulk edits and deletes. You can also use it without any PowerCRUD views, though independent use is still early.

Use PowerCRUD's `AsyncManager` for jobs that touch records PowerCRUD also edits so they share reservations. Use `TaskCoordinator` for unrelated jobs. Jobs in different namespaces cannot see each other's reservations. See the [Async Manager guide](../guides/async_manager.md).

Your application tells the coordinator which records a job needs. The coordinator reserves those records in the database, tracks the job, and releases the reservations when it can establish that the work has finished safely.

## Queue a job for one record

This example asks a worker to recalculate and save an order total. Call `queue_order_total(order)` with a saved order from a Django view or management command. The Django project and its q2 worker must use the same coordinator settings.

```python
# orders/jobs.py
import logging

from django.conf import settings
from powercrud.task_coordinator import TaskCoordinator
from powercrud.task_coordinator.config import CoordinatorConfig
from powercrud.task_coordinator.context import get_current_task
from powercrud.task_coordinator.exceptions import SubmissionRejected

from .models import Order

logger = logging.getLogger(__name__)


def recalculate_order_total(order_id, *, task_key, **metadata):
    get_current_task().manager.update_progress(task_key, "Recalculating order total")
    order = Order.objects.get(pk=order_id)
    order.total = sum(line.quantity * line.unit_price for line in order.lines.all())
    order.save(update_fields=["total"])
    return str(order.total)


def queue_order_total(order):
    coordinator = TaskCoordinator(
        coordination_config=CoordinatorConfig(
            enabled=True,
            database_alias=settings.TASK_COORDINATOR_DATABASE_ALIAS,
        ),
    )
    try:
        return coordinator.launch(
            recalculate_order_total,
            order.pk,
            conflict_ids={Order._meta.label: [order.pk]},
            safe_replay=True,
        )
    except SubmissionRejected as exc:
        logger.warning("Order total job %s refused: %s", exc.task_key, exc)
        return None
```

The worker replaces the total with a fresh calculation. Two runs could read different sets of order lines and save their totals out of order, leaving the older calculation in the database. Repeating the entire calculation is safe because it replaces the total rather than adding to it. This assumes saving the order has no additional effects, such as charging the customer or sending mail.

A successful launch returns a task key for looking up progress and the result. If the order is already reserved, launch raises `SubmissionRejected`. It can also raise that exception if preparing the job fails for another reason. The example returns `None` on refusal; in a view, use that result to tell the user the job did not start. Jobs for other orders can still run.

Use the model’s `_meta.label` and the saved object’s primary key. The coordinator lowercases the label and turns the key into a string to match reservations. It does not check that the label names a real model. A mistyped label reserves the wrong name and provides no protection for the intended record.

## How it works

```mermaid
flowchart LR
    A["Application names records and launches"] --> B["Coordinator reserves records in the database"]
    B --> C["django-q2 queues and runs the job"]
    C --> D["Coordinator records the outcome and releases records"]
    E["Scheduled recovery checks interrupted work"] --> B
```

When you launch a job, the coordinator records it in your database and reserves the records you named. django-q2 puts the job on its queue and runs it in a worker. The coordinator records the outcome and releases the records when it has enough information to do so safely. A recovery job you schedule checks for work interrupted along the way. The cache is used for live progress messages. Reservations stay in the database.

The coordinator currently works only with django-q2. django-q2 queues and runs your jobs. The coordinator works alongside it: it reserves records, tracks what happened to each job and helps you recover from interruptions. You need both. Celery and Django's built-in Tasks framework are not supported. The queue you choose within q2 affects recovery. Automatic coordinator retries need q2's ORM queue, which stores its messages in the database. See [When things go wrong](./when-things-go-wrong.md) for what can be retried.

## Choose what you need

Plain django-q2 is enough when you only need to run a function later, such as generating independent reports or processing separate files. It puts jobs on a queue, runs them in worker processes, and collects their results.

Add Task Coordinator when jobs can touch the same records and you need to refuse an overlap before a second job runs. It also gives your application a way to report progress and review work that did not finish normally. You still choose the records to reserve and decide what the job does when it runs.

## Choose a database

Use a database with row locking that can refuse a lock immediately when another transaction holds it. Configure the connection to use Read Committed isolation. PostgreSQL and SQL Server are verified. MySQL, MariaDB and Oracle should work but have not been tested by the project. SQLite does not support background coordination.

## Know the limits

Reservations do not automatically block ordinary Django saves. If a view, command or another process also writes those records, it must use the same protection rules for those writes to respect the reservations. Standalone jobs cannot use the Stop control that PowerCRUD provides for its background bulk jobs.

!!! warning "A killed worker can leave records reserved"

    If a standalone worker dies partway through a job, reservations can stay in place until an operator checks what happened and acts. Run periodic recovery so your application can handle the cases it can resolve and show you the ones that need attention.

    Set `safe_replay=True` only when repeating the whole job is safe even if it already did some work. The example recomputes and replaces one value, so it is safe to repeat under the assumptions above. The flag lets the coordinator automatically retry eligible jobs on the q2 ORM queue. It does not undo earlier changes or guarantee that every interrupted job can be retried.

## Where to go next

Start with [Quick start](./quick-start.md) to set up the database and worker. Continue with [Running jobs](./running-jobs.md) for progress and record protection, and [When things go wrong](./when-things-go-wrong.md) for recovery and operator checks. [Settings](./settings.md) lists the configuration options.

# Running jobs

Launch an importable function, keep the task key, then use that key to check the result. In this example, assume your app has `Order`, `Customer`, and `OrderLine` models. The order has a customer and the line has an `order` foreign key with `on_delete=models.CASCADE`.

## 1. Launch work for two records

This function queues the same order-total calculation as the [Overview](./index.md), with a batch identifier and the order's customer included in its reservation. Import the worker by its dotted path.

```python
import logging
from uuid import uuid4

from powercrud.task_coordinator.exceptions import SubmissionRejected, SubmissionUncertain

from orders.models import Customer, Order

logger = logging.getLogger(__name__)


def submit_order_total(coordinator, order, batch):
    key = f"order-total-{order.pk}-{uuid4().hex}"
    try:
        return coordinator.launch(
            "orders.jobs.recalculate_order_total",
            order.pk,
            worker_kwargs={"batch": batch},
            task_key=key,
            conflict_ids={
                Order._meta.label: [order.pk],
                Customer._meta.label: [order.customer_id],
            },
            safe_replay=True,
        )
    except SubmissionRejected as exc:
        logger.warning("Order job %s refused: %s", exc.task_key, exc)
        return None
    except SubmissionUncertain as exc:
        logger.error("Check delivery of order job %s: %s", exc.task_key, exc)
        raise
```

The Overview worker accepts extra named arguments through `**metadata`. To consume the batch identifier, read `metadata["batch"]` in that worker. The UUID suffix makes the key fresh for each submission. Keep the key if submission is uncertain and [check the original job](./when-things-go-wrong.md#the-launch-was-refused) before submitting a replacement.

Use the saved object's primary key and its model's `_meta.label`. Labels are lowercased and keys become strings. A typo in a label does not raise an error and leaves the intended record unprotected. Callers that should respect the same reservations must use the same namespace.

## 2. Read the job's status

Check authorization for this exact job in your view before calling this function. It uses the observation's status and handles a finished job whose details are still being published.

```python
def order_job_status(coordinator, task_key):
    observation = coordinator.get_task_observation(task_key)
    if not observation["terminal"]:
        return {"status": observation["status"], "progress": observation["progress"]}
    if observation["status"] == "success" and observation["details"] is None:
        return {"status": "success", "result_pending": True}
    return {"status": observation["status"], "details": observation["details"]}
```

| Status | Meaning |
| --- | --- |
| `pending` | The job is waiting to start or submission is still in progress. |
| `in_progress` | A worker is running the job. |
| `success` | The job completed successfully. |
| `failed` | The job ended unsuccessfully or was cancelled before starting. |
| `unknown` | There is no reliable status to show. Check the reason and whether the result has expired. |

Report live progress with `get_current_task().manager.update_progress(task_key, message)` from the worker. Keep user-visible results small and store important business data in your own models. A task key is not permission to see its result.

For a result that needs a business message or record counts, return a `BusinessOutcome` instead of a plain value:

```python
from powercrud.task_coordinator.types import BusinessOutcome


def check_totals(totals, *, task_key, **metadata):
    invalid = sum(total < 0 for total in totals)
    return BusinessOutcome(
        status="partial" if invalid else "success",
        processed_count=len(totals) - invalid,
        total_count=len(totals),
        message=f"{invalid} totals need review",
    )
```

The business status can be `success`, `failed` or `partial`. It describes the work your function reports. The observation's status describes what the coordinator knows about the job. Standalone jobs do not have a Stop action. See [recovery](./when-things-go-wrong.md#the-job-stopped-partway) when a worker dies during a run.

## 3. Protect ordinary writes

A reservation can only block an ordinary write that cooperates. Put the guard and the save in the same transaction, on the same database alias as the job. Here the customer relation is declared so the guard checks both the old and new customer as well as the order.

```python
# settings.py
TASK_COORDINATOR_PROTECTED_RELATIONSHIPS = {
    "task_coordinator": [
        ("orders.Order", "customer"),
        ("orders.OrderLine", "order"),
    ],
}
```

```python
from django.db import transaction
from powercrud.task_coordinator.relationships import RelationshipGuard


def change_customer(coordinator, order, customer):
    alias = coordinator.get_coordination_config().database_alias
    with transaction.atomic(using=alias):
        guard = RelationshipGuard(coordinator)
        guard.protect_changes(order, foreign_keys={"customer": customer})
        order.customer = customer
        order.save(using=alias, update_fields=["customer"])
```

Catch `ResourceContention` from `powercrud.task_coordinator.database_resources` outside the transaction. A separate call to `check_conflict()` only observes the reservation at that instant and cannot replace the guard. Applications that change many-to-many relations must declare the relevant through-model relationships and pass the intended related records to `protect_changes(many_to_many=…)`.

## 4. Delete through the guard

The declaration above includes the foreign key that makes order lines cascade when an order is deleted. Include every cascade the deletion can follow. If your order model has a custom `delete()`, move its guarded validation into a `before_protected_delete()` method on `Order`, for example:

```python
from django.core.exceptions import ValidationError


def before_protected_delete(self):
    if self.status == "paid":
        raise ValidationError("Paid orders cannot be deleted.")
```

Call the guarded collector from inside your transaction:

```python
def delete_order(coordinator, order):
    alias = coordinator.get_coordination_config().database_alias
    with transaction.atomic(using=alias):
        RelationshipGuard(coordinator).delete(type(order), [order.pk])
```

The guard calls the validation hook and uses Django's collector without running the custom `delete()` body. Guarded deletion accepts CASCADE, SET_NULL, PROTECT, RESTRICT and DO_NOTHING.

## 5. Add history when users need it

Use an importable manager class and a migrated application model. This example uses a unique `task_name` field and a `status` field. The mapping disables fields this model does not store.

```python
# orders/coordinator.py
from powercrud.task_coordinator import TaskCoordinator
from powercrud.task_coordinator.tracking import ModelTrackingMixin


class OrderCoordinator(ModelTrackingMixin, TaskCoordinator):
    record_model_path = "orders.JobHistory"
    field_map = dict.fromkeys((
        "message", "progress", "user", "affected", "kwargs", "args",
        "result", "cleaned", "completed_at", "failed_at",
    ))
```

Instantiate `OrderCoordinator` with the same configuration you pass to `TaskCoordinator` and use it as the launcher. The worker can import the class to write lifecycle updates. If you extend it, keep reporting hooks short and make required cleanup safe to repeat.

# Bulk Editing (Async)

Move a bulk edit or delete to a background worker when it may take too long for a web request. Start with a working [synchronous bulk view](./bulk_edit_sync.md).

## 1. Configure the application

```bash
pip install "django-powercrud[async]" "psycopg[binary]"
```

This PostgreSQL example uses one database for application writes, coordinator records and the q2 ORM queue. Keep your existing Django apps and middleware. Set the PostgreSQL connection variables in both web and worker processes.

```python
# settings.py
import os
from pathlib import Path

from psycopg import IsolationLevel

INSTALLED_APPS += ["django_q", "powercrud.task_coordinator"]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["PGDATABASE"],
        "USER": os.environ["PGUSER"],
        "HOST": os.environ["PGHOST"],
        "OPTIONS": {"isolation_level": IsolationLevel.READ_COMMITTED},
    }
}

TASK_COORDINATOR_DATABASE_ALIAS = "default"

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
        "LOCATION": Path.home() / ".powercrud-progress",
    }
}
POWERCRUD_SETTINGS = {"ASYNC_ENABLED": True, "CACHE_NAME": "default"}

Q_CLUSTER = {
    "name": "powercrud",
    "orm": "default",
    "timeout": 250,
    "retry": 300,
    "max_attempts": 0,
}
DATA_UPLOAD_MAX_NUMBER_FIELDS = 1100
```

Measure the largest job you allow, including related writes, and set q2's `timeout` above its expected duration with room for normal variation. Keep q2's `retry` higher than that timeout. The example allows input headroom for the default 1,000 selected rows. Allow more fields if users submit many related values.

Use a shared cache if your web and worker processes need to exchange live progress. The file cache shown here is for processes sharing one account and filesystem. See [Task Coordinator Settings](../task-coordinator/settings.md) for database options, timing and recovery.

```bash
python manage.py migrate
python manage.py pcrud_install_recovery_schedule
python manage.py qcluster
```

Keep the worker running separately from Django's web server. The command installs PowerCRUD's recurring recovery job in the q2 schedule.

## 2. Enable background work on the view

```python
from django.urls import include, path
from neapolitan.views import CRUDView
from powercrud.mixins import PowerCRUDAsyncMixin

from .models import Book


class BookView(PowerCRUDAsyncMixin, CRUDView):
    model = Book
    base_template_path = "catalogue/base.html"
    use_htmx = True
    use_modal = True
    fields = ["title", "pages"]
    bulk_fields = ["pages"]
    bulk_async = True
    bulk_min_async_records = 2


urlpatterns = [
    path("books/", include(BookView.get_urls())),
    path("powercrud/", include("powercrud.urls")),
]
```

Leave `bulk_update_persistence_backend_path` unset for background updates. Use a [synchronous view](./advanced/persistence_hooks_async_bulk.md) when a bulk update needs custom persistence. If enabling background deletes, declare the affected [relationships](../task-coordinator/settings.md#django-settings) and follow the [guarded delete rules](../task-coordinator/running-jobs.md#4-delete-through-the-guard).

## 3. Submit a job

Select at least two rows and submit a Pages edit. Smaller selections run in the request. A queued edit opens a progress panel; completed jobs show the outcome there. The [optional dashboard](./async_dashboard.md) keeps application history after the panel closes.

A user who may stop the job can choose **Request stop**. If the worker stops before committing, the panel reports **Stopped** and the protected writes roll back. If the write has already committed, it reports **Completed**. A request to stop is not a promise that the operation has stopped. See the [async reference](../reference/async.md) for access and polling.

To customize the job title in the progress panel and dashboard, override [`get_bulk_task_title()`](../reference/hooks.md#async-hooks-and-extension-points).

PowerCRUD checks access and row rules when the user submits the form. Before writing, the worker loads every selected record on the write database. If a record is missing, the whole job fails without changing the remaining records. Turning off `ASYNC_ENABLED` prevents new background submissions; it does not cancel jobs already queued. Leave the worker and coordinator configured while those jobs finish.

??? example "Update related records from the model's save method"

    If a background Pages edit also updates the book's genres, add the related records to the job before writing them. This example assumes a `Book.genres` relation and a `Genre.name` field. Adapt the update to your application's rules.

    ```python
    from django.conf import settings
    from django.db import router, transaction
    from powercrud.async_context import get_current_task, register_descendant_conflicts

    # Inside the Book model, with Genre imported from the same app.
    def save(self, *args, using=None, **kwargs):
        alias = using or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=alias):
            existing = self.pk is not None and not self._state.adding
            guard = None
            if existing and get_current_task() is None and getattr(
                settings, "TASK_COORDINATOR_DATABASE_ALIAS", None
            ):
                from powercrud.async_manager import AsyncManager
                from powercrud.task_coordinator.relationships import RelationshipGuard

                guard = RelationshipGuard(AsyncManager())
                guard.lock(type(self), [self.pk])
            genres = (
                list(self.genres.using(alias).values_list("pk", flat=True))
                if existing else []
            )
            if genres and get_current_task() is not None:
                register_descendant_conflicts(Genre._meta.label, genres)
            elif guard is not None:
                guard.lock(Genre, genres)
            super().save(*args, using=alias, **kwargs)
            Genre.objects.using(alias).filter(pk__in=genres).update(
                name=f"Updated with book {self.pk}"
            )
    ```

    For a Pages edit on an existing book, each path updates the same genres. The background writer passes its alias and adds the genres to the job's reservation. An ordinary save resolves the alias through Django when needed and uses the same PowerCRUD coordinator namespace as the job. If your project uses a custom manager or namespace, use that same manager for the ordinary guard. Keep the parent and related updates in one transaction; a failure rolls both back.

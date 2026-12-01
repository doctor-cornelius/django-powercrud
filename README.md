# Django PowerCRUD

[![PyPI](https://img.shields.io/pypi/v/django-powercrud.svg?cacheSeconds=300)](https://pypi.org/project/django-powercrud/)
[![Run Test Matrix](https://github.com/doctor-cornelius/django-powercrud/actions/workflows/pr_tests.yml/badge.svg)](https://github.com/doctor-cornelius/django-powercrud/actions/workflows/pr_tests.yml)
[![Security](https://github.com/doctor-cornelius/django-powercrud/actions/workflows/security.yml/badge.svg)](https://github.com/doctor-cornelius/django-powercrud/actions/workflows/security.yml)
[![codecov](https://codecov.io/github/doctor-cornelius/django-powercrud/branch/main/graph/badge.svg)](https://codecov.io/github/doctor-cornelius/django-powercrud)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13%20%7C%203.14-blue)](#supported-versions)
[![Django](https://img.shields.io/badge/django-5.2%20%7C%206.1-0C4B33)](#supported-versions)

**Advanced CRUD for perfectionists with deadlines. An opinionated Django package for shipping production-grade CRUD screens with filtering, bulk operations, inline editing, and async workflows.**

PowerCRUD extends [Neapolitan](https://github.com/carltongibson/neapolitan)’s view layer with the practical infrastructure needed for real operational interfaces.

## Why PowerCRUD

- **Production-ready CRUD – faster**  
  HTMX responses, modal forms, inline row editing, and filter sidebars are configured through class attributes rather than custom templates.

- **Bulk operations that scale**  
  Start synchronously with selection persistence and validation controls, then opt into async queueing with conflict locks, progress polling, and an optional dashboard when jobs run longer.

- **One async toolkit everywhere**  
  The async manager, conflict handling, and progress API are reusable from admin actions, management commands, or bespoke launch sites so background work behaves consistently.

- **Batteries included**  
  Sample app, Docker dev stack, management commands, Tailwind safelist tooling, and a maintained pytest/Playwright suite keep the project teachable and testable.

See the [full documentation](https://doctor-cornelius.github.io/django-powercrud/).

## Key Features

- HTMX-enabled CRUD views with modal create/edit/delete flows.
- Inline row editing with dependency-aware widgets, lock checks, and permission guards.
- Bulk edit/delete with selection persistence and an optional async path.
- Async infrastructure: conflict locks, progress cache, django-q2 workers, cleanup command, optional dashboard persistence.
- Filtering, sorting, and pagination helpers backed by tuned templates.
- First-party presentation packs: built-in DaisyUI and maintained Bootstrap 5 templates, assets, and widget presentation.
- Independent template packs: a tested public contract for authors to create and publish another framework integration.
- Styling controls, template and pack scaffolding, and Tailwind safelist extraction.
- Production extension points: persistence hooks, permission-aware actions, queryset annotation columns, lazy evaluation, and optional saved favourites.
- Two supported API styles: the direct Base Configuration API plus structured declarations for reusable field and action intent.
- Tooling support: Dockerised dev environment, management commands, pytest + Playwright coverage.

## Install

```bash
pip install django-powercrud
```

Django and Neapolitan are installed with PowerCRUD. Crispy Forms is optional.
Add `powercrud`, `neapolitan`, and `django_htmx` to `INSTALLED_APPS` and
follow the [Django setup instructions](https://doctor-cornelius.github.io/django-powercrud/guides/getting_started/#required-configuration).

## Quick Examples

### Core CRUD (synchronous)

```python
from neapolitan.views import CRUDView
from powercrud.mixins import PowerCRUDMixin


class ProjectCRUDView(PowerCRUDMixin, CRUDView):
    model = Project
    base_template_path = "core/base.html"

    # Core configuration
    fields = ["name", "owner", "status", "created_date"]
    properties = ["is_overdue"]
    filterset_fields = ["owner", "status", "created_date"]
    paginate_by = 25

    # UX helpers
    use_htmx = True
    use_modal = True
    inline_edit_fields = ["status", "owner"]

    # Bulk operations (synchronous)
    bulk_fields = ["status", "owner"]
    bulk_delete = True
```

This single view serves a filtered list, modal forms, inline edits, and synchronous bulk edits - no async stack required.

### Structured declarations for repeated intent

The Base Configuration API above remains the most direct place to start. When the same field participates in several surfaces, the Structured Declaration API can keep that intent together and make it reusable:

```python
from neapolitan.views import CRUDView
from powercrud.mixins import PowerCRUDMixin
from powercrud.powerfields import PowerField


PROJECT_STATUS = PowerField(
    "status",
    default_list=True,
    form=True,
    inline=True,
    bulk=True,
)


class ProjectCRUDView(PowerCRUDMixin, CRUDView):
    model = Project
    power_fields = [
        PowerField("name", default_list=True, form=True),
        PowerField("owner", default_list=True, form=True),
        PROJECT_STATUS,
    ]
```

Choose either Base Configuration field-intent attributes or `power_fields` within one view inheritance chain; do not mix them. `PowerAction` and `PowerButton` provide reusable action and toolbar declarations and may be mixed with Base API action dictionaries. See [Choosing an API Style](https://doctor-cornelius.github.io/django-powercrud/guides/structured_api/) for the decision guide.

### Async bulk (opt-in)

```python
from neapolitan.views import CRUDView
from powercrud.mixins import PowerCRUDAsyncMixin


class ProjectAsyncCRUDView(PowerCRUDAsyncMixin, CRUDView):
    model = Project
    base_template_path = "core/base.html"

    bulk_fields = ["status", "owner"]
    bulk_delete = True
    bulk_async = True
    bulk_min_async_records = 20
    bulk_async_conflict_checking = True

    # Optional async dashboard manager
    async_manager_class_path = "myapp.async_manager.AppAsyncManager"
```

Here async queueing is explicit: you opt in by using `PowerCRUDAsyncMixin`, enabling `bulk_async`, setting `POWERCRUD_SETTINGS["ASYNC_ENABLED"] = True`, and configuring django-q2 (`django_q` in `INSTALLED_APPS`, `Q_CLUSTER`, a running worker, and a shared cache). Selections below the configured threshold run synchronously. Direct manager launches also require global enablement.

## Getting Started

- Install `django-powercrud`, add `powercrud`, `neapolitan`, and `django_htmx`, then follow the [Getting Started](https://doctor-cornelius.github.io/django-powercrud/guides/getting_started/) guide for base template requirements.
- Continue with [Setup & Core CRUD basics](https://doctor-cornelius.github.io/django-powercrud/guides/setup_core_crud/) for the first full view configuration, then use [Filtering](https://doctor-cornelius.github.io/django-powercrud/guides/filtering/) for the dedicated filter guide.
- Read [PowerCRUD Concepts](https://doctor-cornelius.github.io/django-powercrud/guides/concepts/) for the mental model behind surfaces, field intent, actions, presentation, selection, and bulk work, then [Choosing an API Style](https://doctor-cornelius.github.io/django-powercrud/guides/structured_api/) when repeated configuration starts to obscure that intent.
- Add [Inline editing](https://doctor-cornelius.github.io/django-powercrud/guides/inline_editing/) and [Bulk editing (synchronous)](https://doctor-cornelius.github.io/django-powercrud/guides/bulk_edit_sync/), then move to [Async Manager](https://doctor-cornelius.github.io/django-powercrud/guides/async_manager/) and [Bulk editing (async)](https://doctor-cornelius.github.io/django-powercrud/guides/bulk_edit_async/) when you need background work.
- Use [Styling & Tailwind](https://doctor-cornelius.github.io/django-powercrud/guides/styling_tailwind/) and [Customisation tips](https://doctor-cornelius.github.io/django-powercrud/guides/advanced/customisation_tips/) to adapt templates.
- See [Template Packs](https://doctor-cornelius.github.io/django-powercrud/template_packs/) to select DaisyUI or Bootstrap 5, customise a selected pack, or learn the compatible-pack contract.
- Use the [Advanced Guides](https://doctor-cornelius.github.io/django-powercrud/guides/advanced/) for persistence, permission-aware affordances, saved favourites, queryset annotations, and lazy evaluation in larger applications.

## Tooling & References

- **Sample app** – complete walkthrough of every feature.  
- **Docker dev environment** – Django, Postgres, Redis, Vite, django-q2.  
- **Management commands** – template and pack scaffolding, Tailwind safelist extraction, async cleanup.
- **Testing** – [suite selection, focused commands, coverage, and browser testing](https://doctor-cornelius.github.io/django-powercrud/reference/testing/).

## Supported Versions

PowerCRUD is tested against the following combinations:

- Python 3.12 with Django 5.2 and 6.1
- Python 3.13 with Django 5.2 and 6.1
- Python 3.14 with Django 5.2 and 6.1

The CI matrix exercises each supported pairing automatically.

## Development Setup

PowerCRUD’s development environment is Docker-first. From the project root:

```bash
./runproj up          # build images, start services, enter the Django container
./runproj exec "./runtests --pytest"  # run both server suites and focused Bootstrap server coverage
./runproj exec "./runtests"           # run server suites, build assets, and run browser suites
```

Dependencies are managed with [`uv`](https://github.com/astral-sh/uv); the Docker image installs them into the system interpreter so you never need to activate a virtual environment inside the container. See the [Dockerised Development Environment guide](https://doctor-cornelius.github.io/django-powercrud/reference/dockerised_dev/) for full details.

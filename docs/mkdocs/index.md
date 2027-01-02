# Home

**Advanced CRUD for perfectionists with deadlines. An opinionated Django package for shipping production-grade CRUD screens with filtering, bulk operations, inline editing, and async workflows.**

PowerCRUD extends [`Neapolitan`](https://github.com/carltongibson/neapolitan)’s view layer with the practical infrastructure needed for real operational interfaces.

## Where to start

1. **First view online**

    - [Getting Started](guides/getting_started.md) for installation and base template requirements.  
    - [Setup & Core CRUD basics](guides/setup_core_crud.md) for the first full view configuration.
    - [Filtering](guides/filtering.md) for default vs optional filters, sorting, null helpers, and custom filterset behavior.

2. **Improve day-to-day editing**  

    - [Inline editing](guides/inline_editing.md) to adjust rows in place.  
    - [Forms](guides/forms.md) for generated vs custom forms, contextual display fields, disabled inputs, and parent/child dropdown queryset scoping.
    - [Bulk editing (synchronous)](guides/bulk_edit_sync.md) for multi-record updates with validation controls.
    - [Persistence Hooks](guides/advanced/persistence_hooks_sync.md) for moving validated writes into app services without scattering save logic.

3. **Handle long-running work**  

    - [Async Manager](guides/async_manager.md) shows how to launch, observe, and authorize PowerCRUD jobs.
    - [Bulk editing (async)](guides/bulk_edit_async.md) queues jobs through django-q2.  
    - [Async Bulk Persistence](guides/advanced/persistence_hooks_async_bulk.md) explains when to use a synchronous custom persistence hook.
    - [Async dashboard add-on](guides/async_dashboard.md) persists lifecycle data.

4. **Tune styling and behaviour**  

    - [Template Packs](template_packs/index.md) explains the DaisyUI default, supported Bootstrap option, and pack contract.
    - [Styling & Tailwind](guides/styling_tailwind.md) covers DaisyUI/Tailwind controls and safelists.
    - [Customisation tips](guides/advanced/customisation_tips.md) shows template overrides, extra actions, and mixin hooks.
    - [PowerCRUD Concepts](guides/concepts.md) puts the setup guides in perspective and explains the mental model behind surfaces, field intent, actions, presentation, selection, bulk work, and async work.
    - [Structured API](guides/structured_api/index.md) explains when to use `PowerField`, `PowerAction`, and `PowerButton` for repeated field and action config.
    - [Advanced Guides](guides/advanced/index.md) collects deeper implementation walkthroughs for trickier extension patterns, including the optional saved favourites add-on.
    - [Permission-Aware Affordances](guides/advanced/permission_aware_affordances.md) explains how to hide or disable unavailable operations without mixing permission checks into row-state hooks.
    - [PowerCRUD Recipes](guides/advanced/recipes.md) shows Base API patterns you can adapt.

!!! tip "Two API styles"
    PowerCRUD's Base API uses class attributes, hooks, lists, and dictionaries directly. The Structured API uses `PowerField`, `PowerAction`, and `PowerButton` to group repeated intent into reusable declaration objects. Both styles use the same runtime behavior.

## What ships in the box

- Enhanced CRUD views with property support, field exclusions, and customizable display options
- Modal-based create, edit, and delete forms with HTMX integration
- Inline row editing with HTMX-powered reactive updates and conflict detection
- Sortable tables with pagination and responsive column controls
- Reactive filtering and search with M2M logic and custom queryset handling
- Bulk edit and delete operations with atomic transactions and async processing
- Background jobs with database reservations, live progress, and optional history
- DaisyUI/Tailwind default styling, a supported Bootstrap 5 pack, and explicit template-pack extension points
- Crispy forms integration and HTML5 widgets
- Management commands for template bootstrapping and asset utilities
- Comprehensive sample app and Docker development setup

## Async in brief

PowerCRUD submits bulk jobs through [Task Coordinator](task-coordinator/index.md). The coordinator reserves records in the database, django-q2 runs the job, and PowerCRUD shows progress and the outcome. Start with [Bulk Editing (Async)](guides/bulk_edit_async.md) to configure your project.

See [Async architecture](reference/async.md) for details.

## Reference map

- Base API reference: [config_options.md](reference/config_options.md)
- Concepts guide: [concepts.md](guides/concepts.md)
- Structured API guide: [Choosing an API Style](guides/structured_api/index.md)
- PowerField guide/reference: [guide](guides/structured_api/powerfields.md), [reference](reference/powerfields.md)
- PowerAction and PowerButton guide/reference: [guide](guides/structured_api/poweractions.md), [reference](reference/poweractions.md)
- Hooks reference: [hooks.md](reference/hooks.md)  
- Permission-aware affordances: [permission_aware_affordances.md](guides/advanced/permission_aware_affordances.md)
- Complete class example: [complete_example.md](reference/complete_example.md)  
- Tooling: [dockerised_dev.md](reference/dockerised_dev.md), [mgmt_commands.md](reference/mgmt_commands.md), [testing.md](reference/testing.md)  
- Sample app overview: [sample_app.md](reference/sample_app.md)  

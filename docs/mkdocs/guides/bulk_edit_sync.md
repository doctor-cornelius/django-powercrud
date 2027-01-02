# Bulk Editing (Synchronous)

Let users edit or delete multiple records at once without bringing async into the picture yet. This chapter shows the minimum configuration, common tweaks, and guardrails. The [background guide](bulk_edit_async.md) covers queueing, progress, and Stop.

Use this path when the selected records can be updated within a normal request. If the work is long-running or needs conflict tracking, keep this configuration and add the async layer later.

---

## Prerequisites

- [Setup & Core CRUD basics](./setup_core_crud.md) completed (PowerCRUD view up and running).
- HTMX + modals enabled (`use_htmx = True`, `use_modal = True`).
- Your templates include the HTMX script and modal markup (as per [Setup & Core CRUD basics](./setup_core_crud.md)).

---

## 1. Enable bulk edit & delete

```python
class ProjectCRUDView(PowerCRUDMixin, CRUDView):
    model = models.Project
    base_template_path = "myapp/base.html"

    use_htmx = True
    use_modal = True

    bulk_fields = ["status", "owner", "priority"]
    bulk_delete = True
```

This is the complete minimum setup. Every entry in `bulk_fields` must be an editable model field. If you include a field with `editable=False`, PowerCRUD raises a configuration error during view setup. In practice, bulk-edit fields should also appear in your normal `fields` list when you want the list and bulk-edit surfaces to stay aligned.

- `bulk_fields` lists the fields that appear in the bulk edit form.
- `bulk_delete = True` adds a “Delete selected” option.
- HTMX + modal support are required for the bulk UI.
- The server validates `fields_to_update` against configured `bulk_fields`, so tampered POST payloads cannot update fields outside the declared bulk-edit surface.
- Override `has_power_bulk_update_permission(request)` or `has_power_bulk_delete_permission(request)` when the current user should not see or call those PowerCRUD-owned bulk operations. These hooks are operation-level; `bulk_fields` remains the field allow-list.

Selections persist across pagination because PowerCRUD stores them in the session for the current view.

The selector controls are shared PowerCRUD selection controls. Permitted built-in `bulk_fields` and `bulk_delete` render them when the bulk UI is usable, and permitted selection-aware `extra_buttons` can also render them without enabling the built-in bulk edit/delete modal. This guide focuses on the built-in bulk-edit consumer of that selection state.

---

## 2. Understand validation and saving

By default PowerCRUD runs `full_clean()` and then `save()` for each object. Operations remain atomic—if any record fails, the whole transaction rolls back. Most applications should keep that behaviour.

??? info "Skipping per-object full_clean for trusted high-throughput updates"

    If you trust the inputs and need throughput:

    ```python
    class ProjectCRUDView(PowerCRUDMixin, CRUDView):
        # …
        bulk_full_clean = False   # skip full_clean per object
    ```

### Routing sync bulk updates through one hook

Once PowerCRUD has built the normalized sync bulk payload, it routes the write through `persist_bulk_update(...)`:

For the canonical contract, see the [Hooks reference](../reference/hooks.md#persist_bulk_update).

If you want a more practical walkthrough of routing sync bulk writes through an app service, see [Persistence Hooks](advanced/persistence_hooks_sync.md).

```python
def persist_bulk_update(
    self,
    *,
    queryset,
    fields_to_update,
    field_data,
    progress_callback=None,
):
    return super().persist_bulk_update(
        queryset=queryset,
        fields_to_update=fields_to_update,
        field_data=field_data,
        progress_callback=progress_callback,
    )
```

Use this hook when the app wants PowerCRUD to keep the modal UI, payload normalization, and result handling, but wants the actual sync bulk write orchestration to live in an application service.

Notes:

- `fields_to_update` is the normalized list of selected bulk-edit fields.
- `field_data` contains the normalized field payload PowerCRUD built from the request, including relation and many-to-many metadata.
- The hook returns the standard PowerCRUD bulk result dict with `success`, `success_records`, and `errors`.
- This hook handles synchronous bulk updates. When database coordination is enabled, use the [cooperating persistence example](advanced/persistence_hooks_sync.md#9-wire-a-cooperating-synchronous-view) before overriding it.

### Handling validation errors in `persist_bulk_update()`

If your bulk write logic needs to validate each selected row before the batch is applied, return the normal handled PowerCRUD bulk result payload instead of raising an unhandled exception.

In the current contract:

- `success` is `False`
- `success_records` is usually `0` for a validation failure in the built-in transactional path
- `errors` is a list of `(label, messages)` tuples
- PowerCRUD re-renders the bulk edit modal with those errors and keeps the selection in place

Example pattern for a bulk status-style update:

```python
def persist_bulk_update(
    self,
    *,
    queryset,
    fields_to_update,
    field_data,
    progress_callback=None,
):
    errors = []

    for obj in queryset:
        for item in field_data:
            if item["field"] == "status":
                obj.status = item["value"]

        try:
            obj.full_clean()
        except ValidationError as exc:
            if hasattr(exc, "message_dict"):
                for field, messages in exc.message_dict.items():
                    errors.append((field, list(messages)))
            else:
                errors.append(
                    ("general", list(getattr(exc, "messages", [str(exc)])))
                )

    if errors:
        return {
            "success": False,
            "success_records": 0,
            "errors": errors,
        }

    for obj in queryset:
        obj.save()

    return {
        "success": True,
        "success_records": queryset.count(),
        "errors": [],
    }
```

Important behavior notes:

- The built-in sync bulk update path is transactional. If validation fails while the built-in backend is applying the batch, the transaction is rolled back and the modal shows the handled errors.
- If you override `persist_bulk_update(...)`, your app owns the validation strategy. You can still preserve PowerCRUD's UI behavior by returning the same handled result shape.
- The first tuple item in `errors` is a generic label such as a field name or `"general"`. It is not limited to object primary keys.

If you want a real importable sample of this pattern, see the sample app note in [Sample app overview](../reference/sample_app.md).

---

## 3. Configure choices when the bulk form needs them {#dropdowns-choices}

### Configure dropdowns

These settings control the dropdowns users see when editing choice/foreign key fields in the bulk form.

#### Sort dropdown options

```python
dropdown_sort_options = {
    "owner": "name",
    "priority": "-order",
}
```

#### Restrict options

Override `get_bulk_choices_for_field` if the defaults are too broad:

See the [Hooks reference](../reference/hooks.md#get_bulk_choices_for_field) for the canonical contract for this hook and [Hooks reference](../reference/hooks.md#get_bulk_selection_key_suffix) for bulk selection scoping.

```python
def get_bulk_choices_for_field(self, field_name, field):
    qs = super().get_bulk_choices_for_field(field_name, field)
    if field_name == "owner":
        return qs.filter(active=True)
    return qs
```

### ManyToMany value controls

Bulk field selection and ManyToMany `add`, `remove`, or `replace` operations remain generic PowerCRUD behaviour. The selected template pack controls only the visible bulk value widget.

When a ManyToMany field is enabled for the update, both first-party packs show the operation choices above a standard searchable multiselect. **Replace with selected** is visibly selected by default, matching the server-side default when no operation value is submitted.

The multiselect keeps selected options in the menu with checked state, lets an option click add or remove it without closing the menu, and provides clear-all. Its dropdown opens directly beside the visible control rather than covering the operation choices or appearing below an oversized wrapper. Django still receives the normal multi-value selection, and PowerCRUD still applies the chosen add/remove/replace operation.

---

## 4. Work with selection across pages

PowerCRUD stores selections per view in the Django session. They survive pagination, sorting, and filter changes until the user clears them (or the session expires). You can scope them further:

```python
def get_bulk_selection_key_suffix(self):
    return f"user_{self.request.user.id}"
```

This keeps each user’s selection independent.

!!! note "Current-page range selection"

    End users can `Shift` + click row checkboxes to select or clear a contiguous range on the currently visible page.
    This shortcut only applies to rows rendered on the current page; it does not span pagination boundaries.

    The select-all header and row checkbox column are pinned to the logical start of the table by default. They remain visible during horizontal table scrolling. When row actions are also sticky at logical start, the action column pins immediately after selection; logical-end actions can remain pinned at the opposite edge.

### Select all matching records

When at least one row is selected and the active filtered queryset still contains additional rows, PowerCRUD can offer a contextual bulk-selection action on the metadata line above the table.

- Set `show_bulk_selection_meta = False` if you want to hide this metadata action row independently of `show_record_count`.
- The action adds rows from the **currently filtered queryset**, in the queryset's current ordering, into the persisted bulk selection.
- Existing selections outside the current filter are preserved.
- If the user changes filters afterward, the global bulk-selection count stays as-is until they clear it.
- When the filtered queryset is larger than the remaining capacity, PowerCRUD offers a clickable capped action such as `Add 998 more from 1030 matching records`.

Configure the global cap in `POWERCRUD_SETTINGS`:

```python
POWERCRUD_SETTINGS = {
    "BULK_MAX_SELECTED_RECORDS": 1000,
}
```

This cap is a PowerCRUD product limit for the current bulk-selection pipeline. It is separate from Django's lower-level `DATA_UPLOAD_MAX_NUMBER_FIELDS` safeguard.

Set Django's `DATA_UPLOAD_MAX_NUMBER_FIELDS` above `BULK_MAX_SELECTED_RECORDS`. The form submits one field per selected record plus fields for CSRF, operation controls and edited values. With both defaults at 1,000, Django rejects a full-cap submission before PowerCRUD can run it. For a cap of 1,000 records, `DATA_UPLOAD_MAX_NUMBER_FIELDS = 1100` is an example. Allow more headroom if the form can submit many values for many-to-many fields.

??? note "Table of Illustrative Record Selection States"

    | Situation | Result line | Toolbar / selection UI |
    |-------------|-------------|------------------------|
    | No filters, nothing selected | `Showing 1-15 of 173 total records` | no bulk controls |
    | 4 rows selected on current page | `Showing 1-15 of 173 total records` | `Bulk Edit 4`, `Clear Selection` |
    | 4 rows selected, total 173, within cap | `Showing 1-15 of 173 total records` | `Bulk Edit 4`, `Clear Selection`, plus `Select all 173 matching records` on the metadata line |
    | 5 rows selected, total 1032, default cap 1000 | no record-count line unless enabled | `Bulk Edit 5`, `Clear Selection`, plus `Add 995 more from 1032 matching records` on the metadata line |
    | User clicked `Select all 173 matching records` | `Showing 1-15 of 173 total records` | `Bulk Edit 173`, `Clear Selection` |
    | User later changes filter and only 50 rows display, but 173 remain selected globally | `Showing 1-15 of 50 matching records` | `Bulk Edit 173`, `Clear Selection` |

---

## 5. UX hints

??? info "Hints for UX refinements"

    | Requirement | Why it matters |
    |-------------|----------------|
    | `DATA_UPLOAD_MAX_NUMBER_FIELDS` | Set this above the PowerCRUD selection cap with enough room for all other submitted fields. Django rejects requests that exceed the field-count limit. |
    | `POWERCRUD_SETTINGS["BULK_MAX_SELECTED_RECORDS"]` | Caps persisted bulk selections at 1,000 records by default. Leave headroom for the rest of the form in Django's `DATA_UPLOAD_MAX_NUMBER_FIELDS`. |
    | Clear feedback | Bulk operations run immediately; add success/error messages or redirect logic in your view if needed. |
    | Template tweaks | Copy the bulk modal template with `pcrud_mktemplate` if you want to change layout or copy. |

---

## 6. Troubleshooting

- **Nothing happens when I click “Bulk edit”** – confirm `use_htmx`/`use_modal` are `True` and the HTMX script is loaded.
- **Validation errors but selections disappear** – confirm you did not override the bulk form template without preserving the hidden selection field.
- **Pagination loses checks** – ensure you are not overriding the list template in a way that removes the selection persistence script.

For a full list of settings (including every bulk_* option) see the [configuration reference](../reference/config_options.md).

## Next steps

Bulk editing is now running synchronously. Continue with [Bulk editing (async)](bulk_edit_async.md) to move long-running operations into the background.

### Selection and update rules

Bulk actions use the view's `get_queryset()` scope. List filters can change while selected records remain eligible. If any requested record is unavailable, PowerCRUD refuses the batch, removes the unavailable entries from the saved selection, and lets you review any remaining records before retrying. If any row permission or workflow rule refuses the operation, PowerCRUD refuses the batch and retains the selection so you can adjust it.

Foreign key and many-to-many values must come from the choices offered for that request. This applies to adding, removing, and replacing many-to-many relationships. A nullable foreign key can still be cleared.


## Guarded deletes

When you configure Task Coordinator, PowerCRUD checks the selected records and declared related records before deleting. This protection applies to single and bulk deletes on coordinated views, including synchronous requests. Declare the [protected relationships](../task-coordinator/settings.md#django-settings) your delete may follow.

Custom model `delete()` bodies do not run on the guarded path. For validation, place the check in `before_protected_delete()`. The sample Genre model uses this pattern:

```python
from django.core.exceptions import ValidationError


# Inside Genre
def before_protected_delete(self):
    if self.name == self.PROTECTED_SAMPLE_NAME:
        raise ValidationError(
            "Protected Sample Genre exists to demonstrate handled delete refusals."
        )
```

Call the same method from your custom `delete()` if you also use it outside the guarded path. The guarded path supports CASCADE, SET_NULL, PROTECT, RESTRICT, and DO_NOTHING. An unsupported or undeclared relationship can cause the delete to be refused before changes are made.

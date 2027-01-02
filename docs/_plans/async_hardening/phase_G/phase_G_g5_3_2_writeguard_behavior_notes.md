# G5.3.2 — Behavior before WriteGuard removal

## Status

Baseline `e0c2882f` on `async_hardening/phase_G5`. **Removal needs Michael’s decision.** A matching legacy setting still changes view and worker behavior in database mode. These findings come from source inspection. The proposed behavior describes deleting the legacy checks while keeping the existing database guards. No runtime tests were needed to establish the differences below.

## Setting and conflict-check comparison

The comparison assumes the coordinator alias is configured and the normal manager is selected. A matching policy maps the manager’s exact `conflict_model_prefix` to a non-null alias. An unset or empty policy returns early. A nonempty policy with a different prefix returns no alias after resolving the manager and reading its configuration. That last lookup can itself fail, including outside the exception handler in `_check_for_conflicts`. Removing the policy lookup also removes that extra failure path. [Policy lookup](../../../../src/powercrud/mixins/async_mixin.py#L145) · [Prefix mapping](../../../../packages/django-task-coordinator/src/task_coordinator/write_protection.py#L43)

| Scenario | Current with policy unset or nonmatching | Current with matching policy | Proposed with either setting |
| --- | --- | --- | --- |
| View conflict checking disabled, or bulk async disabled | View preflight is disabled | Policy forces view preflight on and bypasses the bulk-async enablement check | View flags control preflight |
| Lookup runs and the resource is free or held | Free proceeds. Held reports a conflict | Same | Same when the lookup runs |
| Manager or resource lookup raises inside the conflict-check handler | Logs and returns false | Logs and returns true, so the caller reports a conflict | Logs and returns false if the legacy result is removed without a replacement |
| No selected IDs | Returns false | Returns false after manager resolution | Returns false |

The proposed failure behavior above concerns the view preflight. The durable write guard still controls access to the write transaction. The two checks can produce different responses or fail at different points. [Conflict check](../../../../src/powercrud/mixins/async_mixin.py#L372) · [Durable POST guard](../../../../src/powercrud/mixins/async_mixin.py#L161)

## Request and worker paths

| Entry point | Current behavior and effect of the proposed removal |
| --- | --- |
| Edit form GET, inline row availability, and delete confirmation GET | The matching policy can force a lookup even with the view flag off. A held resource or lookup error can show a conflict or locked response today. After removal those checks follow the view flags. When checking remains enabled, a lookup error also stops producing the legacy conflict response. These GETs do not persist changes. |
| Form and inline POST before object load | The normal database wrapper either takes the durable guard and sets the writer alias, or sets the contention flag. The pre-load helper returns false for the former and true for the latter before consulting legacy policy. Keep those branches. Both handlers load the object and check permissions before rendering a contention response. Deleting the fallback changes direct or unwrapped calls with neither marker, where a matching policy can still check before loading and use the loaded PK if necessary. |
| Form POST after validation | `form_valid` can perform a second conflict check before relationship protection and persistence. With the matching policy, a lookup failure currently renders a conflict even within an acquired database write guard. Under direct removal that lookup would return false, or be skipped if the view flag is off, allowing the request to reach relationship protection and persistence. |
| Single delete POST | The normal wrapper handles contention, including the permission check, or delegates under the active writer guard without the legacy check. Keep both branches. For direct or unwrapped calls, the matching fallback can load a missing PK and choose the dedicated conflict response even for non-HTMX requests. Under direct removal the view flags and HTMX status control any surviving preflight response. |
| Bulk form display | A matching policy skips the bulk form’s ordinary conflict check. Removing this bypass makes the form report a held resource when view conflict checking is enabled. |
| Synchronous bulk update or delete | A matching policy refuses this path with a guarded-background-worker message. Direct removal allows it to reach the ordinary database-protected bulk path. The policy therefore affects whether users can choose synchronous execution even with the database configured. |
| Background bulk submission | The branch at `async_mixin.py:580` is unreachable after the earlier missing-alias return. The database submission path has a separate held-resource preflight gated by `get_conflict_checking_enabled`. For a held resource with view conflict checking off, a matching policy currently returns a conflict before enqueue or pending-access creation. Direct removal skips that preflight and moves the decision to durable launch. Keep the writer routing and immediate submission or transaction-commit callback boundaries. |
| q2 worker admission | The database launch puts the default null `guarded_alias` in the signed locator. With the setting unset or nonmatching, the worker policy is also null and the comparison permits the delivery to proceed. With a matching setting the live policy is non-null, and the worker rejects the mismatch before durable attempt admission. Deleting the comparison allows these otherwise valid deliveries to reach the database attempt path. The independent database bulk-worker validation still runs there. |

[Form entry points](../../../../src/powercrud/mixins/form_mixin.py#L899) · [Inline POST](../../../../src/powercrud/mixins/inline_editing_mixin.py#L57) · [Delete and submission](../../../../src/powercrud/mixins/async_mixin.py#L487) · [Bulk view policy](../../../../src/powercrud/mixins/bulk_mixin/view_mixin.py#L23) · [Worker admission](../../../../packages/django-task-coordinator/src/task_coordinator/q2.py#L252)

## Decision before commit 4

Michael needs to decide whether retiring the setting may also retire its observable effects in database mode, or which effects should carry forward through database-specific rules. The concrete choices concern forced preflight and failure responses, the synchronous bulk refusal, and admission of currently policy-mismatched jobs. The normal durable POST guards and database worker validation are required in either case.

After that decision, verify the chosen behavior against the affected form, inline, delete and submission paths, the real worker path and the existing database relationship and reservation coverage. Provide this comparison, the implementation diff and observed test results to the external reviewer.

# Bulk Update Persistence

Coordinator-backed background bulk updates use PowerCRUD’s built-in persistence. The coordinator refuses a configured custom persistence backend at launch and worker admission so writes stay inside the verified transaction boundary.

## Try the synchronous Books example

Open `/sample/sync-book/` in the running sample app as **sample-manager**. Select **Bulk Validation Sample Book** and try to set **Bestseller** to true. The form displays the validation error and keeps the original value.

The example uses three parts.

- `SyncBookCRUDView` disables background bulk operations and calls `BookBulkUpdateBackend` from its synchronous `persist_bulk_update(...)` hook.
- `BookBulkUpdateBackend` forwards the request to `BookBulkUpdateService`.
- `BookBulkUpdateService` applies the demo rule before calling the view’s built-in writer. The view supplies that writer so successful updates use the coordinator’s synchronous write protection when configured.

In 0.9.18, background updates could pass a custom backend to the worker. When upgrading to coordinator-backed background updates, remove `bulk_update_persistence_backend_path` from those views. Use a synchronous view for custom persistence. If a synchronous view participates in database coordination, its writes must cooperate with the coordinator’s write guard.

See the [Hooks reference](../../reference/hooks.md) and the [Books sample reference](../../reference/sample_app.md) for the relevant hooks and sample configuration.

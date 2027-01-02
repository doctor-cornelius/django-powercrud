# Bulk Update Persistence

Use PowerCRUD's built-in saving for background bulk updates. If you need to run your own validation or saving logic for a bulk update, use a separate synchronous view.

## Try the synchronous Books example

Open `/sample/sync-book/`, select **Bulk Validation Sample Book**, and try to set **Bestseller** to true. The form displays the validation reason and leaves the saved value unchanged.

The view calls its validation service before delegating the actual write to PowerCRUD. See [Synchronous Persistence Hooks](./persistence_hooks_sync.md) to adapt that pattern and [Bulk Editing (Async)](../bulk_edit_async.md) for the background setup.

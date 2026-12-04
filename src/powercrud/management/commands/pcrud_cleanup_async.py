import json
from django.core.exceptions import ImproperlyConfigured
from django.core.management import CommandError
from django.core.management.base import BaseCommand

from powercrud.async_manager import AsyncConfigurationError, AsyncManager


class Command(BaseCommand):
    help = "Cleanup stale PowerCRUD async artifacts (conflicts, progress, dashboard records)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--json",
            action="store_true",
            help="Output cleanup summary as JSON instead of human-readable text.",
        )
        parser.add_argument("--force-task", help="Force cleanup one task by its task key.")
        parser.add_argument("--reason", help="Required explanation for force cleanup.")
        parser.add_argument("--release-despite-unknown-effects", action="store_true")
        parser.add_argument("--actor", help="Operator identity for an audited release.")

    def handle(self, *args, **options):
        try:
            manager = AsyncManager()
        except (AsyncConfigurationError, ImproperlyConfigured) as exc:
            raise CommandError(f"Async cleanup is unavailable: {exc}") from exc
        task_key = options.get("force_task")
        reason = options.get("reason")
        if task_key is not None and (not isinstance(task_key, str) or not task_key.strip()):
            raise CommandError("--force-task requires a nonblank task key.")
        if task_key and (not isinstance(reason, str) or not reason.strip()):
            raise CommandError("--reason is required with --force-task.")
        if reason and not task_key:
            raise CommandError("--reason can only be used with --force-task.")
        override = options.get("release_despite_unknown_effects")
        actor = options.get("actor")
        if override and (not task_key or not actor or not actor.strip()):
            raise CommandError("An audited release requires --force-task, --reason and --actor.")
        if actor and not override:
            raise CommandError("--actor can only be used with --release-despite-unknown-effects.")
        if task_key:
            try:
                if override:
                    result = manager.force_cleanup_task(
                        task_key, reason=reason, release_despite_unknown_effects=True, actor=actor,
                    )
                else:
                    result = manager.force_cleanup_task(task_key, reason=reason)
            except Exception as exc:
                result = {"status": "failed", "reason": str(exc)}
            summary = {
                "active_tasks": 1,
                "cleaned": {task_key: result} if result.get("status") in {"cleaned", "resumed", "already_cleaned"} else {},
                "skipped": {},
                "uncertain": {task_key: result.get("reason")} if result.get("status") == "uncertain" else {},
                "failed": {task_key: result.get("reason")} if result.get("status") == "failed" else {},
            }
        else:
            summary = manager.cleanup_completed_tasks()

        if options.get("json"):
            self.stdout.write(json.dumps(summary, indent=2, sort_keys=True))
            return

        cleaned = summary.get("cleaned", {})
        skipped = summary.get("skipped", {})
        uncertain = summary.get("uncertain", {})
        failed = summary.get("failed", {})

        self.stdout.write(self.style.MIGRATE_HEADING("PowerCRUD Async Cleanup Summary"))
        self.stdout.write(f"Active tasks inspected: {summary.get('active_tasks', 0)}")
        self.stdout.write("")

        if not cleaned:
            self.stdout.write(self.style.SUCCESS("No tasks were cleaned."))
        else:
            self.stdout.write(self.style.SUCCESS(f"Cleaned {len(cleaned)} task(s):"))
            for task_name, details in cleaned.items():
                reason = details.get("reason", "unknown")
                outcome = details.get("status", "cleaned")
                conflicts = details.get("conflict_lock_keys", 0)
                progress = details.get("progress_entries", 0)
                dashboard = details.get("dashboard_records", 0)
                self.stdout.write(
                    f"  - {task_name} [{outcome}] ({reason}) "
                    f"[locks={conflicts}, progress={progress}, dashboard={dashboard}]"
                )
                if details.get("execution_unknown"):
                    self.stdout.write("    Execution may still be running; review possible application effects.")

        if skipped:
            self.stdout.write("")
            self.stdout.write(
                self.style.WARNING(f"Skipped {len(skipped)} active task(s):")
            )
            for task_name, reason in skipped.items():
                self.stdout.write(f"  - {task_name}: {reason}")
        for label, entries in (("Uncertain", uncertain), ("Failed", failed)):
            if entries:
                self.stdout.write("")
                self.stdout.write(self.style.WARNING(f"{label} tasks: {len(entries)}"))
                for task_name, detail in entries.items():
                    self.stdout.write(f"  - {task_name}: {detail}")

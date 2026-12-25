from django.db import models
from django.utils import timezone

from django.core.exceptions import ValidationError

import time
from powercrud.logging import get_logger
from powercrud.async_context import (
    get_current_task,
    skip_nested_async,
    register_descendant_conflicts,
)
from powercrud.async_manager import AsyncManager

log = get_logger(__name__)


class Author(models.Model):
    class Meta:
        verbose_name = "The Author Person"

    name = models.CharField(max_length=200)
    bio = models.TextField(blank=True)
    birth_date = models.DateField(null=True, blank=True)
    an_integer_with_long_heading_text = models.IntegerField(default=0)
    genres = models.ManyToManyField("Genre", related_name="authors", blank=True)

    def save(self, *args, **kwargs):
        """Slow sample background saves enough to try cooperative stop."""
        context = get_current_task()
        if context and context.lease is not None:
            time.sleep(0.1)
        return super().save(*args, **kwargs)

    @property
    def has_bio(self):
        return bool(self.bio)

    @property
    def property_birth_date(self):
        return self.birth_date

    def __str__(self):
        return self.name


class Profile(models.Model):
    """Just for testing logic for OneToOneFields"""

    class Status(models.TextChoices):
        ACTIVE = "Active", "Active"
        REVIEW = "Review", "Review"
        PAUSED = "Paused", "Paused"

    class PriorityBand(models.TextChoices):
        LOW = "Low", "Low"
        MEDIUM = "Medium", "Medium"
        HIGH = "High", "High"

    author = models.OneToOneField(
        Author, on_delete=models.CASCADE, related_name="profile"
    )
    nickname = models.CharField(max_length=100)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    priority_band = models.CharField(
        max_length=16,
        choices=PriorityBand.choices,
        default=PriorityBand.MEDIUM,
    )
    favorite_genre = models.ForeignKey(
        "Genre", on_delete=models.SET_NULL, null=True, blank=True
    )

    def __str__(self):
        return f"{self.nickname} ({self.author.name})"


class Genre(models.Model):
    PROTECTED_SAMPLE_NAME = "Protected Sample Genre"
    GUARDED_SAMPLE_NAME = "Guarded Sample Genre"

    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    numeric_string = models.CharField(max_length=4, blank=True)

    def clean(self):
        """Validate the sample genre fields."""
        if self.numeric_string and not self.numeric_string.isnumeric():
            raise ValidationError("Numeric string must be numeric")

    def before_protected_delete(self):
        """Refuse deletion for the protected demo row used by the sample app."""
        if self.name == self.PROTECTED_SAMPLE_NAME:
            raise ValidationError(
                "Protected Sample Genre exists to demonstrate handled delete refusals."
            )

    def delete(self, *args, **kwargs):
        """Apply the same refusal to a direct sample deletion."""
        self.before_protected_delete()
        return super().delete(*args, **kwargs)

    def __str__(self):
        """Return the human-readable genre label."""
        return self.name


class Book(models.Model):
    GUARDED_SAMPLE_TITLE = "Guarded Sample Book"
    BULK_VALIDATION_SAMPLE_TITLE = "Bulk Validation Sample Book"

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["title", "author"], name="unique_title_author"
            )
        ]

    title = models.CharField(max_length=200)
    author = models.ForeignKey(Author, on_delete=models.CASCADE, related_name="books")
    genres = models.ManyToManyField(Genre, related_name="books")
    published_date = models.DateField()
    bestseller = models.BooleanField(
        default=False,
        help_text="Is this book a bestseller?",
    )
    isbn = models.CharField(max_length=17, unique=True)
    pages = models.IntegerField()
    description = models.TextField(blank=True)
    uneditable_field = models.CharField(
        max_length=200, blank=True, null=True, editable=False
    )

    @property
    def isbn_empty(self):
        return not self.isbn

    @property
    def description_empty(self):
        """Return whether the sample book currently has no description text."""
        return not bool((self.description or "").strip())

    @property
    def there_are_so_many_pages_this_header_surely_will_wrap(self):
        return self.pages > 10

    @property
    def a_really_long_property_header_for_title(self):
        return self.title

    a_really_long_property_header_for_title.fget.short_description = "Really Long Title"
    description_empty.fget.short_description = "Description Empty"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def clean(self):
        super().clean()

        if not self.uneditable_field:
            self.uneditable_field = "This field is uneditable"

    def save(self, *args, **kwargs):

        context = get_current_task()
        in_parent_async = bool(context) and skip_nested_async()

        if in_parent_async:
            log.debug(
                "Book %s running inside parent async task", self.pk or "<unsaved>"
            )
        else:
            log.debug("Book %s running without async context", self.pk or "<unsaved>")

        self.clean()
        response = super().save(*args, **kwargs)

        if in_parent_async and context:
            descendant_ids = list(self.genres.values_list("id", flat=True))
            if descendant_ids:
                register_descendant_conflicts("sample.Genre", descendant_ids)

            # Keep the artificial delay and child messages in the standalone
            # demo. The coordinated bulk writer owns the job's row counter.
            if context.database_write is None:
                manager = context.manager if context.manager is not None else AsyncManager()
                total = len(descendant_ids) if descendant_ids else 5
                for idx in range(1, total + 1):
                    time.sleep(0.2)
                    manager.update_progress(
                        context.task_name,
                        f"Saving book {self.pk}: processed child {idx}/{total}",
                    )
        else:
            # Preserve the original artificial delay for synchronous saves.
            time.sleep(0)

        return response

    def before_protected_delete(self):
        """insert a delay for testing async processing"""
        log.debug(f"Delete book: {self.title}: about to start sleep")
        time.sleep(2)
        log.debug(f"Delete book: {self.title}: completed operation")

    def delete(self, *args, **kwargs):
        """Apply the sample delay to a direct deletion."""
        self.before_protected_delete()
        return super().delete(*args, **kwargs)

    def __str__(self):
        return self.title


class AsyncTaskRecord(models.Model):
    class STATUS(models.TextChoices):
        PENDING = "pending", "Pending"
        IN_PROGRESS = "in_progress", "In progress"
        SUCCESS = "success", "Success"
        FAILED = "failed", "Failed"
        STOPPED = "stopped", "Stopped"
        UNKNOWN = "unknown", "Unknown"

    task_name = models.CharField(max_length=64, unique=True)
    display_title = models.TextField(blank=True)
    status = models.CharField(
        max_length=32, choices=STATUS.choices, default=STATUS.PENDING
    )
    message = models.TextField(blank=True)
    progress_payload = models.TextField(blank=True)
    user_label = models.CharField(max_length=255, blank=True)
    affected_objects = models.TextField(blank=True)
    task_kwargs = models.JSONField(blank=True, null=True)
    task_args = models.JSONField(blank=True, null=True)
    result_payload = models.TextField(blank=True)
    cleaned_up = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(blank=True, null=True)
    failed_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status"]),
            models.Index(fields=["-created_at"]),
        ]

    def __str__(self):
        return f"{self.task_name} ({self.status})"

    @property
    def job_title(self):
        """Return the title or a short reference for an older task."""
        return self.display_title or f"Job #{self.pk}"

    @property
    def finished_at(self):
        """Return the finish time for success or failure."""
        return self.completed_at or self.failed_at

    def mark_completed(self, timestamp=None):
        self.status = self.STATUS.SUCCESS
        self.completed_at = timestamp or timezone.now()

    def mark_failed(self, message, timestamp=None):
        self.status = self.STATUS.FAILED
        self.message = message
        self.failed_at = timestamp or timezone.now()

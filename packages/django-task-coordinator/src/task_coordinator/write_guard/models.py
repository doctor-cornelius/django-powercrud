"""Persist the owner of each protected write resource."""

from django.db import models


class WriteGuard(models.Model):
    """A database row that serializes protected writes and ownership changes."""

    resource = models.CharField(max_length=64, primary_key=True)
    attempt = models.CharField(max_length=32)

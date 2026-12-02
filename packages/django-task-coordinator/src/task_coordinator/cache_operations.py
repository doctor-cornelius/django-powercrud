"""Conditional mutations for coordinator-owned cache records."""

import base64
import hashlib
import os
import pickle
from contextlib import contextmanager
from datetime import datetime
from uuid import uuid4

from django.core.cache.backends.db import DatabaseCache
from django.core.cache.backends.filebased import FileBasedCache
from django.core.cache.backends.redis import RedisCache
from django.db import IntegrityError, connections, router
from django.utils import timezone

from .exceptions import AsyncConfigurationError


class CacheContention(RuntimeError):
    """The shared record could not be changed within the contention budget."""


class ConditionalCache:
    """Read and replace records using a revision that cannot be reused."""

    def __init__(self, cache):
        """Bind the selected Django cache instance."""
        self.cache = cache
        if not (
            isinstance(cache, (DatabaseCache, FileBasedCache, RedisCache))
            or self._django_redis()
        ):
            raise AsyncConfigurationError("The coordination cache has no supported conditional operations.")

    def _django_redis(self):
        """Recognize django-redis without importing an optional dependency."""
        return any(
            cls.__module__ == "django_redis.cache" and cls.__name__ == "RedisCache"
            for cls in type(self.cache).__mro__
        )

    def _redis(self, key):
        """Resolve the authoritative Redis connection and namespaced key."""
        cache = self.cache
        if self._django_redis():
            return cache.client.get_client(write=True), str(cache.client.make_key(key))
        key = cache.make_and_validate_key(key)
        return cache._cache.get_client(key, write=True), key

    @contextmanager
    def _file_lock(self, key):
        """Serialize file-cache baseline tests across local processes."""
        import fcntl

        cache = self.cache
        cache._createdir()
        digest = hashlib.sha256(cache.make_key(key).encode()).hexdigest()
        directory = os.path.join(cache._dir, "coordinator")
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, digest[:2]), "a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    @contextmanager
    def _database(self, key):
        """Bind the cache table on its routed write connection."""
        cache = self.cache
        alias = router.db_for_write(cache.cache_model_class)
        connection = connections[alias]
        separate = not connection.get_autocommit()
        if separate:
            connection = connection.copy()
        try:
            yield connection, connection.ops.quote_name(cache._table), cache.make_and_validate_key(key)
        finally:
            if separate:
                connection.close()

    def _read(self, key):
        """Return the decoded record and the backend compare token."""
        cache = self.cache
        if isinstance(cache, DatabaseCache):
            with self._database(key) as (connection, table, key), connection.cursor() as cursor:
                cursor.execute(f"SELECT value FROM {table} WHERE cache_key = %s", [key])
                row = cursor.fetchone()
            if row is None:
                return None, None
            raw = connection.ops.process_clob(row[0])
            return pickle.loads(base64.b64decode(raw)), raw
        if isinstance(cache, FileBasedCache):
            record = cache.get(key)
            return record, record
        client, key = self._redis(key)
        raw = client.get(key)
        return (pickle.loads(raw), raw) if raw is not None else (None, None)

    def _replace(self, key, expected, record):
        """Commit only if the read revision is still current."""
        cache = self.cache
        if isinstance(cache, DatabaseCache):
            raw = base64.b64encode(pickle.dumps(record)).decode("ascii")
            with self._database(key) as (connection, table, key), connection.cursor() as cursor:
                if expected is not None:
                    compare = "value = %s"
                    if connection.vendor == "oracle":
                        compare = "DBMS_LOB.COMPARE(value, TO_CLOB(%s)) = 0"
                    if record[1] is None:
                        cursor.execute(f"DELETE FROM {table} WHERE cache_key = %s AND {compare}", [key, expected])
                    else:
                        cursor.execute(
                            f"UPDATE {table} SET value = %s WHERE cache_key = %s AND {compare}",
                            [raw, key, expected],
                        )
                    return cursor.rowcount == 1
                try:
                    now = timezone.now()
                    expires = datetime.max.replace(tzinfo=now.tzinfo, microsecond=0)
                    cursor.execute(
                        f"INSERT INTO {table} (cache_key, value, expires) VALUES (%s, %s, %s)",
                        [key, raw, connection.ops.adapt_datetimefield_value(expires)],
                    )
                except IntegrityError:
                    return False
            return True
        if isinstance(cache, FileBasedCache):
            with self._file_lock(key):
                if cache.get(key) != expected:
                    return False
                if record[1] is None:
                    return cache.delete(key)
                cache.set(key, record, timeout=None)
                return cache.get(key) == record
        client, key = self._redis(key)
        return bool(client.eval(
            """
            local current = redis.call('GET', KEYS[1])
            if (ARGV[1] == 'new' and not current)
              or (ARGV[1] == 'replace' and current == ARGV[2]) then
                if ARGV[4] == 'delete' then
                    redis.call('DEL', KEYS[1])
                else
                    redis.call('SET', KEYS[1], ARGV[3])
                end
                return 1
            end
            return 0
            """,
            1, key, "new" if expected is None else "replace", expected or b"",
            pickle.dumps(record), "delete" if record[1] is None else "keep",
        ))

    def get(self, key):
        """Read from the same authority used for writes."""
        record, _ = self._read(key)
        return None if record is None else record[1]

    def change(self, key, transform):
        """Apply a pure transformation, retrying if another writer wins."""
        for _ in range(64):
            record, revision = self._read(key)
            old = None if record is None else record[1]
            new, result = transform(old)
            if new == old or self._replace(key, revision, (uuid4().hex, new)):
                return result
        raise CacheContention(f"Concurrent updates prevented a change to {key!r}.")

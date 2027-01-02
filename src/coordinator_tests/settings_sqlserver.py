"""Standalone coordinator settings for the manual SQL Server run."""

from .settings import *

from tests.settings_sqlserver import DATABASES as SQLSERVER_DATABASES

DATABASES = SQLSERVER_DATABASES

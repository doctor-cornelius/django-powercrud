"""Settings for the disposable manual SQL Server acceptance suite."""

import os

from .settings import *


DATABASES = {
    "default": {
        "ENGINE": "mssql",
        "NAME": "master",
        "TEST": {"NAME": "powercrud_acceptance"},
        "HOST": "sqlserver",
        "PORT": "1433",
        "USER": "sa",
        "PASSWORD": os.environ["POWERCRUD_SQLSERVER_PASSWORD"],
        "OPTIONS": {
            "driver": "ODBC Driver 18 for SQL Server",
            "extra_params": "TrustServerCertificate=yes",
            "isolation_level": "READ COMMITTED",
        },
    },
}

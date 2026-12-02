from django.apps import apps
from django.urls import include, path

from powercrud._async_dependency import coordinator_available

app_name = "powercrud"  # Default namespace

urlpatterns = []

if coordinator_available and apps.is_installed("django_q"):
    from .async_manager import AsyncManager

    urlpatterns.append(AsyncManager.get_url(name="async_progress"))

if apps.is_installed("powercrud.contrib.favourites"):
    urlpatterns.append(
        path(
            "favourites/",
            include("powercrud.contrib.favourites.urls"),
        )
    )

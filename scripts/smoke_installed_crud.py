"""Exercise native PowerCRUD screens from an installed wheel."""

import sys
from importlib.util import find_spec
from pathlib import Path

import django
from django.conf import settings


def main(pack: str, checkout: Path) -> None:
    """Run one isolated Django and template pack combination."""
    apps = [
        "django.contrib.contenttypes",
        "django.contrib.staticfiles",
        "powercrud",
        "neapolitan",
        "django_htmx",
    ]
    if django.VERSION < (6, 0):
        apps.append("template_partials")
    selector = "daisyui"
    if pack == "bootstrap5":
        apps.append("powercrud.contrib.bootstrap5")
        selector = "powercrud.contrib.bootstrap5:template_pack"
    settings.configure(
        SECRET_KEY="installed-crud-smoke",
        ALLOWED_HOSTS=["testserver"],
        INSTALLED_APPS=apps,
        MIDDLEWARE=[
            "django.contrib.sessions.middleware.SessionMiddleware",
            "django_htmx.middleware.HtmxMiddleware",
        ],
        SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies",
        ROOT_URLCONF=__name__,
        STATIC_URL="/static/",
        DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
        TEMPLATES=[{
            "BACKEND": "django.template.backends.django.DjangoTemplates",
            "OPTIONS": {
                "context_processors": ["django.template.context_processors.request"],
                "loaders": [
                    ("django.template.loaders.locmem.Loader", {
                        "smoke_base.html": "{% block content %}{% endblock %}",
                    }),
                    "django.template.loaders.app_directories.Loader",
                ],
            },
        }],
        POWERCRUD_SETTINGS={"POWERCRUD_TEMPLATE_PACK": selector},
    )
    if django.VERSION < (6, 0):
        options = settings.TEMPLATES[0]["OPTIONS"]
        options["loaders"] = [("template_partials.loader.Loader", options["loaders"])]
    django.setup()

    import powercrud
    from django.db import connection, models
    from django.test import Client
    from django.urls import reverse
    from neapolitan.views import CRUDView, Role
    from powercrud.mixins import PowerCRUDMixin
    from powercrud.template_packs import get_selected_template_pack

    assert not Path(powercrud.__file__).resolve().is_relative_to(checkout), (
        "Import PowerCRUD from the installed wheel"
    )
    assert find_spec("crispy_forms") is None and find_spec("django_q") is None, (
        "The wheel smoke environment must omit Crispy Forms and django-q2"
    )

    assert get_selected_template_pack().identity == pack, f"Expected the {pack} template pack"

    class Project(models.Model):
        """Small model shared by all installed-wheel checks."""

        name = models.CharField(max_length=100)

        class Meta:
            app_label = "powercrud"

        def __str__(self):
            """Show the record name in the deletion confirmation."""
            return self.name

    class ProjectView(PowerCRUDMixin, CRUDView):
        """Serve the built-in CRUD surfaces with native widgets."""

        model = Project
        url_base = "projects"
        base_template_path = "smoke_base.html"
        fields = ["name"]
        form_fields = ["name"]
        use_htmx = True
        use_modal = True
        use_crispy = False
        bulk_fields = ["name"]
        inline_edit_fields = ["name"]

    globals()["urlpatterns"] = ProjectView.get_urls()
    with connection.schema_editor() as schema:
        schema.create_model(Project)
    project = Project.objects.create(name="Wheel smoke project")
    client = Client()

    def check_form(label, url, expected, **kwargs):
        """Check that the route renders the intended surface."""
        print(f"Checking {label}", flush=True)
        response = client.get(url, **kwargs)
        assert response.status_code == 200 and expected in response.content, (
            f"{label} returned HTTP {response.status_code} without {expected!r}"
        )

    def role_url(role, **kwargs):
        """Reverse the standard route by role."""
        return reverse(f"projects-{role.url_name_component}", kwargs=kwargs)

    check_form("populated list", role_url(Role.LIST), b"Wheel smoke project")
    check_form("create form", role_url(Role.CREATE), b'name="name"')
    check_form("edit form", role_url(Role.UPDATE, pk=project.pk), b'name="name"')
    check_form("delete confirmation", role_url(Role.DELETE, pk=project.pk), b"Wheel smoke project")
    htmx = {"HX-Request": "true"}
    check_form(
        "bulk form", reverse("projects-bulk-edit"), b"bulk-edit-form",
        data={"selected_ids[]": [project.pk]}, headers=htmx,
    )
    inline_url = reverse("projects-inline-row", kwargs={"pk": project.pk})
    check_form("inline edit", inline_url, b'name="name"', headers=htmx)
    response = client.post(inline_url, {"name": "Saved inline"}, headers=htmx)
    assert response.status_code == 204, f"Inline save returned HTTP {response.status_code}"
    project.refresh_from_db()
    assert project.name == "Saved inline", "Inline save must persist the new value"
    print(f"PASS Django {django.get_version()} / {pack}")


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]).resolve())

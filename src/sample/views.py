import json

from django.contrib.auth import get_user_model, login, logout
from django.db.models import BooleanField, Case, CharField, Value, When
from django.db.models.functions import Cast, Coalesce, Concat, NullIf
from django.http import HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import render, get_object_or_404, redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from neapolitan.views import CRUDView
from powercrud.mixins.async_crud_mixin import PowerCRUDAsyncMixin
from powercrud.conf import get_powercrud_setting
from powercrud.actions import PowerAction, PowerButton
from powercrud.powerfields import PowerField, PowerOverride

from . import filters, forms, models
from .services import BookBulkUpdateService


OPEN_BOOK_ICON_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' fill='none' viewBox='0 0 24 24' "
    "stroke-width='1.5' stroke='currentColor'>"
    "<path stroke-linecap='round' stroke-linejoin='round' "
    "d='M12 6.042A8.967 8.967 0 0 0 6 3.75c-1.105 0-2.16.2-3.133.57A1.5 1.5 0 0 0 1.875 5.72v12.56a1.5 1.5 0 0 0 2.01 1.405A8.97 8.97 0 0 1 6 19.5c2.2 0 4.217.79 5.78 2.1m.22-15.558A8.967 8.967 0 0 1 18 3.75c1.105 0 2.16.2 3.133.57a1.5 1.5 0 0 1 .992 1.4v12.56a1.5 1.5 0 0 1-2.01 1.405A8.97 8.97 0 0 0 18 19.5a8.967 8.967 0 0 0-6 2.1m0-15.558v15.558'/>"
    "</svg>"
)
NORMAL_EDIT_ICON_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' fill='none' viewBox='0 0 24 24' "
    "stroke-width='1.5' stroke='currentColor'>"
    "<path stroke-linecap='round' stroke-linejoin='round' "
    "d='m16.862 4.487 1.688-1.688a1.875 1.875 0 1 1 2.652 2.652L10.582 16.07a4.5 4.5 0 0 1-1.897 1.13l-3.164.949.949-3.164a4.5 4.5 0 0 1 1.13-1.897l9.262-9.262Z'/>"
    "<path stroke-linecap='round' stroke-linejoin='round' d='M19.5 7.125 16.875 4.5'/>"
    "</svg>"
)
VIEW_PROGRESS_ICON_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' fill='none' viewBox='0 0 24 24' "
    "stroke-width='1.5' stroke='currentColor'>"
    "<path stroke-linecap='round' stroke-linejoin='round' "
    "d='M3.75 3v18m0-4.5h16.5M7.5 16.5v-4.875a.375.375 0 0 1 .375-.375h2.25a.375.375 0 0 1 .375.375V16.5m0 0V9.375A.375.375 0 0 1 10.875 9h2.25a.375.375 0 0 1 .375.375V16.5m0 0v-2.625a.375.375 0 0 1 .375-.375h2.25a.375.375 0 0 1 .375.375V16.5'/>"
    "</svg>"
)


SAMPLE_DEMO_USERS = {
    "viewer": {
        "username": "sample-viewer",
        "email": "sample-viewer@example.com",
        "is_staff": False,
    },
    "manager": {
        "username": "sample-manager",
        "email": "sample-manager@example.com",
        "is_staff": True,
    },
}


class SampleCRUDMixin(PowerCRUDAsyncMixin, CRUDView):
    """Base mixin to ensure sample views use the dashboard-aware manager."""

    async_manager_class_path = "sample.async_manager.SampleAsyncManager"


def home(request):
    """Render the sample home page."""
    template_name = (
        f"sample/{get_powercrud_setting('POWERCRUD_CSS_FRAMEWORK')}/index.html"
    )
    context = {"header_title": "Home"}
    if request.htmx:
        return render(request, f"{template_name}#content", context)
    return render(request, template_name, context)


def _sample_next_url(request):
    """Return a safe local redirect target for sample auth actions."""
    fallback = reverse("sample:bigbook-list")
    next_url = request.POST.get("next") or request.GET.get("next") or fallback
    if url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return next_url
    return fallback


def sample_demo_login(request, role):
    """Log in as one of the sample demo users without a password form."""
    if request.method != "POST":
        return HttpResponseBadRequest("Sample demo login requires POST.")

    demo_user = SAMPLE_DEMO_USERS.get(role)
    if demo_user is None:
        return HttpResponseBadRequest("Unknown sample demo role.")

    user_model = get_user_model()
    user, _created = user_model.objects.get_or_create(
        username=demo_user["username"],
        defaults={"email": demo_user["email"]},
    )
    changed = False
    for field_name in ("email", "is_staff"):
        value = demo_user[field_name]
        if getattr(user, field_name) != value:
            setattr(user, field_name, value)
            changed = True
    if changed:
        user.save(update_fields=["email", "is_staff"])

    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    return redirect(_sample_next_url(request))


def sample_demo_logout(request):
    """Log out the current sample demo user."""
    if request.method != "POST":
        return HttpResponseBadRequest("Sample demo logout requires POST.")
    logout(request)
    return redirect(_sample_next_url(request))


def sample_user_can_preview_descriptions(user):
    """Return whether the sample user can open description preview actions."""
    return bool(
        user
        and user.is_authenticated
        and (
            user.is_staff
            or user.get_username() == SAMPLE_DEMO_USERS["manager"]["username"]
        )
    )


def sample_user_can_use_selected_summaries(user):
    """Return whether the sample user can open selected-summary toolbar actions."""
    return bool(
        user
        and user.is_authenticated
        and (
            user.is_staff
            or user.get_username() == SAMPLE_DEMO_USERS["manager"]["username"]
        )
    )


def sample_user_can_manage_books(user):
    """Return whether the sample user can use built-in book mutation actions."""
    return sample_user_can_use_selected_summaries(user)


class BookCRUDView(SampleCRUDMixin):
    """Full-featured sample CRUD view for the Book model."""

    model = models.Book
    view_title = "My List of Books"
    view_instructions = "Browse and manage the sample book catalogue."
    view_help = {
        "summary": "About the Books demo",
        "details": (
            "This is the sample app's main, full-featured Books screen. The source code "
            "configures it with the traditional PowerCRUD class attributes."
            "\n\n"
            "Open Filters to add or remove search fields, open Cols to choose visible "
            "columns, and use the heart button to save the current list setup. Select "
            "one or more rows to try the selection summary and bulk-edit controls. "
            "Selecting at least two rows causes a bulk update to run as a background job, "
            "which also creates a record on the Async page."
            "\n\n"
            "On a wider screen, the standard View, Edit, and Delete icons stay visible at "
            "the right of each row. The adjacent three-dot menu contains the additional "
            "Normal Edit and Description Preview actions. Scroll the table horizontally "
            "to see that these controls remain pinned to the right edge."
            "\n\n"
            "Use the account menu at the top to switch between sample-viewer and "
            "sample-manager. The viewer cannot see manager-only create, edit, delete, or "
            "custom actions. To see a row-level edit guard, create or use a book titled "
            "exactly 'Guarded Sample Book'; its Edit and inline-edit controls are disabled "
            "and explain why when hovered or focused."
        ),
        "color": "info",
    }
    namespace = "sample"
    base_template_path = "sample/base.html"
    use_htmx = True
    use_modal = True
    list_toolbar_width_policy = "container"
    list_toolbar_alignment = "adjacent"
    # use_crispy = False

    # standard neapolitan setting; this demonstrates how to override the default url_base (ie model name)
    # useful if you want multiple CRUDViews for the same model
    url_base = "bigbook"
    page_size_options = [5, 10, 25, 50]
    page_size_all_enabled = False

    # use_crispy = False

    # fields = ["author","title","published_date",]
    fields = "__all__"
    exclude = ["description"]
    properties = "__all__"
    list_options_enabled = True
    column_width_policy = "semantic"
    default_list_fields = [
        "title",
        "author",
        "published_date",
        "pages",
        "bestseller",
        "isbn",
        "genres",
        "isbn_empty",
        "a_really_long_property_header_for_title",
    ]
    column_help_text = {
        "title": "The book title shown throughout the app.",
        "pages": "Demo link: opens this book detail in the current page.",
        "isbn": "Demo link: opens an external ISBN reference in a new tab or window.",
        "isbn_empty": "Shows whether this row currently has an ISBN value.",
        "description_empty": "Shows whether this row currently has description text.",
        "a_really_long_property_header_for_title": (
            "Demo link: opens the related author detail in a larger PowerCRUD modal."
        ),
    }
    list_cell_tooltip_fields = {
        "title": "get_title_tooltip",
        "pages": {"hook": "get_pages_tooltip", "mode": "lazy"},
        "isbn_empty": "get_isbn_empty_tooltip",
    }
    list_cell_link_default_open_in = "modal"
    link_fields = {
        "a_really_long_property_header_for_title": {
            "view_name": "sample:author-detail",
            "pk_attr": "author_id",
            "modal_presentation": {"size": "extra_wide"},
        },
        "pages": {
            "view_name": "sample:bigbook-detail",
            "open_in": "current",
        },
        "isbn": {
            "url": "https://www.isbn-international.org/content/what-isbn",
            "open_in": "new",
        },
    }
    detail_fields = "__all__"
    detail_properties = "__all__"

    bulk_fields = [
        "title",
        "published_date",
        "bestseller",
        "pages",
        "author",
        "genres",
    ]
    bulk_delete = True
    bulk_async = True
    bulk_min_async_records = 2
    bulk_update_persistence_backend_path = "sample.backends.BookBulkUpdateBackend"

    form_display_fields = ["uneditable_field"]
    form_disabled_fields = ["isbn"]
    form_class = forms.BookForm
    field_queryset_dependencies = {
        "genres": {
            "depends_on": ["author"],
            "filter_by": {"authors": "author"},
            "order_by": "name",
            "empty_behavior": "all",
        }
    }

    # filterset_class = filters.BookFilterSet
    filterset_fields = [
        "author",
        "title",
        "published_date",
        "isbn",
        "pages",
        "description",
        "genres",
        "bestseller",
    ]
    default_filterset_fields = [
        "author",
        "title",
        "published_date",
        "bestseller",
    ]
    filter_favourites_enabled = True
    # Define how filter dropdown options should be sorted
    dropdown_sort_options = {
        "author": "name",  # Sort authors by name field in all dropdowns
        "unknown_model": "zebra_face",
    }
    m2m_filter_and_logic = False  # Use AND logic for M2M filters

    # filter_queryset_options = {
    #     'author': {
    #         # 'name': 'Nancy Wilson',
    #         # 'name__in': ['Nancy Wilson', 'Thomas Adams', ],
    #         'name__icontains': 'Nancy',
    #     },
    # }

    table_pixel_height_other_page_elements = 100
    table_max_height = 100
    table_header_min_wrap_width = "15"  # characters
    table_max_col_width = "25"  # characters

    table_classes = "table-zebra table-sm"
    # action_button_classes = 'btn-sm min-h-0 h-6 leading-6'
    action_button_classes = "btn-xs"
    extra_button_classes = "btn-sm"
    extra_buttons_mode = "dropdown"
    extra_actions_mode = "dropdown"
    row_actions_column_position = "end"
    row_actions_column_sticky = True
    extra_actions_dropdown_open_upward_bottom_rows = 5

    inline_edit_always_visible = True  # default is True

    inline_preserve_required_fields = True  # toggle for testing
    inline_edit_fields = [
        "title",
        "author",
        "genres",
        "published_date",
        "bestseller",
        # "pages",
        "description",
    ]

    # Example of overrides of get_queryset and get_filter_queryset_for_field
    # def get_queryset(self):
    #     qs = super().get_queryset()
    #     qs = qs.filter(author__id=20)
    #     return qs.select_related('author')

    # def get_filter_queryset_for_field(self, field_name, model_field):
    #     """Override to restrict the available options if the field is author.
    #     """
    #     qs = super().get_filter_queryset_for_field(field_name, model_field)
    #     print(field_name)
    #     if field_name == 'author':
    #         qs = qs.filter(id=20)
    #     return qs

    extra_buttons = [
        {
            "url_name": "home",
            "text": "Home",
            "button_class": "btn-success",
            "htmx_target": "content",
            "needs_pk": False,
            "display_modal": False,
            "extra_class_attrs": "",
            "extra_attrs": 'hx-push-url="false" hx-replace-url="false"',
        },
        {
            "url_name": "home",
            "text": "Home in Modal!",
            "button_class": "btn-warning",
            "htmx_target": "content",
            "display_modal": True,  # NB if True then htmx_target is ignored
            "extra_class_attrs": "bg-warning",
            "modal_presentation": {"max_width": "48rem"},
        },
        {
            "url_name": "sample:bigbook-selected-summary",
            "text": "Selected Summary",
            "button_class": "btn-primary",
            "display_modal": True,
            "uses_selection": True,
            "selection_min_count": 1,
            "selection_min_behavior": "disable",
            "selection_min_reason": "Select at least one book first.",
            "permission_check": "can_use_selected_summary",
            "permission_behavior": "hide",
        },
        {
            "url_name": "sample:bigbook-selected-summary",
            "text": "Selected Summary (Do Not Clear)",
            "button_class": "btn-accent",
            "display_modal": True,
            "uses_selection": True,
            "clear_selection_on_success": False,
            "selection_min_count": 1,
            "selection_min_behavior": "disable",
            "selection_min_reason": "Select at least one book first.",
            "permission_check": "can_use_selected_summary",
            "permission_behavior": "hide",
        },
    ]

    extra_actions = [
        {
            "url_name": "sample:bigbook-update",  # namespace:url_pattern
            "text": "Normal Edit",  # bypasses powercrud & uses regular view
            "needs_pk": True,  # if the URL needs the object's primary key
            "button_class": "btn-info",
            "htmx_target": "powercrudModalContent",
            "display_modal": True,
            "lock_sensitive": True,  # this will be greyed out if async locks in force
            "refresh_list_on_modal_close": True,
            "permission_check": "can_manage_books",
            "permission_behavior": "hide",
            "modal_presentation": {"size": "wide"},
        },
        {
            "url_name": "sample:bigbook-description-preview",
            "text": "Description Preview",
            "needs_pk": True,
            "button_class": "btn-secondary",
            "htmx_target": "powercrudModalContent",
            "display_modal": True,
            "permission_check": "can_preview_description",
            "permission_behavior": "hide",
            "hidden_if": "should_hide_description_preview",
            "hidden_if_mode": "lazy",
            "disabled_state": "get_description_preview_disabled_state",
            "disabled_state_mode": "lazy",
            "modal_presentation": {"max_width": "64rem"},
        },
    ]

    def can_preview_description(self, request, obj=None):
        """Return whether the sample user can open description previews."""
        return sample_user_can_preview_descriptions(getattr(request, "user", None))

    def can_use_selected_summary(self, request, obj=None):
        """Return whether the sample user can open selected-summary buttons."""
        return sample_user_can_use_selected_summaries(getattr(request, "user", None))

    def can_manage_books(self, request, obj=None):
        """Return whether the sample user can use built-in book mutation actions."""
        return sample_user_can_manage_books(getattr(request, "user", None))

    def has_power_create_permission(self, request):
        """Return whether the sample user can create books."""
        return sample_user_can_manage_books(getattr(request, "user", None))

    def has_power_detail_permission(self, request, obj):
        """Return whether the sample user can view book details."""
        return sample_user_can_manage_books(getattr(request, "user", None))

    def has_power_update_permission(self, request, obj):
        """Return whether the sample user can update books."""
        return sample_user_can_manage_books(getattr(request, "user", None))

    def has_power_delete_permission(self, request, obj):
        """Return whether the sample user can delete books."""
        return sample_user_can_manage_books(getattr(request, "user", None))

    def has_power_bulk_update_permission(self, request):
        """Return whether the sample user can bulk update books."""
        return sample_user_can_manage_books(getattr(request, "user", None))

    def has_power_bulk_delete_permission(self, request):
        """Return whether the sample user can bulk delete books."""
        return sample_user_can_manage_books(getattr(request, "user", None))

    def should_hide_description_preview(self, obj, request):
        """Return True when the preview action is not relevant for the row."""
        return obj.title.startswith("Hidden Preview")

    def get_description_preview_disabled_state(self, obj, request):
        """Return the disabled reason when preview should remain visible but unavailable."""
        if not bool((obj.description or "").strip()):
            return "This book does not have a description yet."
        return None

    def get_title_tooltip(self, obj, request=None):
        """Return the semantic tooltip text for the title list cell."""
        return f"{obj.author}\n{obj.pages} pages"

    def get_pages_tooltip(self, obj, request=None):
        """Return the semantic tooltip text for the pages list cell."""
        return f"Page count: {obj.pages}"

    def get_isbn_empty_tooltip(self, obj, request=None):
        """Return the semantic tooltip text for the ISBN-empty property cell."""
        if obj.isbn_empty:
            return "This book does not currently have an ISBN."
        return f"ISBN: {obj.isbn}"

    def can_update_object(self, obj, request):
        """Disable update affordances for the guarded sample row."""
        return obj.title != models.Book.GUARDED_SAMPLE_TITLE

    def get_update_disabled_reason(self, obj, request):
        """Explain why the guarded sample row cannot be edited."""
        if not self.can_update_object(obj, request):
            return "Guarded Sample Book demonstrates built-in Edit and inline update guards."
        return None

    database_cooperating_form_persistence = True

    def persist_single_object(self, *, form, mode, instance=None):
        """Sample override showing where downstream form/inline writes can hook in."""
        return super().persist_single_object(
            form=form,
            mode=mode,
            instance=instance,
        )

    def persist_bulk_update(
        self,
        *,
        queryset,
        fields_to_update,
        field_data,
        progress_callback=None,
    ):
        """Route sync bulk writes through the sample bulk service."""
        return BookBulkUpdateService().apply(
            queryset=queryset,
            bulk_fields=list(self.bulk_fields),
            fields_to_update=fields_to_update,
            field_data=field_data,
            context=self._build_bulk_update_execution_context(
                queryset=queryset,
                mode="sync",
            ),
            progress_callback=progress_callback,
        )

    # def get_bulk_choices_for_field(self, field_name, field):
    #     """Example of how to override to further restrict foreign key choices for
    #         dropdown in bulk edit form.
    #     """
    #     if field_name == 'author' and hasattr(field, "related_model") and field.related_model is not None:
    #         return field.related_model.objects.filter(
    #             id=19
    #         )
#     return super().get_bulk_choices_for_field(field_name, field)


class ManualStaticBookCRUDView(BookCRUDView):
    """Book sample view that exercises direct static asset loading."""

    base_template_path = "sample/manual_static/base.html"
    url_base = "manual-static-bigbook"


class AnnotatedBookCRUDView(SampleCRUDMixin):
    """Focused sample view for queryset annotation list and filter fields."""

    model = models.Book
    namespace = "sample"
    base_template_path = "sample/base.html"
    use_htmx = True
    use_modal = True
    url_base = "annotated-book"
    view_title = "Annotated Books"
    view_instructions = "Browse sample books with a calculated long-book indicator."
    view_help = {
        "summary": "About the annotated-books demo",
        "details": (
            "This screen adds a calculated Long Book value to each book. A book is long "
            "when its page count is 400 or more. Long Book is calculated by the database "
            "query; it is not a field stored on the Book record."
            "\n\n"
            "Open Cols and enable Long Book to display it. You can also filter or sort by "
            "that calculated value. Edit a row's Pages value and save it to see Long Book "
            "recalculated; the Long Book cell itself cannot be edited."
            "\n\n"
            "Tick one or more row checkboxes to use Annotated Selection Summary. This "
            "page intentionally provides selection for that custom action without showing "
            "PowerCRUD's normal bulk-edit or bulk-delete controls. On wider screens, Open "
            "Book appears as a direct row button at the left of the data columns; this "
            "action column scrolls with the table rather than staying pinned."
        ),
        "color": "info",
    }
    paginate_by = 25

    queryset = models.Book.objects.select_related("author").annotate(
        long_book=Case(
            When(pages__gte=400, then=Value(True)),
            default=Value(False),
            output_field=BooleanField(),
        )
    )
    fields = ["title", "author", "pages", "long_book", "published_date"]
    list_options_enabled = True
    default_list_fields = ["title", "author", "pages", "published_date"]
    detail_fields = "__fields__"
    properties = []
    column_help_text = {
        "long_book": "Queryset annotation: true when pages is at least 400."
    }
    column_alignments = {"long_book": "center"}
    list_cell_tooltip_fields = {"long_book": "get_long_book_tooltip"}
    filterset_fields = ["author", "long_book", "pages"]
    default_filterset_fields = ["author", "long_book"]
    inline_edit_fields = ["pages"]
    bulk_fields = []
    bulk_delete = False
    table_classes = "table-zebra table-xs"
    extra_actions_mode = "buttons"
    row_actions_column_position = "start"
    row_actions_column_sticky = False
    extra_button_classes = "btn-sm"
    extra_buttons = [
        PowerButton(
            text="Annotated Selection Summary",
            url_name="sample:annotated-book-selected-summary",
            button_class="btn-primary",
            display_modal=True,
            uses_selection=True,
            selection_min_count=1,
            selection_min_behavior="disable",
            selection_min_reason="Select at least one annotated book first.",
        )
    ]
    extra_actions = [
        {
            "url_name": "sample:bigbook-detail",
            "text": "Open Book",
            "needs_pk": True,
            "button_class": "btn-primary",
            "display_modal": True,
            "icon_svg": OPEN_BOOK_ICON_SVG,
            "icon_only": True,
        }
    ]

    def get_bulk_selection_key_suffix(self):
        """Keep the annotated-book demo selection separate from the main Book view."""
        return "annotated"

    def get_long_book_tooltip(self, obj, request=None):
        """Return semantic tooltip text for the annotation sample column."""
        if obj.long_book:
            return "This row was annotated as a long book."
        return "This row was annotated as a shorter book."


class PowerFieldBookCRUDView(SampleCRUDMixin):
    """Book sample view demonstrating Field Intent through power_fields."""

    model = models.Book
    namespace = "sample"
    base_template_path = "sample/base.html"
    use_htmx = True
    use_modal = True
    url_base = "powerfield-book"
    view_title = "PowerField Books"
    view_instructions = "Browse and manage the same book catalogue as the Books page."
    view_help = {
        "summary": "About the Power* Structured API demo",
        "details": (
            "This page is intended to behave like the main Books page. It uses the same "
            "book records, fields, initial columns, filters, forms, toolbar buttons, extra "
            "row actions, permissions, and workflows."
            "\n\n"
            "The developer-facing difference is in the source code: this view declares "
            "the same configuration through PowerField, PowerButton, and PowerAction, "
            "known collectively as the Power* Structured API. The main Books view uses "
            "the traditional PowerCRUD class attributes instead."
            "\n\n"
            "The only intentional visible difference is at the right of each row. Here, "
            "one three-dot button opens a menu containing View, Edit, the additional "
            "actions, and Delete. On Books, View, Edit, and Delete remain visible and the "
            "three-dot menu contains only the additional actions. Scroll horizontally to "
            "confirm that the action column remains pinned on both pages. Log in as "
            "sample-manager if the manager-only actions are not visible."
        ),
        "color": "info",
    }
    paginate_by = 5

    list_options_enabled = True
    column_width_policy = "semantic"
    list_toolbar_width_policy = "container"
    list_toolbar_alignment = "adjacent"
    list_cell_link_default_open_in = "modal"
    form_class = forms.BookForm
    power_fields = [
        PowerOverride(list="__all__", detail="__all__"),
        PowerField(
            "title",
            default_list=True,
            tooltip_hook="get_title_tooltip",
            form=True,
            inline=True,
            bulk=True,
            column={"help_text": "The book title shown throughout the app."},
        ),
        PowerField(
            "author",
            default_list=True,
            form=True,
            inline=True,
            bulk=True,
        ),
        PowerField(
            "published_date",
            default_list=True,
            form=True,
            inline=True,
            bulk=True,
        ),
        PowerField(
            "pages",
            default_list=True,
            tooltip_hook="get_pages_tooltip",
            tooltip_mode="lazy",
            form=True,
            bulk=True,
            column={
                "help_text": "Demo link: opens this book detail in the current page."
            },
            link={"view_name": "sample:powerfield-book-detail", "open_in": "current"},
        ),
        PowerField(
            "bestseller",
            default_list=True,
            form=True,
            inline=True,
            bulk=True,
        ),
        PowerField(
            "isbn",
            default_list=True,
            form=True,
            form_disabled=True,
            column={
                "help_text": (
                    "Demo link: opens an external ISBN reference in a new tab or window."
                )
            },
            link={
                "url": "https://www.isbn-international.org/content/what-isbn",
                "open_in": "new",
            },
        ),
        PowerField(
            "genres",
            default_list=True,
            form=True,
            inline=True,
            bulk=True,
            queryset_dependencies={
                "depends_on": ["author"],
                "filter_by": {"authors": "author"},
                "order_by": "name",
                "empty_behavior": "all",
            },
        ),
        PowerField(
            "isbn_empty",
            property=True,
            detail_property=True,
            default_list=True,
            tooltip_hook="get_isbn_empty_tooltip",
            column={"help_text": "Shows whether this row currently has an ISBN value."},
        ),
        PowerField(
            "description_empty",
            property=True,
            detail_property=True,
            column={
                "help_text": (
                    "Shows whether this row currently has description text."
                )
            },
        ),
        PowerField(
            "a_really_long_property_header_for_title",
            property=True,
            detail_property=True,
            default_list=True,
            column={
                "help_text": (
                    "Demo link: opens the related author detail in a larger PowerCRUD modal."
                )
            },
            link={
                "view_name": "sample:author-detail",
                "pk_attr": "author_id",
                "modal_presentation": {"size": "extra_wide"},
            },
        ),
        PowerField("uneditable_field", form_display=True),
        PowerField(
            "description",
            form=True,
            inline=True,
            exclude={"list": True},
        ),
        PowerField(
            "there_are_so_many_pages_this_header_surely_will_wrap",
            property=True,
            detail_property=True,
        ),
    ]
    bulk_delete = True
    bulk_async = True
    bulk_min_async_records = 2
    bulk_update_persistence_backend_path = "sample.backends.BookBulkUpdateBackend"
    filterset_fields = [
        "author",
        "title",
        "published_date",
        "isbn",
        "pages",
        "description",
        "genres",
        "bestseller",
    ]
    default_filterset_fields = [
        "author",
        "title",
        "published_date",
        "bestseller",
    ]
    filter_favourites_enabled = True
    dropdown_sort_options = {
        "author": "name",
        "unknown_model": "zebra_face",
    }
    m2m_filter_and_logic = False
    table_pixel_height_other_page_elements = 100
    table_max_height = 100
    table_header_min_wrap_width = "15"
    table_max_col_width = "25"
    table_classes = "table-zebra table-sm"
    action_button_classes = "btn-xs"
    extra_button_classes = "btn-sm"
    extra_buttons_mode = "dropdown"
    extra_actions_mode = "all_dropdown"
    row_actions_column_position = "end"
    row_actions_column_sticky = True
    extra_actions_dropdown_open_upward_bottom_rows = 5
    inline_edit_always_visible = True
    inline_preserve_required_fields = True
    _home_button = PowerButton(
        text="Home",
        url_name="home",
        button_class="btn-success",
        htmx_target="content",
        display_modal=False,
        extra_class_attrs="",
        extra_attrs='hx-push-url="false" hx-replace-url="false"',
    )
    extra_buttons = [
        _home_button,
        _home_button.with_options(
            text="Home in Modal!",
            button_class="btn-warning",
            display_modal=True,
            extra_class_attrs="bg-warning",
            modal_presentation={"max_width": "48rem"},
        ),
        PowerButton(
            text="Selected Summary",
            url_name="sample:bigbook-selected-summary",
            button_class="btn-primary",
            display_modal=True,
            uses_selection=True,
            selection_min_count=1,
            selection_min_behavior="disable",
            selection_min_reason="Select at least one book first.",
            permission_check="can_use_selected_summary",
            permission_behavior="hide",
        ),
        PowerButton(
            text="Selected Summary (Do Not Clear)",
            url_name="sample:bigbook-selected-summary",
            button_class="btn-accent",
            display_modal=True,
            uses_selection=True,
            clear_selection_on_success=False,
            selection_min_count=1,
            selection_min_behavior="disable",
            selection_min_reason="Select at least one book first.",
            permission_check="can_use_selected_summary",
            permission_behavior="hide",
        ),
    ]
    _book_modal_action = PowerAction(
        text="Normal Edit",
        url_name="sample:bigbook-update",
        button_class="btn-info",
        icon_svg=NORMAL_EDIT_ICON_SVG,
        htmx_target="powercrudModalContent",
        display_modal=True,
        lock_sensitive=True,
        refresh_list_on_modal_close=True,
        permission_check="can_manage_books",
        permission_behavior="hide",
        modal_presentation={"size": "wide"},
    )
    extra_actions = [
        _book_modal_action,
        _book_modal_action.with_options(
            text="Description Preview",
            url_name="sample:bigbook-description-preview",
            button_class="btn-secondary",
            icon_svg=None,
            lock_sensitive=False,
            refresh_list_on_modal_close=False,
            permission_check="can_preview_description",
            permission_behavior="hide",
            hidden_if="should_hide_description_preview",
            hidden_if_mode="lazy",
            disabled_state="get_description_preview_disabled_state",
            disabled_state_mode="lazy",
            modal_presentation={"max_width": "64rem"},
        ),
    ]

    def can_preview_description(self, request, obj=None):
        """Return whether the sample user can open description previews."""
        return sample_user_can_preview_descriptions(getattr(request, "user", None))

    def can_use_selected_summary(self, request, obj=None):
        """Return whether the sample user can open selected-summary buttons."""
        return sample_user_can_use_selected_summaries(getattr(request, "user", None))

    def can_manage_books(self, request, obj=None):
        """Return whether the sample user can use built-in book mutation actions."""
        return sample_user_can_manage_books(getattr(request, "user", None))

    def has_power_create_permission(self, request):
        """Return whether the sample user can create PowerField books."""
        return sample_user_can_manage_books(getattr(request, "user", None))

    def has_power_detail_permission(self, request, obj):
        """Return whether the sample user can view PowerField book details."""
        return sample_user_can_manage_books(getattr(request, "user", None))

    def has_power_update_permission(self, request, obj):
        """Return whether the sample user can update PowerField books."""
        return sample_user_can_manage_books(getattr(request, "user", None))

    def has_power_delete_permission(self, request, obj):
        """Return whether the sample user can delete PowerField books."""
        return sample_user_can_manage_books(getattr(request, "user", None))

    def has_power_bulk_update_permission(self, request):
        """Return whether the sample user can bulk update PowerField books."""
        return sample_user_can_manage_books(getattr(request, "user", None))

    def has_power_bulk_delete_permission(self, request):
        """Return whether the sample user can bulk delete PowerField books."""
        return sample_user_can_manage_books(getattr(request, "user", None))

    def get_title_tooltip(self, obj, request=None):
        """Return the semantic tooltip text for the title list cell."""
        return f"{obj.author}\n{obj.pages} pages"

    def get_pages_tooltip(self, obj, request=None):
        """Return the semantic tooltip text for the pages list cell."""
        return f"Page count: {obj.pages}"

    def get_isbn_empty_tooltip(self, obj, request=None):
        """Return the semantic tooltip text for the ISBN-empty property cell."""
        if obj.isbn_empty:
            return "This book does not currently have an ISBN."
        return f"ISBN: {obj.isbn}"

    def should_hide_description_preview(self, obj, request):
        """Return True when the preview action is not relevant for the row."""
        return obj.title.startswith("Hidden Preview")

    def get_description_preview_disabled_state(self, obj, request):
        """Return the disabled reason for the helper-backed preview action."""
        if not bool((obj.description or "").strip()):
            return "This book does not have a description yet."
        return None

    def can_update_object(self, obj, request):
        """Disable update affordances for the guarded sample row."""
        return obj.title != models.Book.GUARDED_SAMPLE_TITLE

    def get_update_disabled_reason(self, obj, request):
        """Explain why the guarded sample row cannot be edited."""
        if not self.can_update_object(obj, request):
            return "Guarded Sample Book demonstrates built-in Edit and inline update guards."
        return None

    def persist_bulk_update(
        self,
        *,
        queryset,
        fields_to_update,
        field_data,
        progress_callback=None,
    ):
        """Route sync bulk writes through the sample bulk service."""
        return BookBulkUpdateService().apply(
            queryset=queryset,
            bulk_fields=list(self.bulk_fields),
            fields_to_update=fields_to_update,
            field_data=field_data,
            context=self._build_bulk_update_execution_context(
                queryset=queryset,
                mode="sync",
            ),
            progress_callback=progress_callback,
        )


class GenreCRUDView(SampleCRUDMixin):
    model = models.Genre
    namespace = "sample"
    base_template_path = "sample/base.html"
    use_htmx = True
    use_modal = True
    view_instructions = "Browse and manage genres used by the sample books and authors."
    view_help = {
        "summary": "About the Genres demo",
        "details": (
            "The Name field is deliberately listed twice in this view's source "
            "configuration. PowerCRUD removes the duplicate, so the table shows only one "
            "Name column. You can change Name or Numeric string directly in the table to "
            "try inline editing."
            "\n\n"
            "To see Delete disabled before it is clicked, create a genre named exactly "
            "'Guarded Sample Genre' (or use the existing row if it is already present). "
            "Its Delete icon is disabled. Hover or focus the icon to read the reason."
            "\n\n"
            "To see a deletion rejected after confirmation, create a genre named exactly "
            "'Protected Sample Genre' (or use the existing row). Click its Delete icon and "
            "confirm the deletion. The form stays open, shows the validation message, and "
            "keeps the genre in the list. These names must match exactly."
        ),
        "color": "info",
    }

    table_classes = "table-zebra table-sm"
    action_button_classes = "btn-xs"
    extra_button_classes = "btn-sm"

    # ensure duplicates are de-duplicated
    fields = ["name", "numeric_string", "name",]
    inline_edit_fields = [
        "name", "numeric_string", "name",
    ]

    def can_delete_object(self, obj, request):
        """Disable the built-in Delete action for the guarded sample row."""
        return obj.name != models.Genre.GUARDED_SAMPLE_NAME

    def get_delete_disabled_reason(self, obj, request):
        """Explain why the guarded sample row cannot be deleted from the UI."""
        if not self.can_delete_object(obj, request):
            return "Guarded Sample Genre demonstrates built-in Delete disable hooks."
        return None


class ProfileCRUDView(SampleCRUDMixin):
    """Sample CRUD view demonstrating centered categorical list columns."""

    model = models.Profile
    namespace = "sample"
    base_template_path = "sample/base.html"
    use_htmx = True
    use_modal = True
    view_instructions = "Browse and manage profile details linked to sample authors."
    view_help = {
        "summary": "About the Profiles demo",
        "details": (
            "Each profile belongs to one author and may also refer to a favourite genre. "
            "The initial table shows Author, Nickname, Status, and Priority band. Open Cols "
            "to add Favourite genre and the other optional columns."
            "\n\n"
            "Try changing Nickname, Status, Priority band, or Favourite genre directly in "
            "a row, or select rows and use Bulk Edit. Favourite genre deliberately offers "
            "only genres whose names begin with 'S'. If you need another option, first "
            "create a matching genre on the Genres page."
            "\n\n"
            "Status is centred, Priority band is right-aligned, and Favourite genre is "
            "left-aligned to demonstrate column-specific alignment. This page provides "
            "only the built-in Edit row action, so no additional three-dot menu is needed."
        ),
        "color": "info",
    }

    table_classes = "table-zebra table-sm"
    action_button_classes = "btn-xs"
    extra_button_classes = "btn-sm"

    fields = "__all__"
    properties = "__all__"
    list_options_enabled = True
    default_list_fields = ["author", "nickname", "status", "priority_band"]
    column_alignments = {
        "status": "center",
        "priority_band": "right",
        "favorite_genre": "left",
    }
    filterset_fields = ["author", "nickname", "favorite_genre"]
    filter_favourites_enabled = True
    inline_edit_fields = ["nickname", "status", "priority_band", "favorite_genre"]
    field_queryset_dependencies = {
        "favorite_genre": {
            "static_filters": {"name__startswith": "S"},
            "order_by": "name",
        }
    }

    # Add the OneToOneField to bulk_fields to test it
    bulk_fields = [
        "author",  # OneToOneField
        "nickname",
        "status",
        "priority_band",
        "favorite_genre",
    ]


class AuthorCRUDView(SampleCRUDMixin):
    model = models.Author
    namespace = "sample"
    base_template_path = "sample/base.html"
    use_htmx = True
    use_modal = True
    view_instructions = "Browse and manage authors and their associated book genres."
    view_help = {
        "summary": "About the Authors demo",
        "details": (
            "This intentionally wide table includes ordinary author fields, calculated "
            "properties, filters, inline editing, and bulk genre updates. Use the "
            "horizontal scrollbar to move across the data columns."
            "\n\n"
            "To try Request stop, select 10 or more authors and use Bulk Edit to add "
            "a genre. Select Request stop in the progress dialog while the edit is running."
            "\n\n"
            "The selection checkbox and the adjacent three-dot row-action button remain "
            "pinned at the left while the data scrolls. When logged in as sample-manager, "
            "open the three-dot button to find View, Edit, Home, View Again, and Delete "
            "together in one menu."
            "\n\n"
            "Start inline editing on a supported field such as Name, Birth date, the "
            "integer column, or Genres. Save and Cancel temporarily replace the three-dot "
            "menu for that row; the menu returns after you save or cancel."
        ),
        "color": "info",
    }

    show_record_count = True

    table_classes = "table-zebra table-sm"
    action_button_classes = "btn-xs"
    extra_button_classes = "btn-sm"
    extra_buttons_mode = "dropdown"
    extra_buttons_dropdown_label = "More"
    extra_actions_mode = "all_dropdown"
    row_actions_column_position = "start"
    row_actions_column_sticky = True
    column_width_policy = "semantic"
    column_width_modes = {
        "has_bio": "compact",
        "property_birth_date": "auto",
    }

    paginate_by = 15

    extra_buttons = [
        {
            "url_name": "sample:genre-list",
            "text": "Genres",
            "button_class": "btn-secondary",
            "htmx_target": "content",
            "needs_pk": False,
            "display_modal": False,
        },
    ]

    # fields = ["name","bio","birth_date",]
    fields = "__all__"
    # exclude = ['bio',]
    # filter_favourites_enabled = True
    # filterset_class = AuthorFilterSet
    filterset_fields = ["name", "birth_date", "genres"]
    default_filterset_fields = ["name", "birth_date", "genres"]
    properties = "__all__"
    # properties_exclude = ['has_bio',]
    detail_fields = "__fields__"
    detail_properties = "__properties__"

    # inline_edit_enabled = True # deprecated
    inline_edit_highlight_accent = "#f40b0b"
    inline_edit_fields = [
        "name",
        "birth_date",
        "an_integer_with_long_heading_text",
        "genres",
    ]

    bulk_fields = [
        "genres",
    ]
    bulk_async = True
    bulk_min_async_records = 2

    extra_actions = [
        {
            "url_name": "home",  # namespace:url_pattern
            "text": "Home",
            "needs_pk": False,  # if the URL needs the object's primary key
            "button_class": "btn-warning",
            "htmx_target": "powercrudModalContent",
            "display_modal": True,
        },
        {
            "url_name": "sample:author-detail",
            "text": "View Again",
            "needs_pk": True,  # if the URL needs the object's primary key
            "htmx_target": "powercrudModalContent",
            "display_modal": True,
        },
    ]


class AsyncTaskRecordCRUDView(SampleCRUDMixin):
    model = models.AsyncTaskRecord
    queryset = models.AsyncTaskRecord.objects.annotate(
        job_label=Coalesce(
            NullIf("display_title", Value("")),
            Concat(Value("Job #"), Cast("pk", CharField())),
            output_field=CharField(),
        ),
        job_finished=Coalesce("completed_at", "failed_at"),
    )
    namespace = "sample"
    base_template_path = "sample/base.html"
    use_htmx = True
    use_modal = True
    table_classes = "table-zebra table-sm"
    extra_actions_mode = "all_dropdown"
    view_instructions = "Review background-task records created by the sample app."
    view_help = {
        "summary": "About the Async demo",
        "details": (
            "This page lists background jobs started by the sample app. To create a job, "
            "log in as sample-manager, open Books, select at least two rows, and submit a "
            "Bulk Edit. Then return here or refresh this page to see the task record and "
            "its current status."
            "\n\n"
            "Select a job title to see the outcome and any validation messages. "
            "The Actions menu also offers View Progress."
        ),
        "color": "info",
    }
    bulk_delete = True
    field_labels = {
        "id": "Job number",
        "job_label": "Job",
        "user_label": "Requested by",
        "created_at": "Submitted",
        "job_finished": "Finished",
    }
    column_value_formats = {"created_at": "datetime", "job_finished": "datetime"}
    link_fields = {
        "job_label": {"view_name": "sample:async-dashboard-detail", "open_in": "modal"},
    }

    list_options_enabled = True
    default_list_fields = [
        "job_label",
        "status",
        "user_label",
        "created_at",
        "job_finished",
    ]
    fields = [*default_list_fields, "id", "cleaned_up"]
    filterset_class = filters.AsyncTaskRecordFilterSet
    default_filterset_fields = [
        "task_name",
        "status",
        "completed_from",
        "completed_to",
    ]
    paginate_by = 25
    table_header_min_wrap_width = "15"  # characters
    table_max_col_width = "35"  # characters
    view_action = False

    extra_actions = [
        {
            "url_name": "sample:async-dashboard-detail",
            "text": "View Progress",
            "needs_pk": True,  # if the URL doesn't need the object's primary key
            "htmx_target": "#powercrudModalContent",
            "display_modal": True,
            "icon_svg": VIEW_PROGRESS_ICON_SVG,
        },
    ]


def async_task_detail(request, pk):
    """Render a modal/detail view for one async task record."""
    record = get_object_or_404(models.AsyncTaskRecord, pk=pk)
    framework = get_powercrud_setting("POWERCRUD_CSS_FRAMEWORK")
    template = f"sample/{framework}/async_task_detail.html"
    if request.htmx:
        template += "#pcrud_content"
    progress_url = reverse("powercrud:async_progress")
    try:
        outcome = json.loads(record.result_payload)
    except ValueError:
        outcome = {}
    if not isinstance(outcome, dict):
        outcome = {}
    errors = []
    outcome_errors = outcome.get("errors")
    for error in outcome_errors if isinstance(outcome_errors, list) else []:
        if isinstance(error, (list, tuple)) and len(error) == 2:
            field, messages = error
            if isinstance(messages, (list, tuple)):
                for message in messages:
                    if not isinstance(message, str):
                        continue
                    if field == "bestseller" and message == (
                        "Bulk Validation Sample Book refuses bulk bestseller "
                        "promotion to demonstrate handled validation errors."
                    ):
                        errors.append(
                            "Bulk Validation Sample Book cannot be marked as a bestseller in a bulk edit."
                        )
                    else:
                        errors.append(f"{str(field).capitalize()}: {message}" if field else message)
        elif isinstance(error, str):
            errors.append(error)
    context = {
        "record": record,
        "progress_url": progress_url,
        "active": record.status in {record.STATUS.PENDING, record.STATUS.IN_PROGRESS},
        "outcome": outcome,
        "errors": errors,
        "no_changes": (
            record.status == record.STATUS.FAILED and outcome.get("processed_count") == 0
        ),
    }
    return render(request, template, context)


def book_selected_summary(request):
    """Render a sample modal summarizing the current persisted book selection."""
    if not sample_user_can_use_selected_summaries(getattr(request, "user", None)):
        return HttpResponseForbidden("You cannot view selected book summaries.")

    framework = get_powercrud_setting("POWERCRUD_CSS_FRAMEWORK")
    template = f"sample/{framework}/book_selected_summary.html"
    if request.htmx:
        template += "#pcrud_content"

    view = BookCRUDView()
    selected_ids = view.get_selected_ids_for_extra_button(
        request,
        {"uses_selection": True},
    )
    selected_books = list(
        models.Book.objects.filter(pk__in=selected_ids)
        .select_related("author")
        .order_by("title")
    )
    context = {
        "selected_books": selected_books,
        "selected_count": len(selected_books),
        "selection_required_message": "Select at least one book first.",
    }
    return render(request, template, context)


def annotated_book_selected_summary(request):
    """Render a sample modal summarizing the annotated-book selection."""
    framework = get_powercrud_setting("POWERCRUD_CSS_FRAMEWORK")
    template = f"sample/{framework}/annotated_book_selected_summary.html"
    if request.htmx:
        template += "#pcrud_content"

    view = AnnotatedBookCRUDView()
    selected_ids = view.get_selected_ids_for_extra_button(
        request,
        {"uses_selection": True},
    )
    selected_books = list(
        models.Book.objects.filter(pk__in=selected_ids)
        .select_related("author")
        .annotate(
            long_book=Case(
                When(pages__gte=400, then=Value(True)),
                default=Value(False),
                output_field=BooleanField(),
            )
        )
        .order_by("title")
    )
    context = {
        "selected_books": selected_books,
        "selected_count": len(selected_books),
        "selection_required_message": "Select at least one annotated book first.",
    }
    return render(request, template, context)


def book_description_preview(request, pk):
    """Render a sample modal previewing one book description."""
    book = get_object_or_404(models.Book, pk=pk)
    if not sample_user_can_preview_descriptions(getattr(request, "user", None)):
        return HttpResponseForbidden("You cannot preview book descriptions.")

    framework = get_powercrud_setting("POWERCRUD_CSS_FRAMEWORK")
    template = f"sample/{framework}/book_description_preview.html"
    if request.htmx:
        template += "#pcrud_content"

    context = {
        "book": book,
        "has_description": bool((book.description or "").strip()),
    }
    return render(request, template, context)

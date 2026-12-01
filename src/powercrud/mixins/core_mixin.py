from typing import Any

from django.core.exceptions import FieldDoesNotExist
from django.http import Http404, HttpResponseRedirect

from powercrud.query_params import build_navigation_query_string

from .config_mixin import ConfigMixin


class CoreMixin(ConfigMixin):
    """
    Behavioural core mixin for queryset handling and list view orchestration.
    """

    def detail(self, request, *args, **kwargs):
        """
        Render the detail view only when detail permission allows it.
        """
        self.request = request
        self.kwargs = kwargs
        self.object = self.get_object()
        if not self.has_power_detail_permission(request, self.object):
            return self.handle_power_permission_denied(
                request,
                "detail",
                obj=self.object,
            )
        context = self.get_context_data()
        return self.render_to_response(context)

    def get_column_sort_fields_override(self) -> dict[str, str]:
        """
        Return explicit queryset ordering overrides keyed by visible column name.
        """
        configured = getattr(self.config(), "column_sort_fields_override", None)
        if isinstance(configured, dict):
            return configured
        return {}

    def _get_sortable_field_map(self, queryset: Any | None = None) -> dict[str, str]:
        """
        Return the visible sortable column names mapped to canonical field/property names.
        """
        valid_fields = {f.name: f.name for f in self.model._meta.fields}
        valid_fields.update(
            {
                annotation_name: annotation_name
                for annotation_name in self._get_queryset_annotation_names(queryset)
            }
        )
        properties = getattr(self.config(), "properties", []) or []
        valid_fields.update({p: p for p in properties})
        return valid_fields

    def _resolve_sort_column_name(
        self,
        field_name: str,
        queryset: Any | None = None,
    ) -> str | None:
        """
        Resolve a requested sort column name to the configured visible column key.
        """
        valid_fields = self._get_sortable_field_map(queryset=queryset)
        if field_name in valid_fields:
            return valid_fields[field_name]

        matches = {key.lower(): value for key, value in valid_fields.items()}
        return matches.get(field_name.lower())

    def _resolve_default_sort_expression(self, column_name: str) -> str:
        """
        Resolve the default queryset ordering expression for a visible column.
        """
        try:
            model_field = self.model._meta.get_field(column_name)
        except FieldDoesNotExist:
            return column_name

        if (
            not getattr(model_field, "is_relation", False)
            or getattr(model_field, "many_to_many", False)
            or getattr(model_field, "auto_created", False)
        ):
            return column_name

        related_model = getattr(model_field, "related_model", None)
        if related_model is None:
            return column_name

        try:
            related_name_field = related_model._meta.get_field("name")
        except FieldDoesNotExist:
            return column_name

        if not getattr(related_name_field, "concrete", False):
            return column_name

        return f"{column_name}__name"

    def resolve_sort_expression(
        self,
        field_name: str,
        queryset: Any | None = None,
    ) -> str | None:
        """
        Return the queryset ordering expression for a requested sort field.
        """
        column_name = self._resolve_sort_column_name(field_name, queryset=queryset)
        if column_name is None:
            return None

        overrides = self.get_column_sort_fields_override()
        override = overrides.get(column_name)
        if override:
            return override

        return self._resolve_default_sort_expression(column_name)

    def get_inline_editing(self) -> bool:
        """
        Determine whether inline editing should be active for this view.
        Inline editing is only available when HTMX is enabled and
        `inline_edit_fields` resolves to a non-empty editable field list.
        """
        return bool(self.get_use_htmx() and self.get_inline_edit_fields())

    def _apply_queryset_sorting(self, queryset):
        """
        Apply request sorting to an already resolved queryset.

        Dynamic views can add annotations after calling ``super().get_queryset()``.
        Running this helper after filtering/list setup lets annotation columns be
        sorted once their public names exist on the effective queryset.
        """
        sort_param = self.request.GET.get("sort")

        if sort_param:
            # Handle descending sort (prefixed with '-')
            descending = sort_param.startswith("-")
            field_name = sort_param[1:] if descending else sort_param
            active_columns_getter = getattr(self, "get_active_list_columns", None)
            list_options_enabled = getattr(self, "get_list_options_enabled", None)
            if callable(active_columns_getter) and callable(list_options_enabled):
                if list_options_enabled():
                    active_columns = active_columns_getter(queryset=queryset)
                    if field_name not in active_columns:
                        return queryset.order_by("pk")
            sort_field = self.resolve_sort_expression(field_name, queryset=queryset)

            if sort_field:
                # Re-add the minus sign if it was descending
                if descending:
                    sort_field = f"-{sort_field}"
                    # Add secondary sort by -pk for descending
                    queryset = queryset.order_by(sort_field, "-pk")
                else:
                    # Add secondary sort by pk for ascending
                    queryset = queryset.order_by(sort_field, "pk")
        else:
            # If no sort specified, sort by pk as default
            queryset = queryset.order_by("pk")

        return queryset

    def get_queryset(self):
        """
        Get the queryset for the view, applying sorting if specified.
        Always includes a secondary sort by primary key for stable pagination.
        """
        queryset = super().get_queryset()
        return self._apply_queryset_sorting(queryset)

    def get_show_record_count(self) -> bool:
        """
        Return whether the filtered record count metadata should be displayed.
        """
        return bool(self.config().show_record_count)

    def get_show_bulk_selection_meta(self) -> bool:
        """
        Return whether the bulk-selection metadata row should be displayed.
        """
        return bool(self.config().show_bulk_selection_meta)

    def has_active_filters(self, filterset: Any | None) -> bool:
        """
        Return True when any bound filter field contains a non-empty value.

        Sort, page, and page-size parameters are intentionally excluded because
        they change presentation rather than the queryset membership.
        """
        if filterset is None or not hasattr(filterset, "form"):
            return False

        filter_fields = getattr(filterset.form, "fields", {}) or {}
        for field_name in filter_fields.keys():
            values = self.request.GET.getlist(field_name)
            if any(str(value).strip() for value in values):
                return True

        return False

    def get_queryset_record_count(
        self, queryset: Any, paginator: Any | None = None
    ) -> int:
        """
        Return the total number of records represented by the filtered queryset.
        """
        if paginator is not None:
            return int(paginator.count)

        count_method = getattr(queryset, "count", None)
        if callable(count_method):
            try:
                return int(count_method())
            except TypeError:
                # Some non-queryset iterables expose count(value) instead.
                pass

        return len(queryset)

    def get_record_count_context(
        self,
        queryset: Any,
        filterset: Any | None = None,
        page_obj: Any | None = None,
        paginator: Any | None = None,
    ) -> dict[str, Any]:
        """
        Build context for the optional record-count status line shown above the table.
        """
        total = self.get_queryset_record_count(queryset, paginator=paginator)

        if page_obj is not None and total > 0:
            start = page_obj.start_index()
            end = page_obj.end_index()
        else:
            start = 0
            end = 0

        return {
            "show_record_count": self.get_show_record_count(),
            "record_count_total": total,
            "record_count_start": start,
            "record_count_end": end,
            "record_count_has_active_filters": self.has_active_filters(filterset),
        }

    def list(self, request, *args, **kwargs):
        """
        Handle GET requests for list view, including filtering and pagination.
        """
        queryset = self.get_queryset()
        self.validate_list_fields_against_queryset(self.fields, queryset)
        validate_column_value_formats = getattr(
            self,
            "_validate_column_value_formats_against_queryset",
            None,
        )
        if callable(validate_column_value_formats):
            validate_column_value_formats(queryset)
        filterset = self.get_filterset(queryset)
        if filterset is not None:
            queryset = filterset.qs
        queryset = self._apply_queryset_sorting(queryset)

        if not self.allow_empty and not queryset.exists():
            raise Http404

        list_column_state = None
        list_options_url = None
        list_column_state_builder = getattr(self, "build_list_column_state", None)
        if callable(list_column_state_builder):
            list_column_state = list_column_state_builder(queryset=queryset)
            if getattr(list_column_state, "enabled", False):
                endpoint_name_getter = getattr(
                    self,
                    "get_list_options_endpoint_name",
                    None,
                )
                if callable(endpoint_name_getter):
                    list_options_url = self.safe_reverse(endpoint_name_getter())

        paginate_by = self.get_paginate_by()
        corrected_url = None
        if paginate_by is None:
            # Unpaginated response
            self.object_list = queryset
            record_count_context = self.get_record_count_context(
                queryset=queryset,
                filterset=filterset,
            )
            context = self.get_context_data(
                page_obj=None,
                is_paginated=False,
                paginator=None,
                filterset=filterset,
                filtered_queryset=queryset,
                sort=request.GET.get("sort", ""),  # Add sort to context
                use_htmx=self.get_use_htmx(),
                request=request,
                list_column_state=list_column_state,
                list_options_url=list_options_url,
                **record_count_context,
            )
        else:
            # Paginated response
            page = self.paginate_queryset(queryset, paginate_by)
            corrected_page = getattr(self, "_corrected_page_number", None)
            if corrected_page is not None:
                query = request.GET.copy()
                query[self.page_kwarg] = str(corrected_page)
                corrected_url = f"{request.path}?{build_navigation_query_string(query)}"
                if not request.htmx:
                    return HttpResponseRedirect(corrected_url)
            self.object_list = page.object_list
            record_count_context = self.get_record_count_context(
                queryset=queryset,
                filterset=filterset,
                page_obj=page,
                paginator=page.paginator,
            )
            context = self.get_context_data(
                page_obj=page,
                is_paginated=page.has_other_pages(),
                paginator=page.paginator,
                filterset=filterset,
                filtered_queryset=queryset,
                sort=request.GET.get("sort", ""),  # Add sort to context
                use_htmx=self.get_use_htmx(),
                request=request,
                list_column_state=list_column_state,
                list_options_url=list_options_url,
                **record_count_context,
            )

        response = self.render_to_response(context)
        if corrected_url is not None:
            # HTMX gives the push header priority over the replace header.
            del response["HX-Push-Url"]
            response["HX-Replace-Url"] = corrected_url
        return response

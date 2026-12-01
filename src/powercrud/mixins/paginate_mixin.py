from django.core.paginator import InvalidPage
from django.http import Http404
from django.utils.translation import gettext as _

from .config_mixin import resolve_config


class PaginateMixin:
    """
    Provides pagination functionality for powercrud views.
    """

    def _get_fallback_page_size(self):
        """Return the configured default page size for invalid requests."""
        return resolve_config(self).paginate_by

    def _get_explicit_page_size_options(self):
        """Return normalized explicit page-size options, or None for legacy mode."""
        configured_options = resolve_config(self).page_size_options
        if configured_options is None:
            return None
        return sorted(
            {
                int(size)
                for size in configured_options
                if type(size) is int and size > 0
            }
        )

    def get_paginate_by(self):
        """Override of parent method to enable dealing with user-specified
        page size set on screen.
        """
        cfg = resolve_config(self)
        explicit_options = self._get_explicit_page_size_options()
        page_size = self.request.GET.get("page_size")
        if page_size == "all":
            if cfg.page_size_all_enabled is not False:
                return None  # disables pagination, returns all records
            return self._get_fallback_page_size()
        try:
            requested_size = int(page_size)
        except (TypeError, ValueError):
            return self._get_fallback_page_size()
        if requested_size <= 0:
            return self._get_fallback_page_size()
        if explicit_options is not None and requested_size not in explicit_options:
            return self._get_fallback_page_size()
        return requested_size

    def get_page_size_options(self):
        cfg = resolve_config(self)
        explicit_options = self._get_explicit_page_size_options()
        if explicit_options is not None:
            return [str(size) for size in explicit_options]

        standard_sizes = [5, 10, 15, 20, 25, 50, 100]
        default = cfg.paginate_by
        options = []
        for size in sorted(
            set(
                standard_sizes
                + ([default] if default and default not in standard_sizes else [])
            )
        ):
            if size is not None:
                options.append(str(size))  # convert to string here!
        return options

    def paginate_queryset(self, queryset, page_size):
        """Reset for filter changes and recover stale query-string pages."""
        self._corrected_page_number = None
        if getattr(self, "_reset_pagination", False):
            original_query = self.request.GET
            self.request.GET = original_query.copy()
            self.request.GET["page"] = "1"
            delattr(self, "_reset_pagination")
            try:
                return super().paginate_queryset(queryset, page_size)
            finally:
                self.request.GET = original_query

        if self.kwargs.get(self.page_kwarg):
            return super().paginate_queryset(queryset, page_size)
        try:
            requested_page = int(self.request.GET.get(self.page_kwarg))
        except (TypeError, ValueError):
            return super().paginate_queryset(queryset, page_size)
        if requested_page < 1:
            return super().paginate_queryset(queryset, page_size)

        paginator = self.get_paginator(queryset, page_size)
        last_page = paginator.num_pages
        page_number = min(requested_page, last_page) if last_page else requested_page
        try:
            page = paginator.page(page_number)
        except InvalidPage as exc:
            raise Http404(_("Invalid page (%s): %s") % (page_number, str(exc))) from exc
        if page_number != requested_page:
            self._corrected_page_number = page_number
        return page

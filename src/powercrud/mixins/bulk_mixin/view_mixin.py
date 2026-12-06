import json
from typing import Any, Dict, List, Optional

from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import render
from django.core.exceptions import SuspiciousOperation, ValidationError
from django.conf import settings
from django.db import models

from powercrud.conf import get_powercrud_setting
from powercrud.logging import get_logger
from powercrud.template_packs import (
    BULK_SELECTION_REVIEW_FALLBACK,
    BULK_SELECTION_REVIEW_FRAGMENT,
)
from ..config_mixin import get_template_candidates, get_template_name, resolve_config
from ..row_decision import decide_row

log = get_logger(__name__)


class ViewMixin:
    """
    Provides view handling functionality for bulk operations.
    Handles context preparation, bulk edit form display, and form processing.
    """

    def _bulk_requires_guarded_worker(self):
        """Keep synchronous fallback from bypassing a deployed write guard policy."""
        if not getattr(settings, "TASK_COORDINATOR_GUARDED_HANDOVER", {}):
            return False
        from task_coordinator.write_protection import guarded_handover_alias

        return guarded_handover_alias(self.get_async_manager().get_coordination_config()) is not None

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        """
        Add bulk selection context to the template rendering data.

        IMPORTANT: This method participates in Django's Method Resolution Order (MRO) chain.
        It calls super().get_context_data(**kwargs) to receive context from earlier mixins
        (like UrlMixin which provides URLs, HTMX settings, etc.), then adds bulk-specific
        context for selection state and page-level selection tracking.

        MRO Context Flow: UrlMixin (URLs/settings) → Other mixins → ViewMixin (bulk selection)
        The final context contains both URL-related data AND bulk selection state, allowing
        templates to render both navigation links and selection checkboxes/counts properly.

        This method was extracted from the original monolithic BulkMixin during refactoring
        and works in conjunction with SelectionMixin (handles session storage) and other
        bulk mixins via the composite BulkMixin pattern.

        Args:
            **kwargs: Additional keyword arguments passed through the MRO chain.

        Returns:
            dict: Extended context with bulk selection data added to parent context.
        """
        filtered_queryset = kwargs.pop("filtered_queryset", None)
        context = super().get_context_data(**kwargs)
        selection_controls_getter = getattr(self, "get_selection_controls_enabled", None)
        bulk_edit_getter = getattr(self, "get_bulk_edit_enabled", None)
        enable_selection_controls = (
            selection_controls_getter()
            if callable(selection_controls_getter)
            else bulk_edit_getter()
            if callable(bulk_edit_getter)
            else False
        )
        selected_ids = (
            self.get_selected_ids_from_session(self.request)
            if enable_selection_controls
            else []
        )
        context["enable_selection_controls"] = enable_selection_controls
        context["enable_bulk_update"] = self.get_bulk_update_enabled()
        context["selected_ids"] = selected_ids
        context["selected_count"] = len(selected_ids)
        # Determine if all items on the current page are selected
        # This requires object_list to be available in context
        if "object_list" in context:
            current_page_ids = set(str(obj.pk) for obj in context["object_list"])
            all_selected_on_page = current_page_ids.issubset(set(selected_ids))
            some_selected_on_page = bool(
                current_page_ids.intersection(set(selected_ids))
            )
            context["all_selected"] = all_selected_on_page and len(current_page_ids) > 0
            context["some_selected"] = (
                some_selected_on_page and not all_selected_on_page
            )
        else:
            context["all_selected"] = False
            context["some_selected"] = False

        bulk_meta_enabled = (
            enable_selection_controls
            and resolve_config(self).show_bulk_selection_meta is not False
        )
        context["show_bulk_selection_meta"] = False
        context["show_select_all_matching"] = False
        context["show_select_all_matching_limit"] = False
        context["select_all_matching_count"] = 0
        context["select_all_matching_action_count"] = 0
        context["select_all_matching_label"] = ""
        context["bulk_selection_meta_message"] = ""
        bulk_cap_getter = getattr(self, "get_bulk_max_selected_records", None)
        if callable(bulk_cap_getter):
            context["bulk_max_selected_records"] = bulk_cap_getter()
        else:
            context["bulk_max_selected_records"] = get_powercrud_setting(
                "BULK_MAX_SELECTED_RECORDS", 1000
            )

        if filtered_queryset is not None and bulk_meta_enabled and selected_ids:
            filtered_total = context.get("record_count_total")
            if filtered_total is None:
                filtered_total = filtered_queryset.count()
            filtered_selected_count = (
                filtered_queryset.filter(pk__in=selected_ids).count()
                if selected_ids
                else 0
            )
            additional_filtered_count = max(0, filtered_total - filtered_selected_count)
            remaining_capacity = max(
                0, context["bulk_max_selected_records"] - len(selected_ids)
            )
            action_count = min(additional_filtered_count, remaining_capacity)

            context["select_all_matching_count"] = filtered_total
            context["select_all_matching_action_count"] = action_count

            if additional_filtered_count > 0 and action_count > 0:
                if action_count >= additional_filtered_count:
                    context["select_all_matching_label"] = (
                        f"Select all {filtered_total} matching records"
                    )
                else:
                    if filtered_selected_count == 0:
                        context["select_all_matching_label"] = (
                            f"Add up to {action_count} from {filtered_total} matching records"
                        )
                    else:
                        context["select_all_matching_label"] = (
                            f"Add {action_count} more from {filtered_total} matching records"
                        )
                context["show_select_all_matching"] = True
                context["show_bulk_selection_meta"] = True
            elif additional_filtered_count > 0 and remaining_capacity == 0:
                context["show_select_all_matching_limit"] = True
                context["show_bulk_selection_meta"] = True
                context["bulk_selection_meta_message"] = (
                    f"Selection limit reached ({context['bulk_max_selected_records']} records)"
                )
        return context

    def get_bulk_form_component_context(self) -> Dict[str, Any]:
        """Return model-first focused candidates for bulk form rendering."""
        focused_paths_getter = getattr(
            self, "get_focused_component_template_paths", None
        )
        if not callable(focused_paths_getter):
            return {}
        return {
            "bulk_form_template_paths": focused_paths_getter("bulk_form"),
            "bulk_fields_template_paths": focused_paths_getter("bulk_fields"),
            "bulk_outcomes_template_paths": focused_paths_getter("bulk_outcomes"),
        }

    def _render_bulk_edit_error(
        self, request, template_errors: str, error_message: str
    ) -> HttpResponse:
        """
        Render the standard bulk-edit error partial.

        Args:
            request: Current HTTP request.
            template_errors: Base template path for bulk-edit error partials.
            error_message: Human-readable error to show in the modal.

        Returns:
            HttpResponse: Rendered bulk-edit error partial.
        """
        return render(
            request,
            f"{template_errors}#bulk_edit_error",
            {"error": error_message, **self.get_bulk_form_component_context()},
        )

    def _validate_bulk_fields_to_update(
        self, *, fields_to_update: List[str], bulk_fields: List[str]
    ) -> List[str]:
        """
        Return any submitted bulk-update fields that are not configured.

        Args:
            fields_to_update: Field names submitted by the client.
            bulk_fields: Field names configured as bulk-editable for the view.

        Returns:
            list[str]: Invalid submitted field names, preserving request order.
        """
        allowed_fields = set(bulk_fields)
        return [field for field in fields_to_update if field not in allowed_fields]

    def _handle_bulk_permission_denied(self, request, operation: str) -> HttpResponse:
        """
        Return a permission-denied response for a PowerCRUD-owned bulk operation.
        """
        handler = getattr(self, "handle_power_permission_denied", None)
        if callable(handler):
            return handler(request, operation)
        return HttpResponseForbidden(f"{operation} is not permitted.")

    def bulk_edit(self, request, *args, **kwargs) -> HttpResponse:
        """
        Handle GET and POST requests for bulk editing.

        GET: Return a form for bulk editing selected objects.
        POST: Process the form and update selected objects.

        Args:
            request: The HTTP request object.
            *args: Variable length argument list.
            **kwargs: Arbitrary keyword arguments.

        Returns:
            HttpResponse: The response containing the form or processing result.
        """
        self.request = request
        cfg = resolve_config(self)
        template_name = get_template_name(cfg, "bulk_edit_form.html#full_form")
        template_errors = get_template_name(cfg, "partial/bulk_edit_errors.html")
        # Ensure HTMX is being used for both GET and POST
        if not hasattr(request, "htmx"):
            return HttpResponseBadRequest("Bulk edit only supported via HTMX requests.")

        # Get selected IDs from the request
        selected_ids = []
        try:
            selected_ids = request.POST.getlist(
                "selected_ids[]"
            ) or request.GET.getlist("selected_ids[]")

            if not selected_ids:
                # If no IDs provided via POST/GET, try to get from session first
                selected_ids = self.get_selected_ids_from_session(request)

                if not selected_ids:
                    # If still no IDs, try to get from JSON body
                    try:
                        if request.body and request.content_type == "application/json":
                            data = json.loads(request.body)
                            selected_ids = data.get("selected_ids", [])
                    except Exception:
                        pass
                    # If still no IDs, check for individual selected_ids parameters (without [])
                    if not selected_ids:
                        selected_ids = request.POST.getlist(
                            "selected_ids"
                        ) or request.GET.getlist("selected_ids")
        except SuspiciousOperation as e:
            log.error(f"SuspiciousOperation during bulk edit parameter retrieval: {e}")
            return self._render_bulk_edit_error(
                request,
                template_errors,
                "Too many items selected for bulk edit. Please select fewer items or contact your administrator to increase DATA_UPLOAD_MAX_NUMBER_FIELDS.",
            )
        except Exception as e:
            log.error(f"Unexpected error during bulk edit parameter retrieval: {e}")
            return self._render_bulk_edit_error(
                request,
                template_errors,
                f"An unexpected error occurred: {e}",
            )

        # If still no IDs, return an error
        if not isinstance(selected_ids, (list, tuple)):
            selected_ids = [selected_ids]
        if not selected_ids:
            return self._render_bulk_edit_error(
                request,
                template_errors,
                "No items selected for bulk edit.",
            )
        pk_field = self.model._meta.pk
        normalized = set()
        unavailable = set()
        for value in selected_ids:
            try:
                if isinstance(value, (bool, list, dict, float)) or value is None:
                    raise ValueError("Invalid selection value")
                normalized.add(pk_field.to_python(value))
            except (ValidationError, ValueError, TypeError, OverflowError):
                unavailable.add(str(value))

        scoped = self.get_queryset()
        rows = {}
        for obj in scoped.filter(pk__in=normalized):
            rows.setdefault(obj.pk, obj)
        missing = normalized.difference(rows)
        if unavailable or missing:
            unavailable_count = len(unavailable) + len(missing)
            unavailable.update(map(str, missing))
            saved = self.get_selected_ids_from_session(request)
            retained = []
            for value in saved:
                if str(value) in unavailable:
                    continue
                try:
                    if pk_field.to_python(value) in missing:
                        continue
                except (ValidationError, ValueError, TypeError, OverflowError):
                    pass
                retained.append(value)
            self.save_selected_ids_to_session(request, retained)
            total = len(normalized) + unavailable_count - len(missing)
            message = (
                f"{unavailable_count} of the {total} selected records are no longer "
                "available. They have been removed from your selection."
            )
            if not rows:
                message += " No selected records remain."
            response = render(
                request,
                [
                    *get_template_candidates(cfg, BULK_SELECTION_REVIEW_FRAGMENT),
                    BULK_SELECTION_REVIEW_FALLBACK,
                ],
                {
                    "error": message,
                    "review_ids": list(map(str, rows)),
                    **self.get_selection_status_context(request, retained),
                },
            )
            response["HX-Trigger-After-Swap"] = '{"refreshTable": true}'
            return response

        selected_ids = list(rows)
        # Use the scoped objects for policy and preserve a queryset for persistence.
        scoped_ids = scoped.filter(pk__in=selected_ids).order_by().values("pk")
        queryset = self.model._base_manager.using(scoped.db).filter(pk__in=scoped_ids)

        # Get bulk fields (fields that can be bulk edited)
        bulk_fields = cfg.bulk_fields or []
        bulk_update_configured = self.get_bulk_update_configured()
        bulk_delete_configured = self.get_bulk_delete_configured()
        if not bulk_update_configured and not bulk_delete_configured:
            return self._render_bulk_edit_error(
                request,
                template_errors,
                "No fields configured for bulk editing.",
            )

        if request.method == "POST" and "bulk_submit" in request.POST:
            self._bulk_scoped_rows = rows
            try:
                return self.bulk_edit_process_post(request, queryset, bulk_fields, selected_ids)
            finally:
                self._bulk_scoped_rows = None

        enable_bulk_update = self.get_bulk_update_enabled()
        enable_bulk_delete = self.get_bulk_delete_enabled()
        if not enable_bulk_update and not enable_bulk_delete:
            return self._handle_bulk_permission_denied(request, "bulk")

        # Check for conflicts before showing the form
        if not self._bulk_requires_guarded_worker() and self.get_conflict_checking_enabled() and self._check_for_conflicts(
            selected_ids
        ):
            return self._render_async_conflict(request, template_errors, selected_ids)

        # Prepare context for the form
        context = {
            "selected_ids": [
                str(pk) for pk in queryset.values_list("pk", flat=True)
            ],  # Ensure selected_ids in context reflect the actual queryset
            "selected_count": len(selected_ids),
            "bulk_fields": bulk_fields if enable_bulk_update else [],
            "enable_bulk_update": enable_bulk_update,
            "enable_bulk_delete": enable_bulk_delete,
            "enable_bulk_edit": self.get_bulk_edit_enabled(),
            "enable_selection_controls": self.get_selection_controls_enabled(),
            "model": self.model,
            "model_name": self.model.__name__.lower()
            if hasattr(self.model, "__name__")
            else "",
            "model_name_plural": self.model._meta.verbose_name_plural,
            "queryset": queryset,
            "field_info": self._get_bulk_field_info(bulk_fields),
            "storage_key": self.get_storage_key(),
            "original_target": self.get_original_target(),
            **self.get_bulk_form_component_context(),
            **self.get_modal_context(),
        }
        # Render the bulk edit form
        # log.debug(f"bulk_edit: template_name = {template_name}")
        response = render(request, template_name, context)
        return response

    def _render_async_conflict(self, request, template_errors, selected_ids):
        """Render the standard bulk conflict notice."""
        return render(
            request,
            f"{template_errors}#bulk_edit_conflict",
            {
                "conflict_detected": True,
                "conflict_message": f"Another bulk operation is already running on {self.model._meta.verbose_name_plural}. Please try again later.",
                "selected_count": len(selected_ids),
                "model_name_plural": self.model._meta.verbose_name_plural,
                **self.get_bulk_form_component_context(),
            },
        )

    def bulk_edit_process_post(
        self,
        request,
        queryset: models.QuerySet,
        bulk_fields: List[str],
        selected_ids: Optional[List[str]] = None,
    ) -> HttpResponse:
        """
        Process the POST logic for bulk editing. Handles deletion and updates with atomicity.

        On success: returns an empty response and sets HX-Trigger for the main page to refresh the list.
        On error: re-renders the form with errors.

        Args:
            request: The HTTP request object.
            queryset: QuerySet of objects to process.
            bulk_fields: List of fields available for bulk editing.
            selected_ids: List of selected IDs (optional, defaults to None).

        Returns:
            HttpResponse: Success response or error form rendering.
        """
        self.request = request
        cfg = resolve_config(self)
        template_errors = get_template_name(cfg, "partial/bulk_edit_errors.html")
        # extract necessary data from the request
        delete_selected = request.POST.get("delete_selected")
        if delete_selected:
            if not self.get_bulk_delete_enabled():
                return self._handle_bulk_permission_denied(request, "bulk delete")
        elif not self.get_bulk_update_enabled():
            return self._handle_bulk_permission_denied(request, "bulk update")

        operation = "delete" if delete_selected else "update"
        scoped_rows = getattr(self, "_bulk_scoped_rows", None)
        objects = scoped_rows.values() if scoped_rows is not None else queryset
        blocked = [
            decision
            for obj in objects
            if not (decision := decide_row(self, request, obj, operation)).allowed
        ]
        if blocked:
            reasons = dict.fromkeys(str(item.reason) for item in blocked if item.reason)
            message = f"{len(blocked)} selected records do not allow this action."
            if reasons:
                message += " " + " ".join(reasons)
            return self._render_bulk_edit_error(request, template_errors, message)

        field_info = self._get_bulk_field_info(bulk_fields) if not delete_selected else {}
        fields_to_update = request.POST.getlist("fields_to_update")
        invalid_fields = self._validate_bulk_fields_to_update(
            fields_to_update=fields_to_update,
            bulk_fields=bulk_fields,
        )
        if invalid_fields:
            invalid_field_list = ", ".join(invalid_fields)
            log.warning(
                "Rejected bulk edit request for %s due to invalid submitted fields: %s",
                self.__class__.__name__,
                invalid_field_list,
            )
            return self._render_bulk_edit_error(
                request,
                template_errors,
                f"Bulk edit request contained invalid fields: {invalid_field_list}.",
            )
        field_data = []
        for field in fields_to_update:
            info = field_info.get(field, {})
            value = request.POST.get(field)

            # Extract M2M-specific data if this is an M2M field
            m2m_action = None
            m2m_values = []
            if info.get("is_m2m"):
                m2m_action = request.POST.get(f"{field}_action", "replace")
                m2m_values = request.POST.getlist(field)

            if not delete_selected:
                model_field = self.model._meta.get_field(field)
                if model_field.is_relation:
                    allowed = info.get("allowed_relation_values", set())
                    if model_field.many_to_many:
                        valid = bool(info) and all(item in allowed for item in m2m_values)
                    else:
                        valid = bool(info) and (
                            value in allowed
                            or (model_field.null and value in ("null", ""))
                        )
                    if not valid:
                        return self._render_bulk_edit_error(
                            request, template_errors,
                            f"Choose an available value for {model_field.verbose_name}.",
                        )

            field_data.append(
                {
                    "field": field,
                    "value": value,
                    "info": info,
                    "m2m_action": m2m_action,
                    "m2m_values": m2m_values,
                }
            )

        if self.get_conflict_checking_enabled() and self._check_for_conflicts(selected_ids):
            return self._render_async_conflict(request, template_errors, selected_ids)

        # log.debug(f"Processing bulk edit for {len(selected_ids)} selected records")
        if delete_selected:
            # check if should process asynchronously
            if self.should_process_async(len(selected_ids)):
                # log.debug(
                #     f"Processing bulk delete asynchronously for {len(selected_ids)} records."
                # )
                return self._handle_async_bulk_operation(
                    request,
                    selected_ids,
                    delete_selected,
                    bulk_fields,
                    fields_to_update,
                    field_data=[],
                )

            # Synchronous processing
            if self._bulk_requires_guarded_worker():
                return self._render_bulk_edit_error(request, template_errors, "This bulk operation requires a guarded background worker.")
            result = self._perform_bulk_delete(queryset)
            errors = result.get("errors", [])
            deleted_count = result.get("success_records", 0)

            # Handle response based on errors
            if errors:
                context = {
                    "errors": errors,
                    "selected_ids": [
                        str(pk) for pk in queryset.values_list("pk", flat=True)
                    ],  # Ensure selected_ids in context reflect the actual queryset
                    "selected_count": queryset.count(),
                    "bulk_fields": bulk_fields if self.get_bulk_update_enabled() else [],
                    "enable_bulk_update": self.get_bulk_update_enabled(),
                    "enable_bulk_delete": self.get_bulk_delete_enabled(),
                    "enable_bulk_edit": self.get_bulk_edit_enabled(),
                    "enable_selection_controls": self.get_selection_controls_enabled(),
                    "model": self.model,
                    "model_name": self.model.__name__.lower()
                    if hasattr(self.model, "__name__")
                    else "",
                    "model_name_plural": self.model._meta.verbose_name_plural,
                    "queryset": queryset,
                    "field_info": field_info,
                    "storage_key": self.get_storage_key(),
                    "original_target": self.get_original_target(),
                    **self.get_bulk_form_component_context(),
                    **self.get_modal_context(),
                }
                response = render(
                    request, get_template_name(cfg, "bulk_edit_form.html"), context
                )

                # Use formError trigger and include showModal to ensure the modal stays open
                modal_id = self.get_modal_id()[1:]  # Remove the # prefix
                response["HX-Trigger"] = json.dumps(
                    {
                        "formError": True,
                        "showModal": modal_id,
                    }
                )

                # Make sure the response targets the modal content
                response["HX-Retarget"] = self.get_modal_target()
                # log.debug(f"bulk delete errors: {errors}")
                # log.debug(
                #     f"BulkMixin: bulk_edit_process_post (DELETE ERROR) - Returning response of type {type(response)}"
                # )
                # log.debug(
                #     f"BulkMixin: bulk_edit_process_post (DELETE ERROR) - Response content (first 500 chars): {response.content.decode('utf-8')[:500]}"
                # )
                # log.debug(
                #     f"BulkMixin: bulk_edit_process_post (DELETE ERROR) - Response headers: {response.headers}"
                # )
                return response

            else:  # no errors
                self.remove_processed_selection(request, selected_ids)
                response = HttpResponse("")
                response["HX-Trigger"] = json.dumps(
                    {"bulkEditSuccess": True, "refreshTable": True}
                )
                # log.debug(f"Bulk edit: Deleted {deleted_count} objects successfully.")
                # log.debug(
                #     f"BulkMixin: bulk_edit_process_post (DELETE SUCCESS) - Returning response of type {type(response)}"
                # )
                # log.debug(
                #     f"BulkMixin: bulk_edit_process_post (DELETE SUCCESS) - Response content: {response.content.decode('utf-8')}"
                # )
                # log.debug(
                #     f"BulkMixin: bulk_edit_process_post (DELETE SUCCESS) - Response headers: {response.headers}"
                # )
                return response

        # Bulk Update Logic
        # Check whether async processing required
        if self.should_process_async(len(selected_ids)):
            # log.debug(
            #     f"Processing bulk update asynchronously for {len(selected_ids)} records."
            # )
            return self._handle_async_bulk_operation(
                request,
                selected_ids,
                delete_selected,  # This will be None/False
                bulk_fields,
                fields_to_update,
                field_data,
            )
        if self._bulk_requires_guarded_worker():
            return self._render_bulk_edit_error(request, template_errors, "This bulk operation requires a guarded background worker.")
        from .operation_mixin import OperationMixin

        if (
            self._database_bulk_manager(None) is not None
            and type(self).persist_bulk_update is not OperationMixin.persist_bulk_update
            and not getattr(self, "database_cooperating_bulk_persistence", False)
        ):
            return self._render_bulk_edit_error(request, template_errors, "Custom bulk persistence requires a cooperating database write guard.")
        result = self.persist_bulk_update(
            queryset=queryset,
            fields_to_update=fields_to_update,
            field_data=field_data,
        )
        errors = result.get("errors", [])
        updated_count = result.get("success_records", 0)

        # Check if there were any errors during the update process
        # log.debug(f"Bulk edit update errors: {errors}")
        if errors:
            context = {
                "errors": errors,
                "selected_ids": [
                    str(pk) for pk in queryset.values_list("pk", flat=True)
                ],  # Ensure selected_ids in context reflect the actual queryset
                "selected_count": queryset.count(),
                "bulk_fields": bulk_fields if self.get_bulk_update_enabled() else [],
                "enable_bulk_update": self.get_bulk_update_enabled(),
                "enable_bulk_delete": self.get_bulk_delete_enabled(),
                "enable_bulk_edit": self.get_bulk_edit_enabled(),
                "enable_selection_controls": self.get_selection_controls_enabled(),
                "model": self.model,
                "model_name": self.model.__name__.lower()
                if hasattr(self.model, "__name__")
                else "",
                "model_name_plural": self.model._meta.verbose_name_plural,
                "queryset": queryset,
                "field_info": field_info,
                "storage_key": self.get_storage_key(),
                "original_target": self.get_original_target(),
                **self.get_bulk_form_component_context(),
                **self.get_modal_context(),
            }
            response = render(
                request, get_template_name(cfg, "bulk_edit_form.html"), context
            )

            # Use the same error handling as for delete errors
            modal_id = self.get_modal_id()[1:]  # Remove the # prefix
            response["HX-Trigger"] = json.dumps(
                {
                    "formError": True,
                    "showModal": modal_id,
                }
            )

            # Make sure the response targets the modal content
            response["HX-Retarget"] = self.get_modal_target()
            # log.debug(f"Returning error response with {len(errors)} errors")
            # log.debug(
            #     f"BulkMixin: bulk_edit_process_post (UPDATE ERROR) - Returning response of type {type(response)}"
            # )
            # log.debug(
            #     f"BulkMixin: bulk_edit_process_post (UPDATE ERROR) - Response content (first 500 chars): {response.content.decode('utf-8')[:500]}"
            # )
            # log.debug(
            #     f"BulkMixin: bulk_edit_process_post (UPDATE ERROR) - Response headers: {response.headers}"
            # )
            return response

        else:  # Success case (no errors)
            self.remove_processed_selection(request, selected_ids)
            response = HttpResponse("")
            response["HX-Trigger"] = json.dumps(
                {"bulkEditSuccess": True, "refreshTable": True}
            )
            # log.debug(f"Bulk edit: Updated {updated_count} objects successfully.")
            return response

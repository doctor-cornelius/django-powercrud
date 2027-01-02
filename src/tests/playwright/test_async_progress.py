import json
from urllib.parse import parse_qs, urlparse

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect

from django.template.loader import render_to_string
from django.urls import reverse

from powercrud.template_packs import get_configured_template_pack
from sample.models import AsyncTaskRecord


pytestmark = [
    pytest.mark.playwright,
    pytest.mark.django_db,
    pytest.mark.usefixtures("sample_manager_page"),
]


def _observation(status="unknown", *, terminal=False, reason="cache unavailable", **extra):
    return {
        "status": status,
        "terminal": terminal,
        "reason": reason,
        "progress": "Checking task status…",
        "task_name": "browser-task",
        "outcome": None,
        "polling_stopped": False,
        **extra,
    }


def test_unknown_status_stops_after_budget_and_manual_refresh_recovers(
    page, live_server, sample_async_task_record
):
    AsyncTaskRecord.objects.filter(pk=sample_async_task_record.pk).update(
        status=AsyncTaskRecord.STATUS.PENDING,
    )
    page.clock.install()
    task_url = reverse(
        "sample:async-dashboard-detail", kwargs={"pk": sample_async_task_record.pk}
    )
    endpoint = reverse("powercrud:async_progress")
    seen_elapsed = []
    exhausted = False

    def progress(route):
        nonlocal exhausted
        request = route.request
        params = parse_qs(urlparse(request.url).query)
        elapsed = int(params.get("unknown_elapsed_ms", ["0"])[0])
        seen_elapsed.append(elapsed)
        if exhausted:
            route.fulfill(
                status=286,
                content_type="application/json",
                body=json.dumps(
                    _observation(
                        "success", terminal=True, reason=None, outcome={"message": "Done"}
                    )
                ),
            )
        elif elapsed < 30000:
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(_observation()),
            )
        else:
            exhausted = True
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(_observation(polling_stopped=True)),
            )

    page.route(f"**{endpoint}**", progress)
    page.goto(f"{live_server.url}{task_url}")
    status = page.locator("[data-powercrud-async-progress]")
    expect(status).to_contain_text("Checking task status")

    page.clock.fast_forward(31000)
    expect(status).to_contain_text("Status currently unavailable")
    expect(status.get_by_role("button", name="Refresh status")).to_be_visible()
    assert max(seen_elapsed) >= 30000

    status.get_by_role("button", name="Refresh status").click()
    expect(page.locator("[data-powercrud-async-progress]")).to_contain_text("Done")


def test_partial_bulk_result_refreshes_without_success_event(
    page, live_server, sample_async_task_record
):
    AsyncTaskRecord.objects.filter(pk=sample_async_task_record.pk).update(
        status=AsyncTaskRecord.STATUS.PENDING,
    )
    page.clock.install()
    task_url = reverse(
        "sample:async-dashboard-detail", kwargs={"pk": sample_async_task_record.pk}
    )
    endpoint = reverse("powercrud:async_progress")

    def progress(route):
        page.evaluate(
            """() => {
                if (document.querySelector('[data-powercrud-bulk-outcome="queued"]')) return;
                const root = document.querySelector('[data-powercrud-async-progress]');
                const bulk = document.createElement('div');
                bulk.dataset.powercrudBulkOutcome = 'queued';
                bulk.innerHTML = '<h2 id="async-status-heading">Queued</h2>';
                root.before(bulk);
                window.__bulkSuccesses = 0;
                window.__tableRefreshes = 0;
                document.body.addEventListener('bulkEditSuccess', () => window.__bulkSuccesses++);
                document.body.addEventListener('refreshTable', () => window.__tableRefreshes++);
            }"""
        )
        route.fulfill(
            status=286,
            content_type="application/json",
            body=json.dumps(
                _observation(
                    "failed",
                    terminal=True,
                    reason=None,
                    task_name="partial-task",
                    outcome={
                        "business_status": "partial",
                        "processed_count": 1,
                        "total_count": 2,
                        "message": "One item changed",
                    },
                )
            ),
        )

    page.route(f"**{endpoint}**", progress)
    page.goto(f"{live_server.url}{task_url}")
    expect(page.locator("[data-powercrud-async-progress]")).to_contain_text(
        "One item changed"
    )
    assert page.evaluate("window.__bulkSuccesses") == 0
    assert page.evaluate("window.__tableRefreshes") == 1

@pytest.mark.playwright_smoke
def test_job_title_opens_saved_failure_without_polling(page, async_task_records_url, sample_async_task_record):
    """A finished job can be identified and understood from history."""
    title = "Bulk edit bestseller on 2 books"
    AsyncTaskRecord.objects.filter(pk=sample_async_task_record.pk).update(
        display_title=title,
        status=AsyncTaskRecord.STATUS.FAILED,
        result_payload=json.dumps({
            "processed_count": 0,
            "total_count": 2,
            "value": {"operation": "update"},
            "errors": [["bestseller", [
                "Bulk Validation Sample Book refuses bulk bestseller promotion "
                "to demonstrate handled validation errors.",
            ]]],
        }),
    )
    page.goto(async_task_records_url)
    expect(page.locator("[data-powercrud-list-columns-trigger]")).to_be_visible()
    expect(page.get_by_role("columnheader", name="Requested by")).to_be_visible()
    page.get_by_role("link", name=title).click()
    expect(page.get_by_role("heading", name=title)).to_be_visible()
    expect(page.get_by_text(
        "No books changed. Bulk Validation Sample Book cannot be marked as a bestseller in a bulk edit.",
        exact=True,
    )).to_be_visible()
    expect(page.get_by_text("Task keyword arguments", exact=True)).to_be_hidden()
    expect(page.locator("[data-powercrud-async-progress]")).to_have_count(0)


def test_dashboard_offers_stop_for_the_current_attempt(page, async_task_records_url, sample_async_task_record):
    """Submit the authorized poll target from the dashboard progress view."""
    record = sample_async_task_record
    AsyncTaskRecord.objects.filter(pk=record.pk).update(status=AsyncTaskRecord.STATUS.IN_PROGRESS)
    target = {"execution": "dashboard-execution", "attempt": "dashboard-attempt"}
    next_observation = _observation(
        "in_progress", task_name=record.task_name, stop_target=target, progress=None,
        message="Preparing records for update…",
    )

    def progress(route):
        """Provide a running observation and verify the dashboard's Stop POST."""
        if route.request.method == "POST":
            body = parse_qs(route.request.post_data)
            assert body.get("task_name") == [record.task_name], "Stop must target the displayed job"
            assert body.get("execution") == [target["execution"]], "Stop must use the polled execution"
            assert body.get("attempt") == [target["attempt"]], "Stop must use the polled attempt"
            assert body.get("csrfmiddlewaretoken"), "The dashboard Stop must include a CSRF token"
            route.fulfill(json=_observation(lifecycle_status="stop_requested", stop_disposition="accepted"))
        else:
            route.fulfill(json=next_observation)

    page.route(f"**{reverse('powercrud:async_progress')}**", progress)
    location = urlparse(async_task_records_url)
    detail = reverse("sample:async-dashboard-detail", args=[record.pk])
    page.goto(f"{location.scheme}://{location.netloc}{detail}")
    panel = page.locator('[data-powercrud-async-progress="dashboard"]')
    expect(panel.get_by_text("Preparing records for update…")).to_be_visible()
    panel.get_by_role("button", name="Request stop").click()
    expect(panel.get_by_text("Stop requested. Waiting for the worker to stop.", exact=True)).to_be_visible()
    recovery_message = "The background job stopped responding. Checking whether any changes were saved."
    next_observation = _observation("unknown", lifecycle_status="recovery_pending", message=recovery_message)
    expect(panel.get_by_text(recovery_message, exact=True)).to_be_visible()
    failure_message = "The job stopped unexpectedly before finishing. No records were changed."
    next_observation = _observation("failed", terminal=True, reason="confirmed_rollback", message=failure_message, progress=None)
    expect(panel.get_by_text(failure_message, exact=True)).to_be_visible()


def test_bulk_success_stays_visible_until_dismissed(page, books_url, sample_books):
    """Keep the result readable and refresh the list when the dialog closes."""
    endpoint = reverse("powercrud:async_progress")
    pack = get_configured_template_pack()
    queued = render_to_string(
        f"{pack.template_namespace}/partial/bulk_outcomes.html",
        {"bulk_outcome": "queued", "task_name": "browser-task", "progress_url": endpoint},
    )

    def bulk_form(route):
        """Use the real form and return the queued fragment on submit."""
        if route.request.method == "POST":
            route.fulfill(body=queued, content_type="text/html")
        else:
            route.continue_()

    page.route("**/bulk-edit/", bulk_form)
    page.route(
        f"**{endpoint}**",
        lambda route: route.fulfill(
            status=286,
            json=_observation("success", terminal=True, outcome={"message": "Update completed"}),
        ),
    )
    page.goto(books_url)
    page.locator("input.row-select-checkbox").first.click()
    expect(page.locator("#selected-items-counter")).to_have_text("1")
    page.get_by_role("link", name="Bulk Edit", exact=False).click()
    modal = page.locator("#powercrudBaseModal")
    modal.locator("input.field-toggle[value='bestseller']").check()
    modal.locator("select[name='bestseller']").select_option("true")
    modal.get_by_role("button", name="Apply Changes").click()

    expect(modal.get_by_text("Update completed", exact=True)).to_be_visible()
    expect(modal.get_by_text("Your bulk operation is being processed in the background.")).to_be_hidden()
    close = modal.locator('[data-powercrud-bulk-outcome="queued"]').get_by_role("button", name="Close")
    with page.expect_request(lambda request: request.headers.get("x-filter-sort-request") == "true"):
        close.click()
    expect(modal).to_be_hidden()


@pytest.mark.parametrize("outcome", ["rollback", "commit", "failure"])
def test_request_stop_reports_the_transaction_result(page, books_url, sample_books, client, outcome, settings):
    """Use the actual modal, stop endpoint, reservation and database transaction."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from unittest.mock import patch
    from uuid import uuid4

    from django.contrib.auth import get_user_model
    from django.db import DEFAULT_DB_ALIAS, connections
    from django.middleware.csrf import get_token
    from django.test import RequestFactory

    from powercrud.async_manager import AsyncManager
    from powercrud.async_progress import requester
    from powercrud.task_coordinator.config import database_timing
    from powercrud.task_coordinator.database_execution import StopRequested, claim_execution, guarded_attempt, prepare_execution
    from powercrud.task_coordinator.database_resources import resource_key
    from powercrud.task_coordinator.models import Attempt, CoordinationLock
    from powercrud.task_coordinator.q2 import _finish_database_attempt
    from powercrud.task_coordinator.types import BusinessOutcome, ExecutionRef, TaskIdentity

    alias = DEFAULT_DB_ALIAS
    if connections[alias].vendor != "postgresql":
        pytest.skip("The browser stop test uses PostgreSQL write and Stop connections")
    settings.TASK_COORDINATOR_DATABASE_ALIAS = alias
    CoordinationLock.objects.get_or_create(pk=1)
    manager = AsyncManager()
    config = manager.get_coordination_config()
    commit_wins = outcome == "commit"
    task = uuid4().hex
    user = get_user_model().objects.get(pk=client.session["_auth_user_id"])
    execution = ExecutionRef(id=uuid4().hex, locator={
        "requester": requester(user), "lease_managed": True,
        "supports_rollback_evidence": True, "subject": {"operation": "update"},
    })
    identity = TaskIdentity(task, manager.get_manager_spec(), config.to_snapshot(), execution)
    model = type(sample_books[0])
    resource = model._meta.label_lower
    pk = sample_books[0].pk
    ready, resume = Event(), Event()

    def wait_for_post():
        """Hold the transaction until the browser has accepted the stop."""
        ready.set()
        assert resume.wait(15), "Browser did not request stop before the transaction deadline"

    def write():
        """Run the real transaction wrapper with a controlled before-commit pause."""
        connection = connections[DEFAULT_DB_ALIAS]
        commit = connection.commit

        def commit_after_post():
            """Pause after the wrapper's final checkpoint and before database commit."""
            wait_for_post()
            commit()

        result = failure = None
        try:
            try:
                with patch.object(connection, "commit", side_effect=commit_after_post if commit_wins else commit):
                    with guarded_attempt(alias, execution.id, attempt.pk):
                        model.objects.filter(pk=pk).update(bestseller=True)
                        if not commit_wins:
                            wait_for_post()
                        if outcome == "failure":
                            raise RuntimeError("Unrelated write failure")
            except StopRequested as error:
                failure = error
            except RuntimeError as error:
                if outcome != "failure":
                    raise
                failure = error
                result = BusinessOutcome("failed", errors=[str(error)])
            _finish_database_attempt({}, identity, manager, attempt, result, failure, False, 0)
            manager._q2_adapter.resume_database_completion(identity, attempt.pk)
        finally:
            connection.close()

    endpoint = reverse("powercrud:async_progress")
    request = RequestFactory().get(books_url)
    get_token(request)
    location = urlparse(books_url)
    page.context.add_cookies([{
        "name": settings.CSRF_COOKIE_NAME, "value": request.META["CSRF_COOKIE"],
        "url": f"{location.scheme}://{location.netloc}/",
    }])
    pack = get_configured_template_pack()
    queued = render_to_string(
        f"{pack.template_namespace}/partial/bulk_outcomes.html",
        {"bulk_outcome": "queued", "task_name": task, "progress_url": endpoint},
        request=request,
    )

    def bulk_form(route):
        """Insert the real queued template for the controlled worker."""
        if route.request.method == "POST":
            route.fulfill(body=queued, content_type="text/html")
        else:
            route.continue_()

    page.route("**/bulk-edit/", bulk_form)
    page.goto(books_url)
    page.locator("input.row-select-checkbox").first.click()
    page.get_by_role("link", name="Bulk Edit", exact=False).click()
    modal = page.locator("#powercrudBaseModal")
    modal.locator("input.field-toggle[value='bestseller']").check()
    modal.locator("select[name='bestseller']").select_option("true")
    prepare_execution(
        alias, namespace=config.key_namespace, identity=identity,
        keys={resource_key(manager.conflict_model_prefix, resource, pk)}, timing=database_timing(),
    )
    identity = manager.get_task_identity(task)

    def claim():
        """Claim the exact prepared execution before requesting Stop."""
        claimed = claim_execution(alias, execution.id, ttl=60, max_attempts=2)
        assert claimed is not None, "The prepared execution must admit one worker"
        return claimed

    if outcome == "rollback":
        def claim_before_cancel(route):
            """Let first claim win after the browser submits its queued target."""
            nonlocal attempt
            if route.request.method == "POST":
                assert parse_qs(route.request.post_data, keep_blank_values=True)["attempt"] == [""], (
                    "The first click must send the queued target"
                )
                attempt = claim()
            route.continue_()

        attempt = None
        pattern = f"**{endpoint}**"
        page.route(pattern, claim_before_cancel)
        modal.get_by_role("button", name="Apply Changes").click()
        modal.get_by_role("button", name="Request stop").click()
        notice = modal.get_by_text("The task had already started. Select Request stop again to stop it.")
        expect(notice).to_be_visible()
        page.unroute(pattern, claim_before_cancel)
        assert Attempt.objects.get(pk=attempt.pk).stopped_at is None, "The queued click must not stop the claimed attempt"
    else:
        attempt = claim()
        modal.get_by_role("button", name="Apply Changes").click()
    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(write)
        try:
            assert ready.wait(8), "Worker must reach the selected transaction checkpoint"
            with page.expect_response(lambda response: endpoint in response.url and response.request.method == "POST") as post:
                modal.get_by_role("button", name="Request stop").click()
            assert post.value.status == 200, "The real stop endpoint must accept the browser POST"
            expect(modal.get_by_text("Stop requested. Waiting for the worker to stop.", exact=True)).to_be_visible()
        finally:
            resume.set()
        work.result(timeout=10)
    heading = {"rollback": "Stopped", "commit": "Bulk Operation Completed", "failure": "Bulk Operation Failed"}
    expect(modal.get_by_role("heading", name=heading[outcome])).to_be_visible()
    assert model.objects.get(pk=pk).bestseller == commit_wins, "Saved rows must match the reported operation"
    assert not manager.check_conflict({resource: [pk]}), "All outcomes must release the matching reservation"
    assert claim_execution(alias, execution.id, ttl=60, max_attempts=2) is None, "Stop must block retries"
    if outcome == "failure":
        observation = manager.get_task_observation(task)
        assert observation["details"]["errors"] == ["Unrelated write failure"], "Keep the failure evidence"


def test_bulk_delete_recovers_disappearing_dashboard_page(page, async_task_records_url):
    """Refresh the dashboard after a cross-page deletion removes the current page."""
    records = AsyncTaskRecord.objects.bulk_create(
        [
            AsyncTaskRecord(
                task_name=f"pagination-task-{number}",
                display_title=f"Pagination task {number}",
                status=AsyncTaskRecord.STATUS.SUCCESS,
            )
            for number in range(1, 7)
        ]
    )
    page.goto(f"{async_task_records_url}?page_size=5&sort=job_label")
    results = page.locator("#filtered_results")
    counter = page.locator("#selected-items-counter")

    for count, record in enumerate(records[:2], start=1):
        with page.expect_response(
            f"{async_task_records_url}toggle-selection/{record.pk}/"
        ) as selection:
            row = results.get_by_role("row").filter(has_text=record.display_title)
            row.get_by_role("checkbox").check()
        assert selection.value.ok, "The row selection should be saved to the session."
        expect(counter).to_have_text(str(count))

    expect(page.locator(".htmx-request, .htmx-swapping, .htmx-settling")).to_have_count(0)
    with page.expect_response(
        lambda response: response.request.headers.get("x-filter-sort-request") == "true"
        and response.url.startswith(async_task_records_url)
        and parse_qs(urlparse(response.url).query).get("page") == ["2"]
    ) as pagination:
        results.get_by_role("link", name="Next", exact=True).click()
    assert pagination.value.ok, "The dashboard should successfully request page 2."
    expect(results.get_by_role("link", name=records[-1].display_title)).to_be_visible()
    expect(page.locator(".htmx-request, .htmx-swapping, .htmx-settling")).to_have_count(0)
    expect(counter).to_have_text("2")

    page.get_by_role("link", name="Bulk Edit 2").click()
    modal = page.locator("#powercrudBaseModal")
    modal.get_by_role("button", name="Delete All Selected Items").click()
    modal.get_by_role(
        "checkbox", name="I understand this will permanently delete these items"
    ).check()
    assert parse_qs(urlparse(page.url).query).get("page") == ["2"], (
        "The browser should be on page 2 before deleting the selection from page 1."
    )
    with page.expect_response(
        lambda response: response.request.headers.get("x-filter-sort-request") == "true"
        and response.url.startswith(async_task_records_url)
        and parse_qs(urlparse(response.url).query).get("page") == ["2"]
    ) as refresh:
        modal.get_by_role("button", name="Delete Items", exact=True).click()

    assert refresh.value.ok, "The automatic refresh of the stale page should succeed."
    expect(modal).to_be_hidden()
    expect(results.locator("[data-powercrud-row-select]")).to_have_count(4)
    for record in records[2:]:
        expect(
            results.get_by_role("link", name=record.display_title, exact=True)
        ).to_be_visible()
    remaining = set(
        AsyncTaskRecord.objects.filter(task_name__startswith="pagination-task-")
        .values_list("pk", flat=True)
    )
    assert remaining == {record.pk for record in records[2:]}, (
        "Only the two selected page-1 records should have been deleted."
    )
    assert parse_qs(urlparse(page.url).query) == {
        "page": ["1"],
        "page_size": ["5"],
        "sort": ["job_label"],
    }, "The browser should show the corrected page and retain page size and sorting."

    reloaded = page.reload()
    assert reloaded is not None and reloaded.ok, "The corrected URL should reload successfully."
    expect(results.locator("[data-powercrud-row-select]")).to_have_count(4)

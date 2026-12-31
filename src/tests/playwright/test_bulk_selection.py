import re
from datetime import date

import pytest
from django.conf import settings

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect

from sample.models import Author, Book, Genre

pytestmark = [
    pytest.mark.playwright,
    pytest.mark.django_db,
    pytest.mark.usefixtures("sample_manager_page"),
]

BOOTSTRAP_SELECTOR = "powercrud.contrib.bootstrap5:template_pack"


def using_bootstrap_pack() -> bool:
    """Return whether the active browser settings select Bootstrap."""
    return settings.POWERCRUD_SETTINGS.get("POWERCRUD_TEMPLATE_PACK") == BOOTSTRAP_SELECTOR


def expect_current_page(pagination, page_number: str) -> None:
    """Assert the selected page using the active pack's semantic marker."""
    if using_bootstrap_pack():
        expect(pagination.locator("li.active").get_by_role("link", name=page_number, exact=True)).to_be_visible()
        return
    expect(pagination.get_by_role("link", name=page_number, exact=True)).to_have_class(
        re.compile(r"\bbtn-active\b")
    )


def test_bulk_selection_toggle(page, books_url, sample_books):
    page.goto(books_url)
    page.wait_for_load_state("networkidle")

    dropdown = page.locator("[data-powercrud-extra-buttons-dropdown='true']")
    dropdown.locator("> summary").click()
    selected_summary = page.get_by_role("link", name="Selected Summary", exact=True)
    expect(selected_summary).to_have_attribute("aria-disabled", "true")
    expect(selected_summary).to_have_class(
        re.compile(r"\bdisabled\b" if using_bootstrap_pack() else r"\bbtn-disabled\b")
    )
    expect(selected_summary).to_have_class(re.compile(r"\bopacity-50\b"))
    expect(selected_summary).to_have_attribute(
        "data-bs-title" if using_bootstrap_pack() else "data-tippy-content",
        "Select at least one book first.",
    )
    assert selected_summary.evaluate("el => window.getComputedStyle(el).pointerEvents") == "auto"
    assert selected_summary.evaluate("el => window.getComputedStyle(el).cursor") == "not-allowed"
    if not using_bootstrap_pack():
        assert selected_summary.evaluate("el => typeof window.tippy") == "function", (
            "The DaisyUI Vite entry should expose Tippy before PowerCRUD initialises tooltips."
        )
        assert selected_summary.evaluate("el => Boolean(el._tippy)"), (
            "The selected-summary control should receive its DaisyUI tooltip during "
            "initial PowerCRUD setup."
        )
        selected_summary.hover()
        expect(page.locator("[data-tippy-root]")).to_be_visible()

    page.evaluate(
        """
        () => {
            window.__powercrudDisabledSelectionRequests = 0;
            document.addEventListener('htmx:beforeRequest', () => {
                window.__powercrudDisabledSelectionRequests += 1;
            });
        }
        """
    )
    selected_summary.dispatch_event("click")
    assert page.evaluate("() => window.__powercrudDisabledSelectionRequests") == 0

    checkbox = page.locator("input.row-select-checkbox").first
    expect(checkbox).to_be_visible()
    checkbox.click()

    # HTMX briefly duplicates the container during swaps, so always pin to the first match.
    bulk_container = page.locator("#bulk-actions-container").first
    expect(bulk_container).to_be_visible()
    expect(page.locator("#selected-items-counter")).to_have_text("1")
    selected_summary = page.get_by_role("link", name="Selected Summary", exact=True)
    expect(selected_summary).not_to_have_attribute("aria-disabled", "true")
    expect(selected_summary).not_to_have_class(
        re.compile(r"\bdisabled\b" if using_bootstrap_pack() else r"\bbtn-disabled\b")
    )
    expect(selected_summary).not_to_have_class(re.compile(r"\bopacity-50\b"))
    expect(selected_summary).not_to_have_attribute(
        "data-bs-title" if using_bootstrap_pack() else "data-tippy-content",
        re.compile(".+"),
    )

    bulk_container.locator("button", has_text="Clear Selection").click()

    expect(page.locator("#selected-items-counter")).to_have_text("0")
    expect(page.locator("#bulk-actions-container").first).to_have_class(
        re.compile(r"\bhidden\b")
    )
    selected_summary = page.get_by_role("link", name="Selected Summary", exact=True)
    expect(selected_summary).to_have_attribute("aria-disabled", "true")
    expect(selected_summary).to_have_class(
        re.compile(r"\bdisabled\b" if using_bootstrap_pack() else r"\bbtn-disabled\b")
    )


test_bulk_selection_toggle = pytest.mark.playwright_smoke(test_bulk_selection_toggle)


def test_bulk_selection_survives_repeated_fragment_initialisation(
    page, books_url, sample_books
):
    """Repeated runtime init should not reset live same-DOM row selection."""
    page.goto(books_url)
    page.wait_for_load_state("networkidle")

    checkbox = page.locator("input.row-select-checkbox").first
    expect(checkbox).to_be_visible()
    checkbox.click()

    expect(page.locator("#selected-items-counter")).to_have_text("1")
    for _ in range(3):
        page.evaluate("() => window.initPowercrud(document)")

    expect(checkbox).to_be_checked()
    expect(page.locator("#selected-items-counter")).to_have_text("1")
    expect(page.locator("#bulk-actions-container").first).to_be_visible()
    select_all = page.locator('[data-powercrud-select-all="true"]').first
    expect(select_all).not_to_be_checked()
    assert select_all.evaluate("el => el.indeterminate === true"), (
        "Expected select-all to remain indeterminate after repeated init preserves one selected row."
    )


def test_selection_extra_button_preserves_selection_when_opted_out(
    page, books_url, sample_books
):
    """Selection-aware summary buttons should preserve selection when opted out."""
    page.goto(books_url)
    page.wait_for_load_state("networkidle")

    checkbox = page.locator("input.row-select-checkbox").first
    expect(checkbox).to_be_visible()
    checkbox.click()
    expect(page.locator("#selected-items-counter")).to_have_text("1")

    page.locator("[data-powercrud-extra-buttons-dropdown='true'] > summary").click()
    page.get_by_role("link", name="Selected Summary (Do Not Clear)").click()
    page.wait_for_load_state("networkidle")

    expect(page.locator("#selected-items-counter")).to_have_text("1")
    expect(checkbox).to_be_checked()


def test_extra_buttons_more_dropdown_closes_after_option_click(
    page, books_url, sample_books
):
    """Choosing an enabled toolbar More option should close the open menu."""
    page.goto(books_url)
    page.wait_for_load_state("networkidle")

    checkbox = page.locator("input.row-select-checkbox").first
    expect(checkbox).to_be_visible()
    checkbox.click()
    expect(page.locator("#selected-items-counter")).to_have_text("1")

    dropdown = page.locator("[data-powercrud-extra-buttons-dropdown='true']")
    dropdown.locator("> summary").click()
    assert dropdown.evaluate("element => element.open") is True, (
        "Expected the toolbar More dropdown to be open before clicking an option."
    )

    page.get_by_role("link", name="Selected Summary (Do Not Clear)").click()
    page.wait_for_load_state("networkidle")

    assert dropdown.evaluate("element => element.open") is False, (
        "Expected the toolbar More dropdown to close after choosing an enabled option."
    )
    expect(page.locator("#powercrudBaseModal")).to_be_visible()


def test_selection_extra_button_clears_after_success_by_default(
    page, books_url, sample_books
):
    """Selection-aware extra buttons should clear selection after success by default."""
    page.goto(books_url)
    page.wait_for_load_state("networkidle")

    checkbox = page.locator("input.row-select-checkbox").first
    expect(checkbox).to_be_visible()
    checkbox.click()
    expect(page.locator("#selected-items-counter")).to_have_text("1")

    page.locator("[data-powercrud-extra-buttons-dropdown='true'] > summary").click()
    page.get_by_role("link", name="Selected Summary", exact=True).click()
    page.wait_for_load_state("networkidle")

    expect(page.locator("#selected-items-counter")).to_have_text("0")
    expect(page.locator("#bulk-actions-container").first).to_have_class(
        re.compile(r"\bhidden\b")
    )
    expect(checkbox).not_to_be_checked()


def test_bulk_selection_shift_click_selects_visible_range(
    page, books_url, sample_author, sample_books
):
    for idx in range(2, 6):
        Book.objects.create(
            title=f"Shift Range Book {idx}",
            author=sample_author,
            published_date=date(2024, 1, idx + 1),
            bestseller=False,
            isbn=f"97854321{idx:02d}00",
            pages=150 + idx,
            description="Created for shift-click bulk selection coverage",
        )

    page.goto(f"{books_url}?page_size=50")
    page.wait_for_load_state("networkidle")

    checkboxes = page.locator("input.row-select-checkbox")
    expect(checkboxes).to_have_count(6)

    checkboxes.nth(1).click()
    checkboxes.nth(4).click(modifiers=["Shift"])

    expect(page.locator("#selected-items-counter")).to_have_text("4")
    for idx in range(1, 5):
        expect(checkboxes.nth(idx)).to_be_checked()
    expect(checkboxes.nth(0)).not_to_be_checked()
    expect(checkboxes.nth(5)).not_to_be_checked()


def test_bulk_selection_shift_click_can_clear_visible_range(
    page, books_url, sample_author, sample_books
):
    for idx in range(2, 6):
        Book.objects.create(
            title=f"Shift Clear Book {idx}",
            author=sample_author,
            published_date=date(2024, 2, idx + 1),
            bestseller=False,
            isbn=f"97865432{idx:02d}00",
            pages=175 + idx,
            description="Created for shift-click clear coverage",
        )

    page.goto(f"{books_url}?page_size=50")
    page.wait_for_load_state("networkidle")

    checkboxes = page.locator("input.row-select-checkbox")
    expect(checkboxes).to_have_count(6)

    checkboxes.nth(1).click()
    checkboxes.nth(4).click(modifiers=["Shift"])
    expect(page.locator("#selected-items-counter")).to_have_text("4")

    checkboxes.nth(4).click()
    expect(page.locator("#selected-items-counter")).to_have_text("3")

    checkboxes.nth(2).click(modifiers=["Shift"])

    expect(page.locator("#selected-items-counter")).to_have_text("1")
    expect(checkboxes.nth(1)).to_be_checked()
    for idx in range(2, 5):
        expect(checkboxes.nth(idx)).not_to_be_checked()


def test_page_select_all_expands_to_matching_records_and_persists(
    page, books_url, sample_author, sample_books
):
    """Page and queryset selection controls should coordinate through list refreshes."""
    for idx in range(2, 17):
        Book.objects.create(
            title=f"Matching Selection Book {idx:02d}",
            author=sample_author,
            published_date=date(2024, 3, min(idx, 28)),
            bestseller=False,
            isbn=f"97876543{idx:05d}",
            pages=200 + idx,
            description="Created for matching-selection persistence coverage",
        )
    matching_count = Book.objects.count()

    page.goto(f"{books_url}?page_size=5")
    page.wait_for_load_state("networkidle")

    visible_rows = page.locator("input.row-select-checkbox")
    expect(visible_rows).to_have_count(5)
    select_all = page.locator('[data-powercrud-select-all="true"]').first
    select_all.click()

    expect(page.locator("#selected-items-counter")).to_have_text("5")
    for index in range(5):
        expect(visible_rows.nth(index)).to_be_checked()
    expect(select_all).to_be_checked()

    matching_action = page.get_by_role(
        "button", name=f"Select all {matching_count} matching records"
    )
    expect(matching_action).to_be_visible()
    matching_action.click()

    expect(page.locator("#selected-items-counter")).to_have_text(str(matching_count))
    page.get_by_role("link", name="Next").click()
    page.wait_for_load_state("networkidle")

    expect(page.locator("input.row-select-checkbox")).to_have_count(5)
    for index in range(5):
        expect(page.locator("input.row-select-checkbox").nth(index)).to_be_checked()
    expect(page.locator('[data-powercrud-select-all="true"]').first).to_be_checked()


def select_single_value(page, container, field_name: str, option_label: str, option_value: str):
    select = container.locator(f"select[name='{field_name}']")
    tomselect_ready = select.evaluate("el => Boolean(el.tomselect)")
    if tomselect_ready:
        # Prefer TomSelect API in CI/headless to avoid viewport/layout click flakiness.
        select.evaluate(
            """
            (el, payload) => {
                el.tomselect.setValue(String(payload.value));
            }
            """,
            {"value": option_value},
        )
        expect(select).to_have_value(option_value)
        return
    select.select_option(option_value)


def select_multi_value(page, container, field_name: str, option_label: str, option_value: str):
    select = container.locator(f"select[name='{field_name}']")
    tomselect_ready = select.evaluate("el => Boolean(el.tomselect)")
    if tomselect_ready:
        select.evaluate(
            """
            (el, payload) => {
                const nextValue = String(payload.value);
                const currentValues = Array.isArray(el.tomselect.items)
                    ? el.tomselect.items.map(String)
                    : [];
                const mergedValues = Array.from(new Set([...currentValues, nextValue]));
                el.tomselect.setValue(mergedValues);
                el.tomselect.setTextboxValue('');
                el.tomselect.refreshOptions(true);
            }
            """,
            {"value": option_value},
        )
        selected_values = select.evaluate(
            "el => Array.from(el.selectedOptions).map(opt => String(opt.value))"
        )
        assert (
            option_value in selected_values
        ), f"Expected multi-select field '{field_name}' to include option '{option_value}' after Tom Select selection."
        return
    select.select_option([option_value])


def test_bulk_edit_refresh_reapplies_active_filters(
    page, books_url, sample_author, sample_genre, sample_books
):
    target_book = sample_books[0]
    target_book.genres.add(sample_genre)

    other_author = Author.objects.create(
        name="Playwright Other Author",
        bio="",
        birth_date=None,
    )
    other_genre = Genre.objects.create(
        name="Playwright Other Genre",
        description="Used to prove filtered refresh stays scoped",
    )
    other_author.genres.add(other_genre)
    other_book = Book.objects.create(
        title="Outside Filter Book",
        author=other_author,
        published_date=date(2024, 2, 1),
        bestseller=False,
        isbn="9785555555500",
        pages=123,
        description="Should disappear once author filter is applied",
    )
    other_book.genres.add(other_genre)

    page.goto(books_url)
    page.wait_for_load_state("networkidle")

    page.get_by_role("button", name=re.compile("filters", re.I)).click()
    select_single_value(
        page=page,
        container=page.locator("#filter-form"),
        field_name="author",
        option_label=sample_author.name,
        option_value=str(sample_author.pk),
    )

    page.wait_for_load_state("networkidle")
    expect(page.locator("#filtered_results")).to_contain_text(target_book.title)
    expect(page.locator("#filtered_results")).not_to_contain_text(other_book.title)

    checkbox = page.locator("input.row-select-checkbox").first
    expect(checkbox).to_be_visible()
    checkbox.click()

    bulk_container = page.locator("#bulk-actions-container").first
    expect(bulk_container).to_be_visible()
    bulk_container.get_by_role("link", name=re.compile("bulk edit", re.I)).click()

    modal = page.locator("#powercrudBaseModal")
    form = modal.locator("#bulk-edit-form")
    expect(form).to_be_visible()

    form.locator("input.field-toggle[value='bestseller']").check()
    form.locator("select[name='bestseller']").select_option("true")
    spinner_selector = ".spinner-border" if using_bootstrap_pack() else ".loading-spinner"
    page.evaluate(
        """
        (spinnerSelector) => {
            const bulkForm = document.querySelector('#bulk-edit-form');
            const saveButton = bulkForm.querySelector('[data-form-save]');
            window.__powercrudBulkFormSpinner = {
                originalHtml: saveButton.innerHTML,
                beforeRequest: null,
                afterError: null,
            };
            document.addEventListener('htmx:beforeRequest', event => {
                if (event.detail?.elt !== bulkForm) {
                    return;
                }
                window.__powercrudBulkFormSpinner.beforeRequest = {
                    disabled: saveButton.disabled,
                    width: saveButton.style.width,
                    hasSpinner: Boolean(saveButton.querySelector(spinnerSelector)),
                };
            });
            document.addEventListener('htmx:responseError', event => {
                if (event.detail?.elt !== bulkForm) {
                    return;
                }
                window.__powercrudBulkFormSpinner.afterError = {
                    disabled: saveButton.disabled,
                    width: saveButton.style.width,
                    hasSpinner: Boolean(saveButton.querySelector(spinnerSelector)),
                    html: saveButton.innerHTML,
                };
            });
        }
        """,
        spinner_selector,
    )
    bulk_path = form.get_attribute("hx-post")
    assert bulk_path
    page.route(
        f"**{bulk_path}",
        lambda route: route.fulfill(status=500, content_type="text/html", body="Request failed"),
        times=1,
    )
    with page.expect_response(lambda response: response.status == 500):
        form.get_by_role("button", name=re.compile("apply changes", re.I)).click()
    page.wait_for_function(
        "() => Boolean(window.__powercrudBulkFormSpinner.afterError)"
    )

    spinner_lifecycle = page.evaluate("() => window.__powercrudBulkFormSpinner")
    before_request = spinner_lifecycle["beforeRequest"]
    assert before_request["disabled"] is True
    assert before_request["hasSpinner"] is True
    assert before_request["width"], (
        "Expected the bulk save button width to be pinned while its spinner is visible."
    )
    assert spinner_lifecycle["afterError"] == {
        "disabled": False,
        "width": "",
        "hasSpinner": False,
        "html": spinner_lifecycle["originalHtml"],
    }

    form.get_by_role("button", name=re.compile("apply changes", re.I)).click()

    expect(modal).not_to_be_visible()
    page.wait_for_load_state("networkidle")

    expect(page.locator("#selected-items-counter")).to_have_text("0")
    expect(page.locator("#bulk-actions-container").first).to_have_class(
        re.compile(r"\bhidden\b")
    )
    expect(page.locator("input.row-select-checkbox").first).not_to_be_checked()

    filtered_results = page.locator("#filtered_results")
    expect(filtered_results).to_contain_text(target_book.title)
    expect(filtered_results).not_to_contain_text(other_book.title)

    target_book.refresh_from_db()
    assert (
        target_book.bestseller is True
    ), "Bulk edit should update the filtered record while keeping the filtered list scoped to the active author."


def test_bulk_edit_searchable_select_updates_author(
    page, books_url, sample_author, sample_books
):
    selected_book = sample_books[0]
    untouched_book = sample_books[1]
    replacement_author = Author.objects.create(
        name="Bulk Search Author",
        bio="",
        birth_date=None,
    )

    page.goto(books_url)
    page.wait_for_load_state("networkidle")

    checkbox = page.locator("input.row-select-checkbox").first
    checkbox.check()

    bulk_container = page.locator("#bulk-actions-container").first
    expect(bulk_container).to_be_visible()
    bulk_container.get_by_role("link", name=re.compile("bulk edit", re.I)).click()

    modal = page.locator("#powercrudBaseModal")
    form = modal.locator("#bulk-edit-form")
    expect(form).to_be_visible()

    form.locator("input.field-toggle[value='author']").check()
    select_single_value(
        page=page,
        container=form,
        field_name="author",
        option_label=replacement_author.name,
        option_value=str(replacement_author.pk),
    )
    form.get_by_role("button", name=re.compile("apply changes", re.I)).click()

    expect(modal).not_to_be_visible()
    page.wait_for_load_state("networkidle")

    selected_book.refresh_from_db()
    untouched_book.refresh_from_db()
    assert (
        selected_book.author_id == replacement_author.pk
    ), "Bulk searchable select should update the selected record author."
    assert (
        untouched_book.author_id == sample_author.pk
    ), "Bulk searchable select should not change unselected rows."


def test_bulk_multiselect_clear_button_only_clears_staged_values(
    page, books_url, sample_author, sample_books, sample_genre
):
    """Clear-all must not change the selected records or bulk operation until submit."""
    del sample_author, sample_books
    page.goto(books_url)
    page.wait_for_load_state("networkidle")

    page.locator("input.row-select-checkbox").first.check()
    bulk_container = page.locator("#bulk-actions-container").first
    expect(bulk_container).to_be_visible()
    bulk_container.get_by_role("link", name=re.compile("bulk edit", re.I)).click()

    form = page.locator("#powercrudBaseModal #bulk-edit-form")
    expect(form).to_be_visible()
    toggle = form.locator("input.field-toggle[value='genres']")
    replace_action = form.locator("input[name='genres_action'][value='replace']")
    expect(replace_action).to_be_checked()
    expect(replace_action).to_be_disabled()
    toggle.check()
    expect(replace_action).to_be_checked()
    expect(replace_action).to_be_enabled()
    select = form.locator("select[name='genres']")
    page.wait_for_function(
        "() => Boolean(document.querySelector('#bulk-edit-form select[name=\"genres\"]')?.tomselect)"
    )
    action_group = form.locator("[data-powercrud-bulk-m2m-actions='genres']")
    control = form.locator("select[name='genres'] + .ts-wrapper .ts-control")
    action_box = action_group.bounding_box()
    control_box = control.bounding_box()
    assert action_box and control_box
    assert action_box["y"] + action_box["height"] <= control_box["y"], (
        "Bulk M2M operation choices should remain visible above their selector."
    )
    control.click()
    dropdown_box = select.evaluate(
        """
        (element) => {
            const rect = element.tomselect.dropdown.getBoundingClientRect();
            return { y: rect.y, height: rect.height };
        }
        """
    )
    assert dropdown_box["y"] <= control_box["y"] + control_box["height"] + 12, (
        "Bulk M2M options should open directly below their visible control, not after an inherited tall wrapper. "
        f"Dropdown: {dropdown_box}; control: {control_box}."
    )
    select.evaluate(
        "(element, value) => element.tomselect.setValue(String(value))",
        str(sample_genre.pk),
    )

    clear_button = form.locator("select[name='genres'] + .ts-wrapper .clear-button")
    expect(clear_button).to_have_attribute("title", "Clear all selected options")
    expect(clear_button).to_be_visible()
    clear_button.click()
    page.wait_for_function(
        "() => document.querySelector('#bulk-edit-form select[name=\"genres\"]').tomselect.items.length === 0"
    )
    expect(toggle).to_be_checked()
    expect(page.locator("#selected-items-counter")).to_have_text("1")


def test_pagination_controls_advance_across_multiple_pages(
    page, books_url, sample_author, sample_books
):
    for idx in range(2, 12):
        Book.objects.create(
            title=f"Paginated Playwright Book {idx}",
            author=sample_author,
            published_date=date(2024, 4, (idx % 28) + 1),
            bestseller=False,
            isbn=f"97877777{idx:02d}00",
            pages=300 + idx,
            description="Created to exercise HTMX pagination controls across pages",
        )

    page.goto(f"{books_url}?page_size=5")
    page.wait_for_load_state("networkidle")

    pagination = page.get_by_role("navigation", name=re.compile("page navigation", re.I))
    expect(pagination).to_be_visible()

    pagination.get_by_role("link", name="Next", exact=True).click()
    page.wait_for_load_state("networkidle")
    expect(page).to_have_url(re.compile(r"[?&]page=2(?:&|$)"))
    expect_current_page(pagination, "2")

    pagination.get_by_role("link", name="Next", exact=True).click()
    page.wait_for_load_state("networkidle")
    expect(page).to_have_url(re.compile(r"[?&]page=3(?:&|$)"))
    expect_current_page(pagination, "3")

    pagination.get_by_role("link", name="1", exact=True).click()
    page.wait_for_load_state("networkidle")
    expect(page).not_to_have_url(re.compile(r"[?&]page=3(?:&|$)"))
    expect_current_page(pagination, "1")


def test_filter_multiselect_searchable_select_applies_immediately(
    page, books_url, sample_author, sample_books
):
    target_genre = Genre.objects.create(
        name="Playwright Filter Genre A",
        description="Expected to match one row",
    )
    non_matching_genre = Genre.objects.create(
        name="Playwright Filter Genre B",
        description="Expected to be filtered out",
    )
    sample_author.genres.add(target_genre, non_matching_genre)

    target_book = sample_books[0]
    non_matching_book = sample_books[1]
    target_book.genres.set([target_genre])
    non_matching_book.genres.set([non_matching_genre])

    page.goto(f"{books_url}?visible_filters=genres")
    page.wait_for_load_state("networkidle")
    page.get_by_role("button", name=re.compile("filters", re.I)).click()

    select_multi_value(
        page=page,
        container=page.locator("#filter-form"),
        field_name="genres",
        option_label=target_genre.name,
        option_value=str(target_genre.pk),
    )

    page.wait_for_load_state("networkidle")
    filtered_results = page.locator("#filtered_results")
    expect(filtered_results).to_contain_text(target_book.title)
    expect(filtered_results).not_to_contain_text(non_matching_book.title)


def test_filter_single_select_clear_button_clears_selection(
    page, books_url, sample_author, sample_books
):
    other_author = Author.objects.create(
        name="Playwright Other Filter Author",
        bio="",
        birth_date=None,
    )
    other_book = Book.objects.create(
        title="Outside Author Filter Book",
        author=other_author,
        published_date=date(2024, 3, 1),
        bestseller=False,
        isbn="9788888888800",
        pages=222,
        description="Used to verify clear button resets author filter",
    )

    page.goto(books_url)
    page.wait_for_load_state("networkidle")
    page.get_by_role("button", name=re.compile("filters", re.I)).click()

    select_single_value(
        page=page,
        container=page.locator("#filter-form"),
        field_name="author",
        option_label=sample_author.name,
        option_value=str(sample_author.pk),
    )

    page.wait_for_load_state("networkidle")
    filtered_results = page.locator("#filtered_results")
    expect(filtered_results).to_contain_text(sample_books[0].title)
    expect(filtered_results).not_to_contain_text(other_book.title)

    clear_button = page.locator(
        "#filter-form .ts-wrapper .clear-button"
    ).first
    if clear_button.count() > 0:
        expect(clear_button).to_be_visible()
        clear_button.click()
    else:
        page.locator("#filter-form select[name='author']").evaluate(
            """
            (el) => {
                if (el.tomselect) {
                    el.tomselect.clear(true);
                } else {
                    el.value = '';
                }
                el.dispatchEvent(new Event('change', { bubbles: true }));
            }
            """
        )

    page.wait_for_load_state("networkidle")
    expect(page.locator("#filter-form select[name='author']")).to_have_value("")
    expect(filtered_results).to_contain_text(other_book.title)


def test_bulk_modal_reviews_remaining_selection(page, books_url, sample_books):
    """A refreshed modal submits only the selection that remains available."""
    remaining, removed = sample_books
    replacement = Author.objects.create(name="Review Author")
    page.goto(books_url)

    with page.expect_response(lambda response: "toggle-all-selection/" in response.url) as selected:
        page.locator("#select-all-checkbox").check()
    assert selected.value.ok, "The server must save the initial selection"
    page.wait_for_load_state("networkidle")

    toolbar = page.locator("#bulk-actions-container").first
    expect(toolbar.locator("#selected-items-counter")).to_have_text("2")
    toolbar.get_by_role("link", name=re.compile("bulk edit", re.I)).click()
    modal = page.locator("#powercrudBaseModal")
    form = modal.locator("#bulk-edit-form")
    expect(form).to_be_visible()
    expect(form.locator('input[name="selected_ids[]"]')).to_have_count(2)
    removed.delete()

    form.locator("input.field-toggle[value='author']").check()
    select_single_value(page, form, "author", replacement.name, str(replacement.pk))
    with page.expect_response(lambda response: "bulk-edit/" in response.url and response.request.method == "POST") as submitted:
        form.get_by_role("button", name=re.compile("apply changes", re.I)).click()
    assert "no longer available" in submitted.value.text(), "The request must show the review notice"
    expect(modal.get_by_role("alert")).to_contain_text("1 of the 2 selected records")
    expect(form).to_have_count(0)
    expect(toolbar.locator("#selected-items-counter")).to_have_text("1")

    review = modal.get_by_role("button", name="Review remaining selection")
    expect(review).to_have_class("btn btn-sm btn-primary")
    review.click()
    expect(form.locator('input[name="selected_ids[]"]')).to_have_value(str(remaining.pk))
    form.locator("input.field-toggle[value='author']").check()
    select_single_value(page, form, "author", replacement.name, str(replacement.pk))
    form.get_by_role("button", name=re.compile("apply changes", re.I)).click()
    expect(modal).not_to_be_visible()

    remaining.refresh_from_db()
    assert remaining.author_id == replacement.pk, "The reviewed selection should be processed"

#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

export POWERCRUD_SQLSERVER_PASSWORD="PowerCRUD!$(openssl rand -hex 24)"
project="powercrud-sqlserver-$(openssl rand -hex 6)"
compose=(docker compose -p "$project" -f docker/docker-compose.sqlserver.yml --profile sqlserver)
cleanup() {
    local status=$?
    "${compose[@]}" down --volumes --remove-orphans || {
        if (( status == 0 )); then status=1; fi
    }
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

"${compose[@]}" up --detach --wait sqlserver
"${compose[@]}" build tests
run_tests() {
    local settings=$1
    shift
    "${compose[@]}" run --rm --no-deps -e DJANGO_SETTINGS_MODULE="$settings" tests bash -ec '
        python -m pytest -p no:cacheprovider --no-cov -q -rs -s --junitxml=/tmp/acceptance.xml "$@"
        python -c "from xml.etree import ElementTree; import sys; sys.exit(bool(ElementTree.parse(\"/tmp/acceptance.xml\").findall(\".//skipped\")))"
    ' sqlserver-tests "$@"
}

run_tests tests.settings_sqlserver \
    src/tests/test_sqlserver_acceptance.py \
    src/tests/test_database_relationship_guards.py::test_protected_two_fk_delete_preserves_verified_union \
    src/sample/tests/test_q2_hard_timeout.py::TestQ2HardTimeout::test_pre_commit_kill
run_tests coordinator_tests.settings_sqlserver -c pytest-coordinator.ini \
    src/coordinator_tests/test_database_execution.py::DatabaseExecutionTests::test_commit_and_fence_prevent_later_entry \
    src/coordinator_tests/test_database_execution.py::DatabaseExecutionTests::test_ordinary_write_excludes_overlapping_preparation \
    src/coordinator_tests/test_database_execution.py::DatabaseExecutionTests::test_worker_suppresses_delivery_on_lost_commit_reply \
    src/coordinator_tests/test_launch_delivery.py::TestLaunchDelivery::test_retirement_orders_real_orm_receipts_and_late_worker_copies

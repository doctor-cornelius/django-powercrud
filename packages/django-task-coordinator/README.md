# Django Task Coordinator

The coordinator manages task reservations, execution ownership, progress and
completion for Django applications using django-q2.

Import `TaskCoordinator` from `task_coordinator` and pass an explicit
`CoordinatorConfig` from `task_coordinator.config`. Add `task_coordinator`
to `INSTALLED_APPS` alongside `django_q` so q2 workers register the
coordinator's signals. Applications that use database write permits also add
`task_coordinator.write_guard` and apply its migrations on the application
write database.

## Run the standalone example

Install the coordinator wheel into a Python virtual environment. The
`examples/standalone_q2.py` script is available in the source distribution and
the repository. Run the commands from the directory containing the script,
using the same virtual environment and working directory in both terminals.

1. Initialise the local queue database.

   ```sh
   python standalone_q2.py migrate
   ```

2. Start the worker in a second terminal.

   ```sh
   python standalone_q2.py qcluster
   ```

3. Submit the example job from the first terminal.

   ```sh
   python standalone_q2.py run-example
   ```

The launcher prints the queue acknowledgement, worker progress and completed
result, then reserves the same item again to confirm it was released. Stop the
worker with Ctrl+C when finished. The example stores its SQLite database and
shared file cache in `task-coordinator-example-data/`.

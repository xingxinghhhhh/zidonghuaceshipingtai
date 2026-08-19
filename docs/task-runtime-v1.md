# task-runtime-v1

`task-runtime` is the only service allowed to hold the Docker Engine socket.
The Worker sends a strict execution envelope and one opaque input body. The
runtime chooses the image, command, network, user, capabilities, resource
limits, and cleanup policy server-side.

`api-case-v1` uses the fixed `TASK_PAYLOAD` environment channel. `api-case-v2`
uses one JSON input submission over the task container's stdin. Secrets are
never persisted by the runtime and are not accepted as Docker configuration.

The runtime is internal-only, has no host port, and is reachable only from the
Worker on `runtime_net`. Its service token is distinct from the Worker token.

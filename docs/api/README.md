# Eonox management API

[OpenAPI 3.1.1 preview](openapi.json) · Experimental, read-only subset

These examples describe a host with **eonoxd installed**. The OS-only installer does not start a management endpoint. Use the actual HTTPS address and trusted certificate configured for the host. A client can supply a bearer credential from a protected store. Do not put credentials into URLs, examples or issue reports.

| Request | What to check |
|---|---|
| `GET /healthz` | Process liveness only. This endpoint requires no bearer token. |
| `GET /api/v1/host` | Inspect each check. An HTTP 200 response may include failed or unknown checks. |
| `GET /api/v1/vm-runtimes` | Read the saved runtime snapshot. Use `vm_runtimes[].plan.runtime_id` where present. |
| `GET /api/v1/vm-runtimes/{runtimeID}/status` | Read a fresh observation for that runtime. Treat an unknown state as inconclusive. |

### Example

With a trusted host certificate, a liveness request looks like this. Replace the example hostname and use the configured port if it differs from the default of 36669.

```sh
curl --fail --silent --show-error https://host.example.invalid:36669/healthz
```

A sample backend response is `{"service":"backend","status":"alive"}`. Continue with authenticated host inventory before judging readiness. Avoid sharing raw inventory or VM responses because they can identify hosts and workloads.

The preview describes selected response fields. Accept additional fields. It omits write operations, credentials, consoles and live updates. The proposed `eonox` CLI could consume these interfaces in the future. This guide requires no CLI installation.

# Build Eonox with Docker

Run from the OS repository root as the user who should own the artifacts.
Use a trusted Linux amd64 runner with Bash, standard GNU tools, `flock` and
local Docker Engine with BuildKit. Allow space in Docker's data directory
for the kernel build, live filesystem and ISO. Host paths must be visible to
the Docker daemon. A remote daemon or separate Docker-in-Docker service
needs the same paths. No host Go, Python, Debian packaging tools or sudo
are needed by the launcher.

## Build the complete installer

If you have the application package, pass its exact path directly.

```sh
scripts/docker-build iso EONOXD_DEB=/absolute/path/to/eonoxd.deb
(cd dist/managed && sha256sum -c SHA256SUMS)
```

With a separate application checkout, build the package first. The following
example uses Alpha 251. Change the revision and filename together.

```sh
scripts/docker-build app APP_DIR=../eonoxd ALPHA_REVISION=251~alpha &&
scripts/docker-build iso EONOXD_DEB=../eonoxd/dist/eonoxd_0.1.0-251~alpha_amd64.deb
```

The first command prints `EONOXD_DEB=` with the actual host path. Only that
package goes into the second job. The OS builder automatically resolves the
patched RT kernel. Keep the application, complete ISO and manifests private.

## Build the OS independently

```sh
scripts/docker-build iso
(cd dist/iso && sha256sum -c SHA256SUMS)
```

| Action | Result |
| --- | --- |
| `image` or `app-image` | Build only the OS or Go packaging tool image |
| `test` | Run the OS and installer tests |
| `preflight` | Check the toolchain, kernel inputs and optional application package |
| `kernel` | Export a verified kernel to `dist/kernel/` and cache it for ISO jobs |
| `iso-prepare` | Validate and stage the selected recipe in a disposable container |
| `iso` | Export `dist/iso/eonox-base-trixie-amd64.iso` |
| `iso EONOXD_DEB=...` | Export `dist/managed/eonox-amd64.iso` |

Kernel compilation automatically uses all logical CPUs reported by `nproc`
inside the container. Use `KERNEL_JOBS=4` to override the job count,
`KERNEL_INPUTS=/path/to/archives` for offline kernel sources or
`KERNEL_DEB=/path/to/reference.deb` to select the exact pinned reference
package. Local kernel rebuilds are reused automatically from the recipe
cache. See the [kernel guide](../kernel/README.md). Add `INTEL_SRIOV=1`
to `iso` or `iso-prepare` for the [optional PCI policy](../image/README.md#choose-the-pci-boot-settings).

A full ISO job clears only the selected variant's previous export before
starting. A failure leaves that path empty. Preparation leaves existing
outputs alone. Copy any ISO you need to keep outside the export directory.

## Isolation and cleanup

The [Dockerfile](../Dockerfile) starts from Debian 13 slim and installs
the required tools without recommended packages. The build context
excludes sources and artifacts. The optional Go target is separate from
the OS target. The launcher mounts selected source directories and input
files read-only with `-v`. Keep unrelated files and secrets out of those
directories. The entrypoint copies inputs into the disposable container
and runs Make as the unprivileged builder.

Full ISO assembly needs a trusted rootful runner. Only `iso` requests
`SYS_ADMIN` and, on AppArmor hosts, an unconfined AppArmor profile for
live-build's mounts. Use a dedicated runner for trusted revisions. Never
run this step for an untrusted pull request. The container keeps the
mount and PID namespaces used by the native recipe and skips the host
logind sleep inhibitor. Other jobs set `no-new-privileges`.

The launcher waits for success and uses [docker cp](https://docs.docker.com/reference/cli/docker/container/cp/)
without archive ownership preservation. It checks ISO and kernel digests
before publishing the staged directory. No writable host checkout is
mounted. Exit, interrupt and termination handlers remove the container
and temporary export, leaving host files owned by the caller. A host crash,
SIGKILL or unavailable daemon can prevent cleanup. The job's
`dist/.docker-*/cid` identifies its container. Confirm the job is stopped
before removing that container and its temporary directory.

## CI

Run `scripts/docker-smoke-test` to build the OS image, run tests and check
the toolchain without privileged assembly. Pass optional package arguments
to check those inputs too. The launcher returns a nonzero status on failure.
It requires no terminal or interactive password.

By default Docker builds the selected target with its layer cache. Set
`EONOX_BUILDER_IMAGE` to a trusted prebuilt image for that target to skip
the image build. Use a digest in CI to fix the toolchain. Debian package
mirrors and base tags otherwise change over time.

Docker volumes retain kernel inputs and verified packages, live-build
downloads and bootstrap data, or Go modules. The default names use a hash
of the source checkout path. For a stable runner cache set `EONOX_CACHE`
to a unique prefix per project and concurrent worker. Volume suffixes are
`-os`, `-managed` and `-go`. Never share caches across trust boundaries.
Archive only the intended export directory. Public jobs should collect
only `dist/iso/`, never the entire `dist/` tree.

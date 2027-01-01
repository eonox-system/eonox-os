# Build Eonox with Docker

Run from the OS repository root as the user who should own the artifacts.
Use a trusted Linux amd64 runner with Bash, standard GNU tools, `flock` and
local Docker Engine with BuildKit. Allow space in Docker's data directory
for the kernel build, live filesystem and ISO. Host paths must be visible to
the Docker daemon. A remote daemon or separate Docker-in-Docker service
needs the same paths. No host Go, Python, Debian packaging tools or sudo
are needed by the launcher.

## Build the complete installer

Use a dedicated folder of trusted Debian packages. The ISO command stays
the same as package versions change. To build both management packages
from a separate application checkout, run

```sh
scripts/docker-build app APP_DIR=../eonoxd
```

This runs the application's `alpha` and `updater-deb` targets. The launcher
keeps versioned packages in the application checkout's `dist/` and refreshes
`dist/installer/eonoxd.deb` and `dist/installer/eonox-updater.deb`. Specify
`ALPHA_REVISION` on the app command when assigning a new development version.
Existing versioned archives stay untouched on a rebuild. Preserve the
exact packages deployed to hosts for rollback.

For updates to work from first boot, put the independently verified public
update keyring in the same folder as `trusted.gpg`. Use a binary public
export. Keep the signing key outside the build. Without the public key the
updater installs but needs separate trust setup before accepting updates.

```sh
scripts/docker-build preflight EONOX_DEBS=../eonoxd/dist/installer &&
scripts/docker-build iso EONOX_DEBS=../eonoxd/dist/installer
(cd dist/managed && sha256sum -c SHA256SUMS)
```

You can supply any dedicated directory instead. Every top-level `*.deb` is
installed, including additional local dependencies. Keep a single version of
each package. Avoid pointing to an archive of old builds. See [installer input
checks](../image/README.md#managed-installer). The OS builder automatically
resolves the patched RT kernel. Keep the complete ISO and manifests private.

## Build the OS independently

```sh
scripts/docker-build iso
(cd dist/iso && sha256sum -c SHA256SUMS)
```

| Action | Result |
| --- | --- |
| `image` or `app-image` | Build only the OS or Go packaging tool image |
| `test` | Run the OS and installer tests |
| `preflight` | Check the toolchain, kernel inputs and optional local packages |
| `kernel` | Export a verified kernel to `dist/kernel/` and cache it for ISO jobs |
| `iso-prepare` | Validate and stage the selected recipe in a disposable container |
| `iso` | Export `dist/iso/eonox-base-trixie-amd64.iso` |
| `iso EONOX_DEBS=...` | Export `dist/managed/eonox-amd64.iso` |

Kernel compilation automatically uses all logical CPUs reported by `nproc`
inside the container. Use `KERNEL_JOBS=4` to override the job count,
`KERNEL_INPUTS=/path/to/archives` for offline kernel sources or
`KERNEL_DEB=/path/to/kernel.deb` for a copy matching the verified kernel
digest. Local kernel rebuilds are reused automatically from the recipe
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

# Eonox OS agent instructions

At session start, read this file, README.md, docs/decisions/os-distribution.md,
image/README.md and kernel/README.md. In the maintainer workspace, also read
the parent AGENTS.md and follow its local review checks. Check the repository
root, branch, status and index before changing files. Preserve unrelated work.

- Treat every source file as public. Keep the ISO build independent of any
  application checkout. Include only reviewed OS inputs. Preserve notices.
- Keep credentials, signing material, host identities, private paths, customer
  or employer references, operational logs and generated files out of Git.
  Never embed credentials or host keys in the installer or installed image.
- Run the recipe tests. Test both boot policies when changing boot handling.
  Distinguish preparation, ISO inspection, VM installation and physical tests.
  Use disposable fixtures. Obtain specific approval before a privileged build,
  modifying a host, writing media, deploying, rebooting or changing VM state.
- Require explicit owner approval for each commit. Show the proposed paths,
  message and test results first. Never import development history, amend,
  push, tag, publish or change visibility without separate approval. Inspect
  paths, contents, staged blobs, identities and commit text before committing.
  Stop on any prohibited content. Never bypass checks with force flags.

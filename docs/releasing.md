# Releasing Runkeep

## Version policy

Use [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Keep the
package version in [pyproject.toml](../pyproject.toml). Prefix the matching
annotated Git tag with `v`. During 0.x, increment the patch for compatible
fixes and the minor for features or incompatible changes. Document how
operators recover or migrate before changing storage formats.

For a candidate such as `v0.2.0-rc.1`, put `0.2.0rc1` in the Python project
metadata. Check that the wheel, source distribution and installed command
agree on that normalized version. A local review build needs no tag.

Treat CLI output, receipts, Python clients, the SSH protocol, MCP tools and
existing vaults as compatibility surfaces. Record format versions separately.
Never move a published tag or replace an artifact under the same version.

## Check the software

1. Use synthetic data on a private local filesystem. Run the
   [contributor checks](../CONTRIBUTING.md), lint, history and privacy checks.
   Verify the version, MIT notice, contributor credit, changelog and all
   included files. Review dependency origins, licenses and advisories.
2. From a clean checkout, record the exact commit, tree, platform, Python and
   build tools. Build into an empty directory. Use a recorded
   [source epoch](https://reproducible-builds.org/docs/source-date-epoch/)
   for repeat builds. Compare every member and SHA-256, including the wheel
   RECORD, template, entry point, examples and license.

   ```sh
   python -m pip install build
   python -m build
   python -I -B tools/check_sdist.py
   ```

3. In an empty Python environment, substitute the wheel path below. Run the
   smoke test from the source checkout. It starts the installed command in
   another directory, recovers the demo and exercises failure cases.

   ```sh
   python -m pip install --no-index --no-deps PATH_TO_WHEEL
   python -m pip check
   python -I -B tools/check_install.py
   ```

4. Rebuild from the distributed source tarball with the same tools. Repeat
   the installation check and exercise extras separately. Confirm that a
   previous compatible client can read new records and a new client can
   restore old ones. Test interrupted writes, changed inputs and refusal to
   overwrite. Record skips and platform differences.
5. Verify [backup and rebuild](backup-and-restore.md) on a fresh target.
   A successful local test does not certify storage hardware. Device
   deployment and physical tests remain [separate](../ROADMAP.md).

## Publish only the reviewed bytes

Before staging, verify each source path against a reviewed inventory.
Exclude private adapters, project identifiers and customer references,
even in examples, tests and support instructions. Use fictional inputs.
Scan paths and contents, author fields, Git references, archive members,
package metadata, workflows and the draft release notes. Inspect every
unexpected match before proceeding. Run the shipped examples from an
empty checkout with no private packages or configuration available.

Obtain explicit maintainer approval for the exact public destination,
commit, credit, tag and files. Approval of an earlier version does not
authorize a new publication.
Build from the verified tag, compare with the reviewed distributions and
publish checksums. Check visibility, clone into a fresh directory, compare
refs and verify the downloaded artifacts against the saved hashes. A package
registry upload or deployment needs its own approval. Keep operational logs,
secrets, user evidence and private review material out of releases.

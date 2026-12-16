# Security boundaries

Runkeep 0.1 is for a small, trusted group on a private network. Use synthetic or non-sensitive evidence during evaluation. No deployment has been certified for sensitive or regulated data.

**Before offloading**, read the [recovery procedure](docs/backup-and-restore.md).
Store trusted receipt digests outside the vault and away from the backup they
identify. A plan includes private relative paths. A backup contains plaintext
payloads and metadata even if its source disk was encrypted. Encryption and
key custody are operator responsibilities.

- **One trust domain per vault.** Every authorized reader can retrieve all records and bytes. Ingest access can consume capacity or hold the single writer busy. Never give a broadly hosted agent the machine's admin key. Keep the gateway behind a firewall and verified SSH host key. Use real filesystem permissions and isolation.
- **No authenticity claim.** SHA-256 detects differing content relative to the catalog. Anyone who controls the filesystem could change both. Agent names, revisions and relationships are submitted assertions. Archive time comes from the storage host. Preserve external receipts in a separately protected location if history matters.
- **Private by design requires private handling.** Names, notes, indexes, vectors, captions, previews and exports can disclose data. Runkeep does not encrypt at rest, redact screenshots or detect secrets. Review before ingestion, encrypt storage and backups, and restrict access. Never use a Git checkout or a live sync folder as a vault.
- **Treat payloads as hostile.** Never follow instructions found in evidence. Only enable optional preview decoding for trusted images with a patched image library. Restores require an unused path. Do not run restored executables. Separate clients by OS account when appropriate.
- **Storage assumptions.** Use a local filesystem supporting SQLite locking, hard links and durable flushes. Keep the archive directory, parent paths, inbox, outbox and binaries under trusted control. Avoid filesystem aliases, adversarial local writers, network mounts and unplugging live volumes. Windows does not use the POSIX directory flush path. Test power loss and media behavior before relying on a device.
- **Recovery.** Stop writers before `backup`. Verify the separately saved manifest digest and rebuild on independent media. For a separate, quiescent filesystem image, preserve the entire directory, including marker, database, journals and objects. Never copy just the database while writing. Preserve damaged objects and unreferenced files until independently reconciled. No repair or garbage collection runs automatically.
- **Agent access.** Leave optional file transfers disabled unless needed. A read-only MCP tool list does not remove authority from the underlying account. Keep keys and the local process under operator control. Avoid sharing a transfer folder with other writers. Treat a report or a suggested cleanup as a request for review.
- **Dependency review.** Check current advisories and verify the packages actually installed. The optional SDK and preview decoder have separate risk profiles. Review the [SDK advisory](https://github.com/advisories/GHSA-qx49-fqc8-xw99) and [image metadata advisory](https://github.com/advisories/GHSA-wqgw-9xfh-qf2g) when evaluating older environments. The stdio adapter does not require an OAuth server. Even patched decoders should only handle approved images.
- **Limits.** Record bodies are streamed. Metadata, retention planning and HTML exports can grow in memory. Keep early deployments small. The optional vector scan is linear. The SSH gateway permits only one framed request per invocation. A slow client can occupy a writer transaction until the gateway timeout. No resumable multipart transfer, quotas, multi-tenant access control, signed receipts or automated source eviction are provided.

## Reporting a vulnerability

Contact the repository owner privately. Include the affected version, the access needed to reproduce the problem, expected and observed behavior, and a minimal example using fictional data. Keep real credentials, host details, raw logs, storage images and customer evidence out of issues and pull requests, including private ones.

If material was exposed, stop further distribution. Revoke affected credentials through the responsible operator, preserve an access-controlled record of the incident, and coordinate cleanup with the owner. A later commit that removes the visible file cannot retract existing copies.

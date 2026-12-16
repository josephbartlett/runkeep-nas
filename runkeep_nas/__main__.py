"""Command line entry point. Machine-readable output, diagnostics on stderr."""

import argparse
import json
import os
import sys
from pathlib import Path

from .client import Client, serve
from .records import DAYS, MIB
from .store import Store, initialize


class _Version(argparse.Action):
    """Read package metadata only on request, including in source-only checkouts."""

    def __call__(self, parser, namespace, values, option_string=None):
        import tomllib
        from importlib.metadata import version

        file = Path(__file__).resolve().parents[1] / "pyproject.toml"
        if file.is_file():
            project = tomllib.loads(file.read_text("utf-8")).get("project", {})
            if project.get("name") == "runkeep-nas":
                print("runkeep-nas", project["version"])
                parser.exit()
        print("runkeep-nas", version("runkeep-nas"))
        parser.exit()


def run_commands(sub):
    from .access import DEFAULT_LIMIT, DEFAULT_RESERVE

    locate = sub.add_parser("locate", help="Find exact references offline in trusted receipts")
    locate.add_argument(
        "--receipt",
        required=True,
        action="append",
        nargs=2,
        dest="receipts",
        metavar=("FILE", "SHA256"),
        help="Repeat for each receipt",
    )
    locate.add_argument("--project")
    locate.add_argument("--run")
    locate.add_argument("--path", help="Exact relative path")

    plan = sub.add_parser("plan-run", help="Select finished files and write a reviewable plan")
    plan.add_argument("source", type=Path, help="Private folder with closed files")
    plan.add_argument("destination", type=Path, help="New plan outside the source folder")
    for field in ("project", "run", "agent"):
        plan.add_argument("--" + field, required=True)
    plan.add_argument("--revision", default="")
    plan.add_argument("--note", default="", help="Run description added to each record")
    for role, helptext in (
        ("keep", "Retain a source here and in the archive"),
        ("offload", "Keep in the archive and include in a future manual offload review"),
        ("scratch", "Review after seven days, never a report parent"),
        ("index-text", "Index the first 32 KiB of a separately selected file"),
    ):
        plan.add_argument(
            "--" + role,
            action="append",
            default=[],
            metavar="PATH",
            help=helptext + ". Use / in relative paths. Repeat as needed.",
        )
    plan.add_argument("--report", help="One finding linked to retained sources")
    archive = sub.add_parser(
        "archive-run", help="Verify a plan, store the files and issue a receipt"
    )
    archive.add_argument("source", type=Path)
    archive.add_argument("plan_path", type=Path)
    archive.add_argument("destination", type=Path, help="New receipt outside the source folder")
    restore = sub.add_parser("restore-run", help="Restore a completed run or selected files")
    restore.add_argument("receipt", type=Path)
    restore.add_argument("destination", type=Path, help="New directory for verified files")
    restore.add_argument(
        "--only",
        action="append",
        metavar="PATH",
        help="Relative receipt path. Repeat to restore a subset.",
    )
    restore.add_argument(
        "--recovered-from", metavar="ID", help="Original ID when using a separately recovered vault"
    )
    resolve = sub.add_parser("resolve", help="Verify a local selection or recover it as a set")
    resolve.add_argument("receipt", type=Path)
    resolve.add_argument("path", help="Exact primary path from the receipt")
    resolve.add_argument(
        "--sha256", required=True, dest="receipt_sha256", help="Trusted receipt SHA-256"
    )
    resolve.add_argument("--record-id", help="Also require this primary record ID")
    resolve.add_argument(
        "--recovered-from",
        metavar="ID",
        help="Original vault ID. Requires --archive-only and --expect with the rebuilt vault ID",
    )
    resolve.add_argument(
        "--companion", action="append", dest="companions", default=[], metavar="PATH"
    )
    mode = resolve.add_mutually_exclusive_group(required=True)
    mode.add_argument("--source", type=Path, help="Try this existing directory first")
    mode.add_argument("--archive-only", action="store_true", help="Skip all local originals")
    resolve.add_argument(
        "--destination", type=Path, required=True, help="New folder if recovery is needed"
    )
    resolve.add_argument(
        "--max-bytes",
        type=int,
        default=DEFAULT_LIMIT,
        help="Total selection limit (default 64 MiB)",
    )
    resolve.add_argument(
        "--reserve-mib",
        type=int,
        default=DEFAULT_RESERVE // MIB,
        help="Free space to keep on recovery (default 1024)",
    )
    review = sub.add_parser(
        "review-offload", help="Verify a recovery and preview source bytes. Never deletes."
    )
    review.add_argument("source", type=Path)
    review.add_argument("receipt", type=Path)
    review.add_argument("--backup", required=True, type=Path, dest="backup_path")
    review.add_argument("--backup-sha256", required=True, help="Independent manifest digest")
    review.add_argument("--recovered", required=True, type=Path, help="A vault rebuilt by recover")
    review.add_argument(
        "--hold",
        action="append",
        default=[],
        metavar="PATH",
        help="Protect a local file and duplicates. Repeat as needed.",
    )
    for command, label in ((archive, "plan"), (restore, "receipt"), (review, "receipt")):
        command.add_argument(
            "--sha256", dest="fingerprint", required=True, help="Trusted " + label + " SHA-256"
        )


def parser():
    p = argparse.ArgumentParser(
        prog="runkeep-nas", description="Archive and retrieve evidence from agent runs."
    )
    p.add_argument(
        "--version",
        action=_Version,
        nargs=0,
        default=argparse.SUPPRESS,
        help="Show the source or installed distribution version and exit",
    )
    g = p.add_mutually_exclusive_group()
    g.add_argument("--vault", type=Path, help="Local archive directory")
    g.add_argument("--ssh", help="Pinned SSH config alias with a forced Runkeep command")
    p.add_argument("--ssh-config", type=Path, help="Trusted OpenSSH client configuration for --ssh")
    p.add_argument("--expect", help="Expected archive ID, required for SSH")
    p.add_argument("--mount", type=Path, help="Require this filesystem mount")
    p.add_argument("--model", type=Path, help="Local MiniLM model directory")
    sub = p.add_subparsers(dest="command", required=True)
    demo = sub.add_parser(
        "demo", help="Explore a fictional failed test, its retry and a verified restore"
    )
    demo.add_argument("destination", type=Path, help="A new directory for the local example")
    init = sub.add_parser("init", help="Create a new archive directory")
    init.add_argument("--reserve-mib", type=int, default=1024)
    put = sub.add_parser("put", help="Archive one closed file, returning a verified receipt")
    put.add_argument("path", type=Path)
    for field in ("project", "run", "agent"):
        put.add_argument("--" + field, required=True)
    put.add_argument("--note", default="")
    put.add_argument("--revision", default="")
    put.add_argument("--tag", dest="tags", action="append", default=[])
    put.add_argument("--parent", dest="parents", action="append", default=[])
    put.add_argument("--retention", choices=DAYS, default="standard")
    put.add_argument(
        "--index-text", action="store_true", help="Index up to 32 KiB of UTF-8 content"
    )
    find = sub.add_parser("find", help="Search metadata and opted-in text")
    find.add_argument("query", nargs="?", default="")
    find.add_argument("--project")
    find.add_argument("--run")
    find.add_argument("--semantic", action="store_true")
    find.add_argument("--limit", type=int, default=25)
    find.add_argument("--offset", type=int, default=0)
    ask = sub.add_parser("ask", help="Look up a reviewed event time and its sources")
    ask.add_argument("question")
    ask.add_argument("--profile", type=Path, required=True, help="Trusted event vocabulary (TOML)")
    ask.add_argument("--date", help="Study date as YYYY-MM-DD, unless given in the question")
    timeline = sub.add_parser("timeline", help="Find occurrences or continuous periods in a review")
    timeline.add_argument("question", help="A configured phrase or an operator and subject")
    timeline.add_argument("--profile", type=Path, required=True, help="Trusted timeline TOML")
    timeline.add_argument("--date", help="Study date as YYYY-MM-DD, unless in the question")
    compare = sub.add_parser("compare", help="Compare a configured event or condition across runs")
    compare.add_argument("subject", help="One exact event or condition name")
    compare.add_argument("--profile", type=Path, required=True, help="Trusted timeline TOML")
    compare.add_argument("--basis", choices=("clock", "elapsed"), required=True)
    compare.add_argument(
        "--run",
        action="append",
        dest="runs",
        required=True,
        metavar="DATE[@SUFFIX]",
        help="Repeat for each run, reference first. Use YYYY-MM-DD or YYYY-MM-DD@name.",
    )
    for name, helptext in (
        ("show", "Inspect a record and its direct links"),
        ("pin", "Permanently protect a record locally"),
    ):
        sub.add_parser(name, help=helptext).add_argument("id")
    trace = sub.add_parser(
        "trace", help="Follow a finding to its source records without fetching files"
    )
    trace.add_argument("key", help="Full evidence ID")
    trace.add_argument("--limit", type=int, default=32, help="Maximum metadata lookups, 1 to 64")
    restore = sub.add_parser("restore", help="Write and verify a new local file")
    restore.add_argument("key")
    restore.add_argument("destination", type=Path)
    sub.add_parser("stats", help="Inspect free space and unique bytes")
    sub.add_parser("audit", help="Verify stored bytes and catalog relationships")
    run_commands(sub)
    backup = sub.add_parser("backup", help="Copy a quiescent archive to a new private directory")
    backup.add_argument("destination", type=Path)
    backup.add_argument(
        "--receipt",
        dest="receipts",
        nargs=2,
        metavar=("FILE", "SHA256"),
        action="append",
        default=[],
        help="Include this verified run receipt and its relative paths. Repeat for more runs.",
    )
    backup.add_argument(
        "--reserve-mib", type=int, default=1024, help="Leave this much free at the destination"
    )
    for name, helptext in (
        ("check-backup", "Check a backup against its independently saved manifest digest"),
        ("recover", "Rebuild a backup in a new local vault with a fresh identity"),
    ):
        command = sub.add_parser(name, help=helptext)
        command.add_argument("source", type=Path, help="Backup directory")
        if name == "recover":
            command.add_argument("destination", type=Path, help="New local vault directory")
            command.add_argument(
                "--receipts-to",
                type=Path,
                metavar="DIR",
                help="Write embedded run receipts outside the vault to a new local directory",
            )
        command.add_argument(
            "--sha256", dest="fingerprint", required=True, help="Trusted manifest SHA-256"
        )
    probe = sub.add_parser("verify-transfer", help="Save and restore a fixed synthetic run")
    probe.add_argument(
        "--write-sample",
        action="store_true",
        required=True,
        help="Keep three linked test records in the selected archive. Repeats reuse the same IDs.",
    )
    sub.add_parser("index", help="Build missing local semantic vectors")
    plan = sub.add_parser("plan", help="Preview retention without deleting anything")
    plan.add_argument("--in-days", type=int, default=0)
    report = sub.add_parser("report", help="Create a private offline HTML catalog locally")
    report.add_argument("destination", type=Path)
    report.add_argument(
        "--previews", action="store_true", help="Embed small private image thumbnails"
    )
    gateway = sub.add_parser("gateway", help="Handle one SSH request on the storage host")
    gateway.add_argument("--read-only", action="store_true")
    mcp = sub.add_parser("mcp", help="Start a local stdio MCP adapter")
    mcp.add_argument("--trace", action="store_true", help="Enable bounded provenance lookups")
    mcp.add_argument(
        "--questions", type=Path, help="Enable event questions with this operator-selected profile"
    )
    mcp.add_argument(
        "--timeline",
        type=Path,
        help="Enable timeline questions with this operator-selected profile",
    )
    mcp.add_argument("--inbox", type=Path, help="Explicitly enable ingestion from this folder")
    mcp.add_argument(
        "--compare", type=Path, help="Enable cross-run comparisons with one fixed timeline profile"
    )
    mcp.add_argument("--outbox", type=Path, help="Explicitly enable restores to this folder")
    return p


def run(args):
    op = args.pop("command")
    root = args.pop("vault")
    ssh = args.pop("ssh")
    ssh_config = args.pop("ssh_config")
    if op == "locate":
        from .access import EvidenceIndex

        if (
            root
            or ssh
            or ssh_config
            or args.pop("expect")
            or args.pop("mount")
            or args.pop("model")
        ):
            raise ValueError("Location lookup uses explicit local receipts only")
        index = EvidenceIndex(args.pop("receipts"))
        matches = index.find(**args)
        return {"count": len(matches), "matches": [match.as_dict() for match in matches]}
    if op == "demo":
        from .demo import demo

        if (
            root
            or ssh
            or ssh_config
            or args.pop("expect")
            or args.pop("model")
            or args.pop("mount")
        ):
            raise ValueError("The demo creates its own archive. Supply only a new directory")
        return demo(**args)
    if op in ("check-backup", "recover"):
        from .backup import check_backup, recover

        mount = args.pop("mount")
        if root or ssh or ssh_config or args.pop("expect") or args.pop("model"):
            raise ValueError("Backup verification and recovery use explicit local paths only")
        if op == "recover":
            return recover(**args, mount=mount)
        if mount is not None:
            raise ValueError("--mount is for the recovered vault")
        return check_backup(**args)
    if not ssh and not root:
        ssh = os.environ.get("RUNKEEP_SSH")
        root = os.environ.get("RUNKEEP_VAULT")
    if ssh_config is not None and not ssh:
        raise ValueError("--ssh-config requires an SSH target")
    mount = args.pop("mount")
    expect = args.pop("expect") or os.environ.get("RUNKEEP_EXPECT")
    model = args.pop("model") or os.environ.get("RUNKEEP_MODEL")
    if op == "init":
        if not root or ssh or expect:
            raise ValueError("Initialization requires a new local path, without a pinned ID")
        return initialize(root, args["reserve_mib"] * MIB, mount)
    if op == "gateway":
        if not root or ssh or not expect or not mount:
            raise ValueError("Gateway requires --vault, --expect and --mount")
        # Keep the process on the selected Linux filesystem for its whole lifetime.
        store = Store(root, expect, mount, model)
        os.chdir(store.root)
        raise SystemExit(serve(store, sys.stdin.buffer, sys.stdout.buffer, **args))
    if ssh and (mount or model):
        raise ValueError("Configure the mount and model on the archive host")

    def connect():
        return Client(root, ssh=ssh, ssh_config=ssh_config, expect=expect, mount=mount, model=model)

    if op == "resolve":
        from .access import open_evidence

        args.pop("archive_only")
        args["reserve_bytes"] = args.pop("reserve_mib") * MIB
        with open_evidence(connect=connect, expected_vault=expect, **args) as view:
            return view.as_dict()
    client = connect()
    if op in ("plan-run", "archive-run", "restore-run", "review-offload"):
        from .runs import archive_run, plan_run, restore_run, review_offload

        actions = {
            "plan-run": plan_run,
            "archive-run": archive_run,
            "restore-run": restore_run,
            "review-offload": review_offload,
        }
        return actions[op](client, **args)
    if op == "trace":
        from .trace import trace

        return trace(client, **args)
    if op == "backup":
        from .backup import backup

        return backup(
            client,
            args["destination"],
            reserve=args["reserve_mib"] * MIB,
            receipts=args["receipts"],
        )
    if op == "ask":
        from .questions import ask, load_profile

        return ask(client, load_profile(args.pop("profile")), **args)
    if op == "timeline":
        from .time_queries import ask_timeline, load_profile

        return ask_timeline(client, load_profile(args.pop("profile")), **args)
    if op == "compare":
        from .comparison import compare_runs
        from .time_queries import load_profile

        return compare_runs(client, load_profile(args.pop("profile")), **args)
    if op == "verify-transfer":
        from .probe import verify_transfer

        return verify_transfer(client)
    if op == "mcp":
        from .adapter import make_server

        make_server(client, **args).run(transport="stdio")
        return None
    if op == "report":
        from .report import report

        return report(client, **args)
    if op in ("put", "restore"):
        return getattr(client, op)(**args)
    return client.request(op, **args)


def main():
    args = vars(parser().parse_args())
    try:
        result = run(args)
        if result is not None:
            print(json.dumps(result, ensure_ascii=True, indent=2))
            if result.get("ok") is False:
                return 1
        return 0
    except Exception as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

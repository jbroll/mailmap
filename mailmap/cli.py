"""CLI entry point for mailmap."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from .commands import (
    apply_cli_overrides,
    cleanup_folders,
    clear_cmd,
    copy_email_cmd,
    correspondents_cmd,
    create_folder_cmd,
    dedup_folders,
    delete_folder_cmd,
    derive_rules_cmd,
    eval_cmd,
    label_cmd,
    list_categories_cmd,
    list_classifications,
    list_emails_cmd,
    list_folders_cmd,
    move_email_cmd,
    read_email_cmd,
    refile_folder,
    reset_database,
    run_bulk_classify,
    run_daemon,
    run_embed_command,
    run_init_folders,
    run_learn_folders,
    sample_cmd,
    summary_cmd,
    sync_transfers,
    transfer_emails,
    upload_to_imap,
)
from .config import Config, load_config
from .database import Database

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("mailmap")


def add_common_args(parser: argparse.ArgumentParser) -> None:
    """Add common arguments to a parser."""
    parser.add_argument(
        "-c", "--config",
        type=Path,
        default=Path("config.toml"),
        help="Path to configuration file",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Enable debug logging",
    )
    parser.add_argument(
        "--db-path",
        type=str,
        help="Override database path",
    )
    parser.add_argument(
        "--ollama-url",
        type=str,
        help="Override Ollama base URL",
    )
    parser.add_argument(
        "--ollama-model",
        type=str,
        help="Override Ollama model name",
    )


def add_thunderbird_args(parser: argparse.ArgumentParser) -> None:
    """Add Thunderbird-related arguments to a parser."""
    parser.add_argument(
        "--profile",
        type=str,
        dest="thunderbird_profile",
        help="Thunderbird profile path",
    )
    parser.add_argument(
        "--folder",
        type=str,
        dest="thunderbird_folder",
        help="Process only this folder (e.g., INBOX or server.com:INBOX)",
    )
    parser.add_argument(
        "--source-type",
        type=str,
        choices=["thunderbird", "imap"],
        dest="source_type",
        help="Email source: 'thunderbird' (local cache, default) or 'imap' (direct connection)",
    )


def add_limit_args(parser: argparse.ArgumentParser) -> None:
    """Add limit-related arguments to a parser."""
    parser.add_argument(
        "--limit",
        type=float,
        dest="import_limit",
        help="Max emails: integer for count, fraction for percentage (0.1 = 10%%)",
    )
    parser.add_argument(
        "--random",
        action="store_true",
        help="Randomly sample emails instead of sequential",
    )


def add_target_args(parser: argparse.ArgumentParser) -> None:
    """Add target account and websocket arguments to a parser."""
    parser.add_argument(
        "--target-account",
        type=str,
        default="local",
        help="Target account: 'local' (default), 'imap', or IMAP server name",
    )
    parser.add_argument(
        "--websocket",
        type=int,
        nargs="?",
        const=9753,
        metavar="PORT",
        help="Use WebSocket target (requires Thunderbird extension). Default port: 9753",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser with all subcommands."""
    parser = argparse.ArgumentParser(
        description="Mailmap email classification system",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    # Add common args to main parser for when no subcommand is given
    add_common_args(parser)
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # daemon - Run IMAP daemon (default)
    daemon_parser = subparsers.add_parser("daemon", help="Run IMAP listener daemon")
    add_common_args(daemon_parser)
    daemon_parser.add_argument(
        "--process-existing",
        action="store_true",
        help="Process existing unclassified emails in monitored folders on startup",
    )
    daemon_parser.add_argument(
        "--move",
        action="store_true",
        help="Move classified emails to their destination IMAP folders",
    )
    daemon_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Log decisions without moving anything (overrides --move)",
    )

    # learn - Learn categories from existing folders (saves to categories.txt)
    learn_parser = subparsers.add_parser("learn", help="Learn categories from existing Thunderbird folders")
    add_common_args(learn_parser)
    add_thunderbird_args(learn_parser)

    # classify - Bulk classify emails from Thunderbird
    classify_parser = subparsers.add_parser("classify", help="Bulk classify emails from Thunderbird")
    add_common_args(classify_parser)
    add_thunderbird_args(classify_parser)
    add_limit_args(classify_parser)
    classify_parser.add_argument(
        "--copy",
        action="store_true",
        help="Copy classified emails to target folders via Thunderbird extension",
    )
    classify_parser.add_argument(
        "--move",
        action="store_true",
        help="Move classified emails to target folders via Thunderbird extension",
    )
    classify_parser.add_argument(
        "--force",
        action="store_true",
        help="Re-classify emails even if already processed",
    )
    classify_parser.add_argument(
        "--concurrency",
        type=int,
        default=1,
        metavar="N",
        help="Process N emails concurrently (default: 1)",
    )
    classify_parser.add_argument(
        "--rate-limit",
        type=float,
        default=1.0,
        metavar="SECS",
        help="Minimum seconds between transfer-only operations (default: 1.0)",
    )
    add_target_args(classify_parser)

    # init - Initialize folder structure
    init_parser = subparsers.add_parser("init", help="Analyze emails and suggest folder structure")
    add_common_args(init_parser)
    add_thunderbird_args(init_parser)
    add_limit_args(init_parser)

    # upload - Upload to IMAP
    upload_parser = subparsers.add_parser("upload", help="Upload classified emails to IMAP folders")
    add_common_args(upload_parser)
    upload_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be uploaded without uploading",
    )
    upload_parser.add_argument(
        "--folder",
        type=str,
        dest="upload_folder",
        help="Only upload emails classified to this folder",
    )

    # list - List classifications
    list_parser = subparsers.add_parser("list", help="List classification results")
    add_common_args(list_parser)
    list_parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Maximum results to show (default: 50)",
    )

    # categories - List categories
    categories_parser = subparsers.add_parser("categories", help="List classification categories")
    add_common_args(categories_parser)

    # summary - Classification summary
    summary_parser = subparsers.add_parser("summary", help="Show classification summary with counts")
    add_common_args(summary_parser)

    # clear - Clear classifications
    clear_parser = subparsers.add_parser("clear", help="Clear email classifications")
    add_common_args(clear_parser)
    clear_parser.add_argument(
        "--folder",
        type=str,
        help="Only clear emails from this source folder",
    )

    correspondents_parser = subparsers.add_parser(
        "correspondents", help="Collect addresses John has written to from the Sent folder"
    )
    add_common_args(correspondents_parser)

    refile_parser = subparsers.add_parser(
        "refile", help="Move mail out of an old flat folder through the decision pipeline"
    )
    add_common_args(refile_parser)
    refile_parser.add_argument("--folder", required=True, help="Old folder, as named on the server")
    refile_parser.add_argument("--dry-run", action="store_true", help="Log decisions without moving")
    refile_parser.add_argument("--limit", type=int, help="Process at most N messages")
    refile_parser.add_argument(
        "--rate-limit", type=float, default=1.0, help="Seconds between moves (default: 1.0)"
    )

    sample_parser = subparsers.add_parser(
        "sample", help="Draw a stratified random sample to label by hand"
    )
    add_common_args(sample_parser)
    sample_parser.add_argument("--total", type=int, required=True, help="Approximate sample size")
    sample_parser.add_argument("--out", type=Path, required=True, help="CSV file to write")
    sample_parser.add_argument("--seed", type=int, help="Seed the random draw")

    eval_parser = subparsers.add_parser(
        "eval", help="Score the decision stages against a labeled key"
    )
    add_common_args(eval_parser)
    eval_parser.add_argument("--key", type=Path, required=True, help="Labeled CSV from sample")
    eval_parser.add_argument(
        "--model", action="append", dest="models", metavar="SPEC",
        help="Model spec provider:model; repeat to compare models (default: [model] provider)",
    )
    eval_parser.add_argument(
        "--disagreements", type=Path, help="CSV of rows where a model disagrees with the label"
    )

    label_parser = subparsers.add_parser("label", help="Fill the empty labels of a key with a model")
    add_common_args(label_parser)
    label_parser.add_argument("--key", type=Path, required=True, help="CSV from sample")
    label_parser.add_argument(
        "--model", default="anthropic:claude-opus-5-5", help="Model spec provider:model"
    )

    derive_parser = subparsers.add_parser(
        "derive-rules", help="Print sender rules a labeled key supports and rules it contradicts"
    )
    add_common_args(derive_parser)
    derive_parser.add_argument("--key", type=Path, required=True, help="Labeled CSV from sample")
    derive_parser.add_argument("--min-count", type=int, default=5, help="Rows a group needs (default: 5)")
    derive_parser.add_argument(
        "--min-agreement", type=float, default=0.95,
        help="Share of a group's rows with its top label (default: 0.95)",
    )
    derive_parser.add_argument(
        "--rules", type=Path, help="Rules file to check against the key (default: [sorting] rules_file)"
    )

    # reset - Reset database
    reset_parser = subparsers.add_parser("reset", help="Delete database and start fresh")
    add_common_args(reset_parser)

    # sync - Sync transfer state with IMAP folders
    sync_parser = subparsers.add_parser(
        "sync", help="Sync database transfer state with actual IMAP folder contents"
    )
    add_common_args(sync_parser)
    sync_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be synced without making changes",
    )

    # transfer - Transfer pre-classified emails to IMAP
    transfer_parser = subparsers.add_parser(
        "transfer", help="Transfer pre-classified emails to IMAP folders (rate-limited)"
    )
    add_common_args(transfer_parser)
    transfer_parser.add_argument(
        "--move",
        action="store_true",
        help="Move instead of copy",
    )
    transfer_parser.add_argument(
        "--rate-limit",
        type=float,
        default=1.0,
        metavar="SECS",
        help="Minimum seconds between IMAP operations (default: 1.0)",
    )

    # embed - Bootstrap embeddings and rebuild centroids
    embed_parser = subparsers.add_parser(
        "embed", help="Compute email embeddings and rebuild folder centroids"
    )
    add_common_args(embed_parser)
    embed_parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Wipe all stored embeddings and centroids and recompute from scratch",
    )
    embed_parser.add_argument(
        "--seed-from-imap",
        action="store_true",
        dest="seed_from_imap",
        help="Scan all IMAP folders and import emails into DB before embedding",
    )

    # dedup - Remove duplicate emails from category folders
    dedup_parser = subparsers.add_parser(
        "dedup", help="Remove duplicate emails from category folders on IMAP"
    )
    add_common_args(dedup_parser)
    dedup_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be deleted without deleting",
    )

    # cleanup - Delete classification folders
    cleanup_parser = subparsers.add_parser(
        "cleanup", help="Delete classification folders from target (IMAP or Thunderbird)"
    )
    add_common_args(cleanup_parser)
    add_target_args(cleanup_parser)

    # folders - List folders with counts
    folders_parser = subparsers.add_parser("folders", help="List folders with email counts")
    add_common_args(folders_parser)
    folders_parser.add_argument(
        "--source-type",
        choices=["imap", "thunderbird"],
        default="imap",
        help="Email source: 'imap' (default) or 'thunderbird'",
    )

    # emails - List emails in a folder
    emails_parser = subparsers.add_parser("emails", help="List emails in a folder")
    add_common_args(emails_parser)
    emails_parser.add_argument("folder", help="Folder name")
    emails_parser.add_argument(
        "--source-type",
        choices=["imap", "thunderbird"],
        default="imap",
        help="Email source: 'imap' (default) or 'thunderbird'",
    )
    emails_parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Maximum emails to list (default: 50)",
    )

    # read - Read/view an email
    read_parser = subparsers.add_parser("read", help="Read and display an email")
    add_common_args(read_parser)
    read_parser.add_argument("folder", help="Folder name")
    read_parser.add_argument("uid", type=int, help="Email UID")

    # create-folder - Create a folder
    create_folder_parser = subparsers.add_parser("create-folder", help="Create a folder on target")
    add_common_args(create_folder_parser)
    create_folder_parser.add_argument("folder", help="Folder name to create")
    add_target_args(create_folder_parser)

    # delete-folder - Delete a folder
    delete_folder_parser = subparsers.add_parser("delete-folder", help="Delete a folder from target")
    add_common_args(delete_folder_parser)
    delete_folder_parser.add_argument("folder", help="Folder name to delete")
    add_target_args(delete_folder_parser)

    # move - Move an email
    move_parser = subparsers.add_parser("move", help="Move an email to another folder")
    add_common_args(move_parser)
    move_parser.add_argument("folder", help="Source folder")
    move_parser.add_argument("uid", type=int, help="Email UID")
    move_parser.add_argument("dest", help="Destination folder")

    # copy - Copy an email
    copy_parser = subparsers.add_parser("copy", help="Copy an email to another folder")
    add_common_args(copy_parser)
    copy_parser.add_argument("folder", help="Source folder")
    copy_parser.add_argument("uid", type=int, help="Email UID")
    copy_parser.add_argument("dest", help="Destination folder")

    return parser


def main() -> None:
    """Main entry point."""
    parser = build_parser()
    args = parser.parse_args()

    # Show help if no command specified
    if not args.command:
        parser.print_help()
        sys.exit(0)

    if not args.config.exists():
        logger.error(f"Configuration file not found: {args.config}")
        sys.exit(1)

    # Set debug logging if verbose
    if getattr(args, "verbose", False):
        logging.getLogger("mailmap").setLevel(logging.DEBUG)

    config = load_config(args.config)
    config = apply_cli_overrides(config, args)

    # Handle reset before creating Database object
    if args.command == "reset":
        reset_database(Path(config.database.path))
        sys.exit(0)

    db = Database(config.database.path)

    try:
        _run_command(args, config, db)
    except KeyboardInterrupt:
        logger.info("Interrupted")
        sys.exit(130)
    except Exception as e:
        # Clean error display without stack trace
        error_msg = str(e)
        # Extract cleaner message from common errors
        if "Client error" in error_msg or "Server error" in error_msg:
            logger.error(f"HTTP error: {error_msg}")
        elif "LOGIN" in error_msg or "authentication" in error_msg.lower():
            logger.error("IMAP login failed. Check MAILMAP_IMAP_USERNAME and MAILMAP_IMAP_PASSWORD environment variables.")
        elif "Connection" in error_msg or "connect" in error_msg.lower():
            logger.error(f"Connection error: {error_msg}")
        else:
            logger.error(f"Error: {error_msg}")
        sys.exit(1)


def _run_command(args, config: Config, db: Database) -> None:
    """Execute the requested command."""
    if args.command == "list":
        limit = getattr(args, "limit", 50)
        list_classifications(db, limit=limit)
    elif args.command == "categories":
        list_categories_cmd(config)
    elif args.command == "summary":
        summary_cmd(db)
    elif args.command == "clear":
        folder = getattr(args, "folder", None)
        clear_cmd(db, folder)
    elif args.command == "init":
        asyncio.run(run_init_folders(config))
    elif args.command == "learn":
        asyncio.run(run_learn_folders(config))
    elif args.command == "classify":
        copy_mode = getattr(args, "copy", False)
        move_mode = getattr(args, "move", False)
        target_account = getattr(args, "target_account", "local")
        websocket_port = getattr(args, "websocket", None)
        force = getattr(args, "force", False)
        concurrency = getattr(args, "concurrency", 1)
        rate_limit = getattr(args, "rate_limit", 1.0)
        asyncio.run(run_bulk_classify(
            config, db, copy=copy_mode, move=move_mode, target_account=target_account,
            websocket_port=websocket_port, force=force, concurrency=concurrency,
            rate_limit=rate_limit
        ))
    elif args.command == "upload":
        dry_run = getattr(args, "dry_run", False)
        folder_filter = getattr(args, "upload_folder", None)
        upload_to_imap(config, db, dry_run=dry_run, folder_filter=folder_filter)
    elif args.command == "cleanup":
        target_account = getattr(args, "target_account", "local")
        websocket_port = getattr(args, "websocket", None)
        asyncio.run(cleanup_folders(config, db, target_account=target_account, websocket_port=websocket_port))
    elif args.command == "daemon":
        process_existing = getattr(args, "process_existing", False)
        move_emails = getattr(args, "move", False)
        dry_run = getattr(args, "dry_run", False)
        asyncio.run(run_daemon(
            config, db, process_existing=process_existing, move=move_emails, dry_run=dry_run
        ))
    elif args.command == "folders":
        source_type = getattr(args, "source_type", "imap")
        asyncio.run(list_folders_cmd(config, source_type))
    elif args.command == "emails":
        folder = args.folder
        source_type = getattr(args, "source_type", "imap")
        limit = getattr(args, "limit", 50)
        asyncio.run(list_emails_cmd(config, folder, source_type, limit))
    elif args.command == "read":
        asyncio.run(read_email_cmd(config, args.folder, args.uid))
    elif args.command == "create-folder":
        target_account = getattr(args, "target_account", "imap")
        websocket_port = getattr(args, "websocket", None)
        asyncio.run(create_folder_cmd(config, args.folder, target_account, websocket_port))
    elif args.command == "delete-folder":
        target_account = getattr(args, "target_account", "imap")
        websocket_port = getattr(args, "websocket", None)
        asyncio.run(delete_folder_cmd(config, args.folder, target_account, websocket_port))
    elif args.command == "move":
        move_email_cmd(config, args.folder, args.uid, args.dest)
    elif args.command == "copy":
        copy_email_cmd(config, args.folder, args.uid, args.dest)
    elif args.command == "sync":
        dry_run = getattr(args, "dry_run", False)
        sync_transfers(config, db, dry_run=dry_run)
    elif args.command == "transfer":
        move_mode = getattr(args, "move", False)
        rate_limit = getattr(args, "rate_limit", 1.0)
        asyncio.run(transfer_emails(config, db, move=move_mode, rate_limit=rate_limit))
    elif args.command == "dedup":
        dry_run = getattr(args, "dry_run", False)
        dedup_folders(config, dry_run=dry_run)
    elif args.command == "correspondents":
        correspondents_cmd(config, db)
    elif args.command == "refile":
        with db:
            counts = asyncio.run(refile_folder(
                config, db, args.folder, dry_run=args.dry_run, limit=args.limit,
                rate_limit=args.rate_limit,
            ))
        print(", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "No messages")
    elif args.command == "sample":
        n = sample_cmd(config, args.total, args.out, args.seed)
        print(f"Wrote {n} messages to {args.out}")
    elif args.command == "eval":
        with db:
            asyncio.run(eval_cmd(config, db, args.key, args.models, args.disagreements))
    elif args.command == "label":
        with db:
            counts = asyncio.run(label_cmd(config, db, args.key, args.model))
        print(
            f"labeled {counts['labeled']}, skipped {counts['skipped']} (already labeled), "
            f"missing {counts['missing']}, failed {counts['failed']}"
        )
    elif args.command == "derive-rules":
        print("\n".join(
            derive_rules_cmd(config, args.key, args.min_count, args.min_agreement, args.rules)
        ))
    elif args.command == "embed":
        rebuild = getattr(args, "rebuild", False)
        seed_from_imap = getattr(args, "seed_from_imap", False)
        with db:
            asyncio.run(run_embed_command(config, db, rebuild=rebuild, seed_from_imap=seed_from_imap))


if __name__ == "__main__":
    main()

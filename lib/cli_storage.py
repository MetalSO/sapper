"""Offline validation and snapshot commands, independent of the main CLI."""
from pathlib import Path


def register(sub, cmd_validate, cmd_snapshot):
    sp = sub.add_parser(
        "validate",
        help="audit graph JSON, references, and project status without changing files",
    )
    sp.set_defaults(func=cmd_validate)

    sp = sub.add_parser("snapshot", help="offline graph-only SQLite backup or restore to a new --store")
    sp.add_argument("action", choices=("backup", "restore", "upgrade"))
    sp.add_argument("snapshot", help="private SQLite snapshot file")
    sp.add_argument("--out", help="new .sapper.sqlite file for offline snapshot upgrade")
    sp.set_defaults(func=cmd_snapshot)


def snapshot(args, store_type, audit, error) -> int:
    import sqlite3
    if __package__:
        from . import workflow_snapshot as snapshots
    else:
        import workflow_snapshot as snapshots

    store = store_type(Path(args.store))
    path = Path(args.snapshot)
    try:
        if bool(args.out) != (args.action == "upgrade"):
            raise error("--out is required for snapshot upgrade and only valid there")
        if args.action == "backup":
            count = snapshots.backup(store, path, audit)
            print(f"saved {count} graph files to {path} (excludes orgmem.db, logs and attachments)")
        elif args.action == "upgrade":
            count = snapshots.upgrade(path, Path(args.out), store_type, audit)
            print(f"verified {count} graph files and created SQLite v{snapshots.VERSION} snapshot at {args.out}")
        else:
            count = snapshots.restore(path, store, audit)
            print(f"restored {count} graph files to {store.root}")
    except (ValueError, sqlite3.Error) as exc:
        raise error(str(exc)) from exc
    return 0


def validate(args, store_type, audit) -> int:
    store = store_type(Path(args.store))
    store.require()
    with store.locked():
        errors = audit(store)
    if errors:
        print(f"graph invalid: {len(errors)} error(s)")
        for error in errors:
            print(f"  - {error}")
        return 1
    print(f"graph valid: {store.root}")
    return 0

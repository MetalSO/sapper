"""CLI adapter for the organization database."""
import json
from pathlib import Path
import sqlite3
import sys


def register(sub, cmd_org):
    sp = sub.add_parser(
        "org",
        help="organizational memory: dynamic roles, hire/fire lineage, messages, "
             "attempts, technique cards, event replay (SQLite WAL in --store/orgmem.db)",
        description=(
            "The fact graph remembers WHAT we know; org memory remembers WHO did "
            "WHAT, WHO created WHOM, and WHICH attack chains worked — so the "
            "legion's self-built agent topology can be observed, replayed and "
            "evolved. Roles are free-form: scout/soldier/general/communicator are "
            "conventions, not a constraint."
        ),
    )
    sp.add_argument(
        "action",
        choices=["spawn", "retire", "roles", "hire", "tree", "msg", "msgs",
                 "attempt", "attempts", "card", "cards", "replay"],
        help="spawn: new role (--parent links lineage); retire: 撤换; roles: list; "
             "hire: link two roles; tree: ancestors+descendants; msg/msgs: org mail; "
             "attempt/attempts: per-challenge tries; card/cards: technique cards; "
             "replay: full org history since an event id",
    )
    sp.add_argument("name", nargs="?", default=None, help="role name (spawn)")
    sp.add_argument("--kind", "-k", default=None,
                    help="role kind (spawn, default soldier) / message kind (msg) / "
                         "kind filter (msgs)")
    sp.add_argument("--by", default=None, help="creator label, e.g. commander or r3 (spawn)")
    sp.add_argument("--parent", type=int, default=None, help="parent role id (spawn, hire)")
    sp.add_argument("--child", type=int, default=None, help="child role id (hire)")
    sp.add_argument("--reason", default=None, help="why this hire/spawn (spawn, hire)")
    sp.add_argument("--role-id", "-r", type=int, default=None,
                    help="role id (retire, tree, msgs, attempt, card)")
    sp.add_argument("--status", default=None, choices=["active", "retired"],
                    help="filter roles by status")
    sp.add_argument("--from-role", type=int, default=None, help="sender role id (msg)")
    sp.add_argument("--to-role", type=int, default=None,
                    help="recipient role id (msg); omit = broadcast")
    sp.add_argument("--challenge", "-C", default=None, help="challenge code (attempt, attempts)")
    sp.add_argument("--approach", default=None, help="what was tried (attempt)")
    sp.add_argument("--result", default=None,
                    help="success | fail | partial (attempt)")
    sp.add_argument("--evidence", default=None, help="fact id / output ref (attempt)")
    sp.add_argument("--title", "-t", default=None, help="card title (card)")
    sp.add_argument("--tag", default=None, action="append",
                    help="applies-to tag (card, repeatable) | filter (cards)")
    sp.add_argument("--steps", default=None, help="card steps (card); stdin if omitted")
    sp.add_argument("--since", type=int, default=0, help="replay after this event id")
    sp.add_argument("--limit", "-n", type=int, default=None)
    sp.add_argument("body", nargs="*", help="message body (msg); stdin if omitted")
    sp.set_defaults(func=cmd_org)


def run(args, error) -> int:
    if __package__:
        from . import orgmem
    else:
        import orgmem

    act = args.action
    if args.limit is not None and args.limit < 0:
        raise error("--limit must be a non-negative integer")

    def need(value, what):
        if value is None or (isinstance(value, str) and not value.strip()):
            raise error(f"org {act}: missing {what}")
        return value

    try:
        om = orgmem.OrgMemory(Path(args.store).resolve() / "orgmem.db")
        if act == "spawn":
            rid = om.create_role(need(args.name, "role name"),
                                 args.kind or "soldier", created_by=args.by)
            print(f"r{rid}\t{args.kind}\t{args.name}")
            if args.parent is not None:
                om.add_lineage(args.parent, rid, reason=args.reason)
                print(f"lineage\tr{args.parent} -> r{rid}\t{args.reason or ''}")
            return 0
        if act == "retire":
            om.retire_role(need(args.role_id, "--role-id"))
            print(f"r{args.role_id}\tretired")
            return 0
        if act == "roles":
            roles = om.list_roles(status=args.status)
            if not roles:
                print("(no roles)")
                return 0
            for r in roles:
                by = f" by={r['created_by']}" if r.get("created_by") else ""
                print(f"r{r['role_id']}\t{r['status']}\t{r['kind']}\t{r['name']}{by}")
            return 0
        if act == "hire":
            lid = om.add_lineage(need(args.parent, "--parent"),
                                 need(args.child, "--child"), reason=args.reason)
            print(f"l{lid}\tr{args.parent} -> r{args.child}\t{args.reason or ''}")
            return 0
        if act == "tree":
            rid = need(args.role_id, "--role-id")
            for anc in om.lineage_ancestors(rid):
                print(f"ancestor\tr{anc}")
            for desc in om.lineage_descendants(rid):
                print(f"descendant\tr{desc}")
            return 0
        if act == "msg":
            words = ([args.name] if args.name else []) + list(args.body)
            body = " ".join(words) if words else sys.stdin.read().strip()
            if not body:
                raise error("org msg: empty body")
            mid = om.send_message(need(args.from_role, "--from-role"),
                                  args.to_role, args.kind or "intel", body)
            print(f"m{mid}\tr{args.from_role} -> r{args.to_role or '*'}\t"
                  f"[{args.kind or 'intel'}]")
            return 0
        if act == "msgs":
            if args.role_id is not None:
                msgs = om.messages_for_role(args.role_id, kind=args.kind, limit=args.limit)
            else:
                msgs = om.list_messages(kind=args.kind)
                if args.limit is not None:
                    msgs = msgs[:args.limit]
            for m in msgs:
                print(f"m{m['id']}\tr{m['from_role']} -> r{m.get('to_role') or '*'}\t"
                      f"[{m['kind']}]\t{m['body'][:120]}")
            return 0
        if act == "attempt":
            aid = om.record_attempt(need(args.challenge, "--challenge"),
                                    need(args.role_id, "--role-id"),
                                    need(args.approach, "--approach"),
                                    need(args.result, "--result"),
                                    evidence=args.evidence)
            print(f"a{aid}\t{args.challenge}\tr{args.role_id}\t{args.result}")
            return 0
        if act == "attempts":
            code = need(args.challenge, "--challenge")
            summary = om.attempt_summary(code)
            print(f"{code}\t{json.dumps(summary['by_result'], ensure_ascii=False)}")
            for a in om.attempts_for_challenge(code):
                print(f"a{a['id']}\tr{a['role_id']}\t{a['result']}\t{a['approach'][:100]}")
            return 0
        if act == "card":
            steps = args.steps or sys.stdin.read().strip()
            cid = om.create_technique_card(
                need(args.title, "--title"),
                applies_to=args.tag or [], steps=steps,
                source={"role_id": args.role_id} if args.role_id else {},
            )
            print(f"c{cid}\t{args.title}")
            return 0
        if act == "cards":
            cards = om.technique_cards(tag=args.tag[0] if args.tag else None)
            if not cards:
                print("(no technique cards)")
                return 0
            for c in cards:
                tags = ",".join(c.get("applies_to") or [])
                print(f"c{c['id']}\t[{tags}]\t{c['title']}")
            return 0
        if act == "replay":
            events = om.replay(since_event_id=args.since, limit=args.limit)
            for e in events:
                print(f"e{e['event_id']}\t{e['created_at']}\t{e['type']}\t"
                      f"{json.dumps(e['payload'], ensure_ascii=False)[:140]}")
            if not events:
                print(f"(no events since e{args.since}; total={om.event_count()})")
            return 0
        raise error(f"unknown org action {act!r}")
    except (orgmem.OrgMemError, sqlite3.Error) as exc:
        raise error(str(exc)) from exc

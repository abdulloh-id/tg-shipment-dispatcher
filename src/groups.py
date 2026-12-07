"""
python src/groups.py add @fulon_group @other_group
python src/groups.py folders
python src/groups.py folder "Folder name"
python src/groups.py import
python src/groups.py check          # re-enable groups where no real ban exists
python src/groups.py list
python src/groups.py on|off|remove <id>
"""
import argparse
import asyncio

from telethon import utils
from telethon.errors import FloodWaitError
from telethon.tl.functions.channels import GetFullChannelRequest
from telethon.tl.functions.messages import GetDialogFiltersRequest
from telethon.tl.types import Channel, Chat, DialogFilterDefault

from common import MIN_MEMBERS, get_client, get_db

ALLOW_BROADCAST = False  # True = also save broadcast channels (you can only post there as admin)
TOO_SMALL = "too_small"


async def get_members(client, entity) -> int | None:
    """Subscriber count, or None if it can't be read."""
    if isinstance(entity, Chat):
        return getattr(entity, "participants_count", None)
    for attempt in range(2):
        try:
            full = await client(GetFullChannelRequest(entity))
            return full.full_chat.participants_count
        except FloodWaitError as e:
            print(f"FLOOD while reading members, waiting {e.seconds}s")
            await asyncio.sleep(e.seconds + 1)
        except Exception as e:
            print(f"WARN could not read members of {entity.title}: {type(e).__name__}")
            return None
    return None


async def save_group(db, client, entity) -> str | None:
    """Returns NEW / OK / OFF / ON (or None if skipped)."""
    if not isinstance(entity, (Chat, Channel)):
        print(f"SKIP {getattr(entity, 'id', '?')} (not a group/channel)")
        return None
    if isinstance(entity, Channel) and entity.broadcast and not ALLOW_BROADCAST:
        print(f"SKIP {entity.title} (broadcast channel)")
        return None

    tg_id = utils.get_peer_id(entity)
    username = getattr(entity, "username", None)
    members = await get_members(client, entity)
    await asyncio.sleep(1)  # be gentle with GetFullChannel

    small = members is not None and members < MIN_MEMBERS
    row = db.execute(
        "SELECT active, last_error FROM groups WHERE tg_id = ?", (tg_id,)
    ).fetchone()

    if row is None:
        db.execute(
            """INSERT INTO groups (tg_id, username, title, members, active, last_error)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (tg_id, username, entity.title, members,
             0 if small else 1, TOO_SMALL if small else None),
        )
        status = "OFF " if small else "NEW "
    else:
        db.execute(
            "UPDATE groups SET username = ?, title = ?, members = ? WHERE tg_id = ?",
            (username, entity.title, members, tg_id),
        )
        status = "OK  "
        if small and row["active"]:
            db.execute(
                "UPDATE groups SET active = 0, last_error = ? WHERE tg_id = ?",
                (TOO_SMALL, tg_id),
            )
            status = "OFF "
        elif not small and members is not None and not row["active"] \
                and row["last_error"] == TOO_SMALL:
            db.execute(
                "UPDATE groups SET active = 1, last_error = NULL, last_error_at = NULL WHERE tg_id = ?",
                (tg_id,),
            )
            status = "ON  "
    db.commit()

    note = f"  (< {MIN_MEMBERS}, disabled)" if status == "OFF " else ""
    print(f"{status} {tg_id}  @{username or '-'}  {entity.title}  [{members if members is not None else '?'}]{note}")
    return status


def folder_title(f) -> str:
    t = f.title
    return getattr(t, "text", t)  # newer layers wrap the title in TextWithEntities


async def get_filters(client):
    res = await client(GetDialogFiltersRequest())
    filters = getattr(res, "filters", res)  # layer-dependent: object or plain list
    return [f for f in filters if not isinstance(f, DialogFilterDefault)]


def print_summary(counts: dict):
    print("Done: " + ", ".join(f"{v} {k.strip().lower()}" for k, v in counts.items() if v))


async def check_bans(db, client):
    """Re-enable groups disabled by UserBannedInChannelError where no real ban exists."""
    rows = db.execute(
        "SELECT id, tg_id, title FROM groups WHERE last_error = 'UserBannedInChannelError'"
    ).fetchall()
    restored = 0
    for r in rows:
        try:
            entity = await client.get_entity(r["tg_id"])
            perms = await client.get_permissions(entity, "me")
            if perms.is_banned:
                print(f"BANNED  {r['id']} {r['title']} (real group ban)")
            else:
                db.execute(
                    """UPDATE groups SET active = 1, last_error = NULL, last_error_at = NULL,
                       ban_strikes = 0, last_ban_day = NULL WHERE id = ?""",
                    (r["id"],),
                )
                db.commit()
                restored += 1
                print(f"CLEAR   {r['id']} {r['title']} -> re-enabled")
        except FloodWaitError as e:
            print(f"FLOOD, waiting {e.seconds}s")
            await asyncio.sleep(e.seconds + 1)
        except Exception as e:
            print(f"UNSURE  {r['id']} {r['title']}: {type(e).__name__}")
        await asyncio.sleep(2)
    print(f"Done: {restored} re-enabled")


async def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("list")
    sub.add_parser("folders")
    sub.add_parser("import")
    sub.add_parser("check")
    p = sub.add_parser("add");    p.add_argument("peers", nargs="+")
    p = sub.add_parser("folder"); p.add_argument("name")
    for c in ("on", "off", "remove"):
        p = sub.add_parser(c); p.add_argument("id", type=int)
    args = ap.parse_args()
    cmd = args.cmd or "list"

    db = get_db()

    if cmd == "list":
        for r in db.execute("SELECT * FROM groups"):
            state = "on" if r["active"] else f"off ({r['last_error'] or 'manual'})"
            if r["active"] and r["ban_strikes"]:
                state = f"on (suspect {r['ban_strikes']}/2)"
            m = r["members"] if r["members"] is not None else "?"
            print(f"{r['id']}\t{r['tg_id']}\t@{r['username'] or '-'}\t{r['title']}\t{m}\t{state}")
        return
    if cmd in ("on", "off"):
        db.execute("UPDATE groups SET active = ? WHERE id = ?", (1 if cmd == "on" else 0, args.id))
        db.commit()
        return
    if cmd == "remove":
        db.execute("DELETE FROM groups WHERE id = ?", (args.id,))
        db.commit()
        return

    # Commands below need Telegram
    counts = {"NEW ": 0, "OK  ": 0, "OFF ": 0, "ON  ": 0}

    def count(status):
        if status:
            counts[status] += 1

    async with get_client() as client:
        await client.get_dialogs()  # fills the entity cache so IDs resolve

        if cmd == "check":
            await check_bans(db, client)
            return

        if cmd == "add":
            for peer in args.peers:
                try:
                    key = int(peer) if peer.lstrip("-").isdigit() else peer
                    count(await save_group(db, client, await client.get_entity(key)))
                except Exception as e:
                    print(f"FAIL {peer}: {e}")

        elif cmd == "import":
            async for d in client.iter_dialogs():
                if d.is_group or d.is_channel:
                    count(await save_group(db, client, d.entity))

        elif cmd == "folders":
            for f in await get_filters(client):
                n = len(f.include_peers) + len(f.pinned_peers)
                print(f"{f.id}\t{folder_title(f)}\t({n} explicit chats)")
            return

        elif cmd == "folder":
            want = args.name.lower()
            found = next(
                (f for f in await get_filters(client)
                 if folder_title(f).lower() == want or str(f.id) == want),
                None,
            )
            if not found:
                print("Folder not found. Run: python src/groups.py folders")
                return

            ids = set()
            for p in list(found.pinned_peers) + list(found.include_peers):
                try:
                    ids.add(utils.get_peer_id(p))
                except Exception:
                    pass  # users, bots, etc.

            if getattr(found, "groups", False):  # rule-based "Groups" folder
                async for d in client.iter_dialogs():
                    if d.is_group:
                        ids.add(d.id)

            for p in getattr(found, "exclude_peers", []):
                try:
                    ids.discard(utils.get_peer_id(p))
                except Exception:
                    pass

            for i in ids:
                try:
                    count(await save_group(db, client, await client.get_entity(i)))
                except Exception as e:
                    print(f"FAIL {i}: {e}")

    print_summary(counts)


asyncio.run(main())

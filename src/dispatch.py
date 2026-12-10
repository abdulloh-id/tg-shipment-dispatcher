"""
Sends ONE block from shipments.txt to every active group, then exits.
Blocks are separated by a divider line; each run sends the next block in order.

python src/dispatch.py                       # next block in rotation
python src/dispatch.py --random              # random block instead
python src/dispatch.py --block=2             # force block 2 (rotation not changed)
python src/dispatch.py --delay-min=30 --delay-max=120
"""

import argparse
import asyncio
import random
import re
from datetime import date, datetime

from telethon import errors
from telethon.errors import FloodWaitError

from common import BASE, get_client, get_db

SHIPMENT_FILE = BASE / "shipments.txt"
MAX_LEN = 4096  # Telegram's text message limit
BAN_STRIKES_LIMIT = 2  # ban errors on separate days before a group is disabled

# A divider is a line with only 3+ dashes, asterisks or equals signs,
# spaces/tabs allowed around and between them: ---, - - -, ***, * * *, ===, = = =
DIVIDER = re.compile(
    r"^[ \t]*(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:=[ \t]*){3,})$",
    re.M,
)

# Disabled immediately. UserBannedInChannelError is handled separately, because
# Telegram also returns it when the whole account is spam-limited.
IMMEDIATE = (
    errors.ChatWriteForbiddenError,
    errors.ChatAdminRequiredError,
    errors.ChannelPrivateError,
    errors.UserKickedError,
    errors.UserNotParticipantError,
)


def log(msg: str):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def load_blocks() -> list[str]:
    text = SHIPMENT_FILE.read_text(encoding="utf-8")
    return [b.strip() for b in DIVIDER.split(text) if b.strip()]


def disable_group(db, tg_id: int, reason: str):
    db.execute(
        "UPDATE groups SET active = 0, last_error = ?, last_error_at = ? WHERE tg_id = ?",
        (reason, datetime.now().isoformat(timespec="seconds"), tg_id),
    )
    db.commit()


def record_ban(db, tg_id: int) -> tuple[int, bool]:
    """Count a ban error (once per day). Returns (strikes, disabled)."""
    row = db.execute(
        "SELECT ban_strikes, last_ban_day FROM groups WHERE tg_id = ?", (tg_id,)
    ).fetchone()
    today = date.today().isoformat()
    strikes = row["ban_strikes"]
    if row["last_ban_day"] != today:
        strikes += 1
    disabled = strikes >= BAN_STRIKES_LIMIT
    db.execute(
        """UPDATE groups SET ban_strikes = ?, last_ban_day = ?, last_error = ?,
            last_error_at = ?, active = ? WHERE tg_id = ?""",
        (
            strikes,
            today,
            "UserBannedInChannelError",
            datetime.now().isoformat(timespec="seconds"),
            0 if disabled else 1,
            tg_id,
        ),
    )
    db.commit()
    return strikes, disabled


def clear_ban(db, tg_id: int):
    db.execute(
        """UPDATE groups SET ban_strikes = 0, last_ban_day = NULL, last_error = NULL,
            last_error_at = NULL WHERE tg_id = ? AND ban_strikes > 0""",
        (tg_id,),
    )
    db.commit()


def get_last_block(db) -> int:
    row = db.execute("SELECT value FROM state WHERE key = 'last_block'").fetchone()
    return int(row["value"]) if row else -1


def set_last_block(db, index: int):
    db.execute(
        "INSERT INTO state (key, value) VALUES ('last_block', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (str(index),),
    )
    db.commit()


async def main(delay_min: int, delay_max: int, chunk: bool, use_random: bool, forced: int | None):
    if not SHIPMENT_FILE.exists():
        log(f"{SHIPMENT_FILE.name} not found")
        return

    db = get_db()

    if chunk:
        blocks = load_blocks()
        if not blocks:
            log(f"{SHIPMENT_FILE.name} is empty")
            return

        last = get_last_block(db)
        if forced is not None:
            if not 1 <= forced <= len(blocks):
                log(f"--block must be between 1 and {len(blocks)}")
                return
            index = forced - 1
        elif use_random:
            index = random.randrange(len(blocks))
        else:
            index = (last + 1) % len(blocks)  # modulo also survives edits to the file

        text = blocks[index]
        label = f"Chunk {index + 1} of {len(blocks)}"
    else:
        text = SHIPMENT_FILE.read_text(encoding="utf-8").strip()
        if not text:
            log(f"{SHIPMENT_FILE.name} is empty")
            return
        index = None
        label = "Whole post"

    if len(text) > MAX_LEN:
        log(f"{label} is {len(text)} chars, over the {MAX_LEN} limit")
        return

    groups = list(
        db.execute(
            "SELECT tg_id, username, title FROM groups WHERE active = 1"
        ).fetchall()
    )
    if not groups:
        log("No active groups")
        return
    random.shuffle(groups)  # different order every run

    counts = {"sent": 0, "suspect": 0, "banned": 0, "slow": 0, "failed": 0}

    async with get_client() as client:
        await client.get_dialogs()  # populate entity cache
        log(
            f"{label} -> {len(groups)} groups, "
            f"{delay_min}-{delay_max}s between each"
        )

        for i, g in enumerate(groups):
            try:
                await client.send_message(g["tg_id"], text, parse_mode=None)
                counts["sent"] += 1
                clear_ban(db, g["tg_id"])
                log(f"OK      {g['tg_id']} {g['title']}")
            except FloodWaitError as e:
                log(f"FLOOD   {g['tg_id']}: Telegram asked to wait {e.seconds}s, stopping the run")
                break
            except errors.SlowModeWaitError as e:
                counts["slow"] += 1
                log(f"SLOW    {g['tg_id']} {g['title']}: slow mode, {e.seconds}s left, skipped")
            except errors.UserBannedInChannelError:
                strikes, disabled = record_ban(db, g["tg_id"])
                if disabled:
                    counts["banned"] += 1
                    log(f"BAN     {g['tg_id']} {g['title']}: ban error on {strikes} days -> disabled")
                else:
                    counts["suspect"] += 1
                    log(f"SUSPECT {g['tg_id']} {g['title']}: ban error, strike {strikes}/{BAN_STRIKES_LIMIT}")
            except IMMEDIATE as e:
                counts["banned"] += 1
                disable_group(db, g["tg_id"], type(e).__name__)
                log(f"BAN     {g['tg_id']} {g['title']}: {type(e).__name__} -> disabled")
            except Exception as e:
                counts["failed"] += 1
                log(f"FAIL    {g['tg_id']} {g['title']}: {type(e).__name__}: {e}")

            if i < len(groups) - 1:  # no pointless wait after the last group
                await asyncio.sleep(random.uniform(delay_min, delay_max))

    # Advance the rotation only in chunk mode, if something was sent, and not for --block
    if chunk and counts["sent"] and forced is None:
        set_last_block(db, index)

    log(
        f"Done: {counts['sent']} sent, {counts['suspect']} suspect, {counts['banned']} banned, "
        f"{counts['slow']} slow-mode, {counts['failed']} failed"
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Send the next block of shipments.txt once")
    ap.add_argument("--delay-min", type=int, default=10, metavar="S",
                    help="minimum seconds between groups (default 10)")
    ap.add_argument("--delay-max", type=int, default=30, metavar="S",
                    help="maximum seconds between groups (default 30)")
    ap.add_argument("--chunk", action="store_true",
                    help="send one block per run (blocks split by dividers) instead of the whole file")
    ap.add_argument("--random", action="store_true",
                    help="pick a random block instead of the next one")
    ap.add_argument("--block", type=int, metavar="N",
                    help="send block N (1-based), rotation is left unchanged")
    args = ap.parse_args()

    if (args.random or args.block is not None) and not args.chunk:
        ap.error("--random and --block only work together with --chunk")

    if args.delay_min < 1 or args.delay_max < args.delay_min:
        raise SystemExit("Need 1 <= --delay-min <= --delay-max")

    try:
        asyncio.run(main(args.delay_min, args.delay_max, args.chunk, args.random, args.block))
    except KeyboardInterrupt:
        log("Stopped by user")

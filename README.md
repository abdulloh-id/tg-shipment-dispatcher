# Telegram shipment dispatcher

> **Disclaimer:** this tool automates a Telegram user account. Telegram can restrict or permanently limit accounts that post the same text to many groups, even with delays. Use it at your own risk, only on accounts you can afford to lose. For educational purposes.

A Python script (Telethon) that sends one post from `shipments.txt` to the Telegram groups stored in a local SQLite database, then exits. Posts are rotated: each run sends the next block of the file.

Poetry is used for dependency management in this project.

## Setup

Create a `.env` file in the project root:

```
API_ID=12345678
API_HASH=your_api_hash
SESSION_NAME=userbot
MIN_MEMBERS=500
```

`MIN_MEMBERS` is optional (default 500). The first command that talks to Telegram asks for your phone number, the login code and your 2FA password (if any), then creates the session file. Keep `.env` and `*.session` out of git.

The database (`groups.sqlite`) and its tables are created and upgraded automatically by `src/common.py`.

## Managing groups

```
poetry run python src/groups.py folders                    # list your chat folders
poetry run python src/groups.py folder "Yuk guruhlari"     # import all groups from a folder
poetry run python src/groups.py add @fulon_group           # add one group by username or ID
poetry run python src/groups.py import                     # import ALL groups you are in
poetry run python src/groups.py check                      # re-enable groups where no real ban exists
poetry run python src/groups.py list                       # show saved groups
poetry run python src/groups.py on <id>                    # enable a group
poetry run python src/groups.py off <id>                   # disable a group
poetry run python src/groups.py remove <id>                # delete a group from the DB
```

Re-importing a folder is safe. New chats are added (`NEW`), existing ones are refreshed (`OK`), and disabled groups stay disabled. Chats removed from the folder are not deleted from the DB.

### Minimal group size check

While importing, the script checks each group's member count:

- Groups below `MIN_MEMBERS` (default 500) are saved but disabled with the reason `too_small`.
- If a `too_small` group grows past the limit, the next import re-activates it.
- Groups disabled by a ban or manually with `off` are never re-activated automatically by an import.
- Groups whose member count can't be read (shown as `?`) are left as they are.
- Each group costs one extra API call plus a 1 second pause, so large imports take a while. That is intentional.
- A manual `on` on a small group lasts only until the next import.

`list` shows the member count and the reason a group is off, e.g. `off (too_small)`, or `on (suspect 1/2)` for a group with a ban strike.

### Checking banned groups

`UserBannedInChannelError` can mean a real ban by a group admin, but Telegram also returns it when the whole account is spam-limited. After a restriction is lifted, many groups may still be marked as banned. Run:

```
poetry run python src/groups.py check
```

For each group disabled by that error, the script asks Telegram whether you are really banned there (no message is sent):

- `CLEAR`: no ban exists, the group is re-enabled.
- `BANNED`: a real ban by an admin, the group stays off.
- `UNSURE`: you are not a member or the group is private. Check it by hand.

`CLEAR` means "not banned in that group", not "you can post". It does not prove the account limit is gone.

## Dispatching

```
poetry run python src/dispatch.py                          # send the whole shipments.txt as one post
poetry run python src/dispatch.py --chunk                  # send the next block (one block per run, in rotation)
poetry run python src/dispatch.py --chunk --random         # send a random block
poetry run python src/dispatch.py --chunk --block=2        # send block 2 (rotation is not changed)
poetry run python src/dispatch.py --delay-min=20 --delay-max=90   # custom pause between groups (default 10-30 s)
```

### How it behaves

- **Run once, then exit.** There is no loop or scheduler. Run it by hand when you have a new load to post.
- **One block per run.** Run 1 sends block 1, run 2 sends block 2, and so on, wrapping around. The position is stored in the `state` table of `groups.sqlite`.
- **The rotation only advances if something was sent.** If the first group fails with a flood wait, the same block is tried again next run.
- **Randomized delays.** Each pause between groups is a random value between `--delay-min` and `--delay-max` seconds (default 10-30).
- **Shuffled order.** Groups are posted to in a different order each run.
- **Flood wait stops the run.** If Telegram asks to slow down, the script exits instead of waiting and continuing.
- **Ban errors need two strikes.** A `UserBannedInChannelError` counts as one strike per day. The group stays active at strike 1 (shown as `on (suspect 1/2)` in `list`) and is disabled when the error happens on 2 separate days. A successful send resets the strikes.
- **Other permanent errors disable immediately:** no write permission, admin-only channel, kicked, private or not a member.
- **Slow-mode groups** are skipped for that run.
- **A run full of `SUSPECT` lines is a warning sign.** It may mean the account is limited again. Stop and check @SpamBot before running again.
- **Don't run `groups.py add/folder/import/check` while `dispatch.py` is running.** Both use the same Telegram session file, so you would get "database is locked". `list`, `on`, `off` and `remove` don't touch Telegram and are always safe.

## Formatting and dividers

`shipments.txt` holds one or more posts. See `shipments.txt.example` for the format. Posts are separated by a divider line (alone on its line, spaces and tabs allowed):

| Style | Accepted examples |
|---|---|
| Dashes | `---`, `-----`, `- - -` |
| Asterisks | `***`, `*****`, `* * *` |
| Equals | `===`, `=====`, `= = =` |

- Dividers are not sent, they only split the file. A file without a divider is a single post.
- A line inside a post that consists only of `---`, `***` or `===` would split it. Decorative lines like `━━━━` are safe.
- Telegram's message limit is 4096 characters per post.
- The file is re-read on every run, so you can edit it at any time.

---

# Spam risk

Telegram's anti-spam system is aggressive towards user accounts that post the same text to many groups, and it judges behavior, not content. Plain text without links is not a protection.

**What happened:** an earlier version of this project ran as a scheduler ("send this post to these groups every N minutes"). The account was permanently restricted by Telegram after only one day of use, and the first appeal was rejected. That version has been removed. A simpler run-once script used earlier had not triggered a ban, probably because its volume was much lower. The restriction was later lifted.

**Lessons learned:**

- Never run a loop or scheduler that posts to many groups at a fixed interval.
- Post only when you have a genuinely new load, and keep the details different between posts.
- Keep the number of posts per group low (hours between posts, not minutes), and keep delays between groups long and random.
- If a group bans you, deletes your posts or has slow mode, stop posting there.
- Even manual posting to many groups can trigger limits. Other dispatchers lost their accounts without using any scripts.
- Don't run this on an account you can't afford to lose. A restriction without an end date is possible, and deleting and recreating the account does not remove it.
- After an account limit is lifted, start small: enable only a few groups, use long delays, and add more over a week or two.
- Per-group bans and account-level limits are different things. Use `groups.py check` to tell them apart instead of re-enabling everything.
- For a safer setup, post to your own channel or a bot that people subscribe to.

## License

MIT, see the `LICENSE` file.

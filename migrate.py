from __future__ import annotations

import asyncio
import dataclasses
import datetime
import os
from enum import Enum
from pathlib import Path
from typing import Literal, Sequence, Mapping, Any, LiteralString, List
from typing_extensions import Buffer

import psycopg
import sqlite3

from psycopg import AsyncConnection
from psycopg.sql import SQL, Composed

from types import TracebackType


### DB stuff

class SQLite:

    db_files_path: Path

    def __init__(self):
        db_files_path_env = os.getenv("SQLITE_PATH")
        if db_files_path_env is None:
            print("ERROR: could not find env var SQLITE_PATH")
            exit(1)
        self.db_files_path = Path(db_files_path_env)

    def fetchone(self, db_file: Path | str, query: str, params: tuple[str | Buffer | int | float | None | Any, ...] | Mapping[str, str | Buffer | int | float | None | Any] = ()) -> Any:
        connection = sqlite3.connect(self.db_files_path / db_file)
        cursor = connection.cursor()
        cursor.execute(query, params)
        return cursor.fetchone()

    def fetchall(self, db_file: Path | str, query: str, params: tuple[str | Buffer | int | float | None | Any, ...] | Mapping[str, str | Buffer | int | float | None | Any] = ()) -> List[Any]:
        connection = sqlite3.connect(self.db_files_path / db_file)
        cursor = connection.cursor()
        cursor.execute(query, params)
        return cursor.fetchall()

class Postgres:

    postgres_url: str
    connection: AsyncConnection[tuple[Any, ...]]

    def __init__(self):
        postgres_url = os.getenv("POSTGRES_URL")
        if postgres_url is None:
            print("ERROR: could not find env var POSTGRES_URL")
            exit(1)
        self.postgres_url = postgres_url

    async def init(self) -> Postgres:
        self.connection = await psycopg.AsyncConnection.connect(self.postgres_url)
        return self

    async def execute(self, query: LiteralString | SQL | bytes | Composed, params: Mapping[str, Any] | Sequence[Any] | None = None) -> None:
        async with self.connection.cursor() as cursor:
            await cursor.execute(query, params)
        await self.connection.commit()

    async def fetchone(self, query: LiteralString | SQL | bytes | Composed, params: Mapping[str, Any] | Sequence[Any] | None = None) -> tuple[Any, ...] | None:
        async with self.connection.cursor() as cursor:
            await cursor.execute(query, params)
            output = await cursor.fetchone()
        await self.connection.commit()
        return output

    async def fetchall(self, query: LiteralString | SQL | bytes | Composed, params: Mapping[str, Any] | Sequence[Any] | None = None) -> List[tuple[Any, ...]]:
        async with self.connection.cursor() as cursor:
            await cursor.execute(query, params)
            output = await cursor.fetchall()
        await self.connection.commit()
        return output

    async def close(self):
        await self.connection.commit()
        await self.connection.close()

    async def __aexit__(self, exc_type: type[BaseException] | None, exc_val: BaseException | None, exc_tb: TracebackType | None):
        await self.close()

### transpeak.user

@dataclasses.dataclass
class User(Sequence):
    id: int
    message_count: int
    under_18: bool
    reg_banned: bool
    bio: str | None
    last_seen: datetime.datetime | None
    last_message: str | None

    def __getitem__(self, index: int, /):  # type: ignore[override]
        return (self.id, self.message_count, self.under_18, self.reg_banned, self.bio, self.last_seen, self.last_message)[index]

    def __len__(self) -> int:
        return 7

def get_message_count(lite_db: SQLite, user_id: int) -> tuple[int, str] | None:
    msg_count = lite_db.fetchone("message_count.db", 'SELECT * FROM msgcount WHERE id = ?', (str(user_id),))
    return None if msg_count is None else (int(msg_count[1]), msg_count[2])

def get_is_under18(lite_db: SQLite, user_id: int) -> Literal[True] | None:
    return True if lite_db.fetchone("not18.db", 'SELECT * FROM not18 WHERE id = ?', (str(user_id),)) else None

def get_is_regbanned(lite_db: SQLite, user_id: int) -> Literal[True] | None:
    return True if lite_db.fetchone("regban.db", 'SELECT * FROM regban WHERE id = ?', (str(user_id),)) else None

def get_bio(lite_db: SQLite, user_id: int) -> str | None:
    bio = lite_db.fetchone("bios.db", 'SELECT * FROM bios WHERE user_id = ?', (str(user_id),))
    return None if not bio else bio[2]

def get_last_seen(lite_db: SQLite, user_id: int) -> datetime.datetime | None:
    last_seen = lite_db.fetchone("online.db", 'SELECT * FROM online WHERE id = ?', (str(user_id),))
    return None if not last_seen else datetime.datetime.fromtimestamp(int(last_seen[1]), tz=datetime.timezone.utc)

async def create_user_if_not_exists(lite_db: SQLite, pg_db: Postgres, user_id: int) -> None:

    user_new_db = await pg_db.fetchone('SELECT * FROM transpeak.user WHERE id = %s', (user_id,))

    if user_new_db is not None:
        return

    user = User(user_id, 0, False, False, None, None, None)

    msg_count = get_message_count(lite_db, user_id)
    if msg_count is None:
        print(f"message count for user {user_id} not found, setting to 0")
        user.message_count = 0
    else:
        user.message_count = msg_count[0]
        user.last_message = msg_count[1]

    if get_is_under18(lite_db, user_id):
        user.under_18 = True

    if get_is_regbanned(lite_db, user_id):
        user.reg_banned = True

    user.bio = get_bio(lite_db, user_id)

    user.last_seen = get_last_seen(lite_db, user_id)

    await pg_db.execute('INSERT INTO transpeak.user VALUES (%s, %s, %s, %s, %s, %s, %s)', user)



### transpeak.watchlist

async def create_watchlist_entry(lite_db: SQLite, pg_db: Postgres, user_id: int, description: str):
    await create_user_if_not_exists(lite_db, pg_db, user_id)
    await pg_db.execute('INSERT INTO transpeak.watchlist VALUES (%s, %s) ON CONFLICT (user_id) DO NOTHING', (user_id, description))

def get_watchlist(lite_db: SQLite):
    return lite_db.fetchall("watchlist.db", 'SELECT * FROM watchlist')

async def migrate_watchlist(lite_db: SQLite, pg_db: Postgres):
    watchlist = get_watchlist(lite_db)

    for entry in watchlist:
        try:
            await create_watchlist_entry(lite_db, pg_db, int(entry[0]), entry[1])
        except Exception as e:
            print(f"[ERROR] Failed to migrate watchlist {entry}: {e}")

### transpeak.vc_watch

async def create_vc_watch_entry(lite_db: SQLite, pg_db: Postgres, user_id: int, reason: str | None = None):
    await create_user_if_not_exists(lite_db, pg_db, user_id)
    await pg_db.execute('INSERT INTO transpeak.vc_watch VALUES (%s, %s) ON CONFLICT (user_id) DO NOTHING', (user_id, reason))

def get_vc_watch(lite_db: SQLite):
    return lite_db.fetchall("vcwatch.db", "SELECT * FROM vcwatch;")

async def migrate_vc_watch(lite_db: SQLite, pg_db: Postgres):
    vc_wl = get_vc_watch(lite_db)
    for entry in vc_wl:
        try:
            await create_vc_watch_entry(lite_db, pg_db, int(entry[0]))
        except Exception as e:
            print(f"[ERROR] Failed to migrate vc watchlist {entry}: {e}")

### transpeak.special_considerations

async def create_special_considerations_entry(lite_db: SQLite, pg_db: Postgres, user_id: int, description: str):
    await create_user_if_not_exists(lite_db, pg_db, user_id)
    await pg_db.execute('INSERT INTO transpeak.special_considerations VALUES (%s, %s) ON CONFLICT (user_id) DO NOTHING', (user_id, description))

def get_special_considerations(lite_db: SQLite):
    return lite_db.fetchall("sc.db", 'SELECT * FROM sc;')

async def migrate_special_considerations(lite_db: SQLite, pg_db: Postgres):
    sc_list = get_special_considerations(lite_db)
    for entry in sc_list:
        try:
            await create_special_considerations_entry(lite_db, pg_db, int(entry[0]), entry[1])
        except Exception as e:
            print(f"[ERROR] Failed to migrate special considerations {entry}: {e}")

### transpeak.names

async def create_name_entry(lite_db: SQLite, pg_db: Postgres, user_id: int, name: str, timestamp: datetime.datetime):
    await create_user_if_not_exists(lite_db, pg_db, user_id)
    await pg_db.execute('''
                        INSERT INTO transpeak.names (user_id, name, timestamp) 
                        SELECT %s, %s, %s
                        WHERE NOT EXISTS (
                            SELECT 1 FROM transpeak.names
                            WHERE user_id = %s AND name = %s AND timestamp = %s
                        )
                        ''',
                        (user_id, name, timestamp, user_id, name, timestamp))

def get_name_list(lite_db: SQLite):
    return lite_db.fetchall("names.db", "SELECT * FROM names;")

async def migrate_names(lite_db: SQLite, pg_db: Postgres):
    name_list = get_name_list(lite_db)
    for entry in name_list:
        try:
            await create_name_entry(lite_db, pg_db, int(entry[0]), entry[1], datetime.datetime.fromtimestamp(int(entry[2]), tz=datetime.timezone.utc))
        except Exception as e:
            print(f"[ERROR] Failed to migrate names entry {entry}: {e}")

### transpeak.user_role

async def create_user_role_entries(lite_db: SQLite, pg_db: Postgres, user_id: int, role_list: str):
    await create_user_if_not_exists(lite_db, pg_db, user_id)
    roles = role_list.split(',')
    if roles[0] == '' and len(roles) == 1: return
    for role in roles:
        await pg_db.execute('INSERT INTO transpeak.user_role VALUES (%s, %s) ON CONFLICT (user_id, role_id) DO NOTHING', (user_id, int(role)))

def get_user_role_list(lite_db: SQLite):
    return lite_db.fetchall("roles.db", 'SELECT * FROM roles;')

async def migrate_user_role(lite_db: SQLite, pg_db: Postgres):
    user_role_list = get_user_role_list(lite_db)
    for entry in user_role_list:
        try:
            await create_user_role_entries(lite_db, pg_db, int(entry[0]), entry[1])
        except Exception as e:
            print(f"[ERROR] Failed to migrate user_role entries {entry}: {e}")

### transpeak.message_count_week

async def create_msg_count_week_entry(lite_db: SQLite, pg_db: Postgres, user_id: int, week: int, count: int):
    await create_user_if_not_exists(lite_db, pg_db, user_id)
    await pg_db.execute('INSERT INTO transpeak.message_count_week VALUES (%s, %s, %s) ON CONFLICT (user_id, week) DO NOTHING', (user_id, week, count))

def get_msg_count_week_list(lite_db: SQLite):
    return lite_db.fetchall("message_count_week.db", 'SELECT * FROM msgcount_week;')

async def migrate_msg_count_week(lite_db: SQLite, pg_db: Postgres):
    msg_count_week_list = get_msg_count_week_list(lite_db)
    for entry in msg_count_week_list:
        try:
            await create_msg_count_week_entry(lite_db, pg_db, int(entry[0]), int(entry[1]), int(entry[2]))
        except Exception as e:
            print(f"[ERROR] Failed to migrate msg_count_week entry {entry}: {e}")

### transpeak.warn

# transpeak.warn_type
class WarnType(Enum):
    Soft = 'soft'
    Hard = 'hard'
    Staff = 'staff'

async def create_warn_entry(lite_db: SQLite, pg_db: Postgres, user_id: int, reason: str, issuer_id: int, timestamp: datetime.datetime, warn_type: WarnType):
    await create_user_if_not_exists(lite_db, pg_db, user_id)
    await create_user_if_not_exists(lite_db, pg_db, issuer_id)
    warn_type_str = warn_type.value
    await pg_db.execute(
        '''
        INSERT INTO transpeak.warn (user_id, reason, issuer_id, warn_timestamp, warn_type) 
        SELECT %s, %s, %s, %s, %s::transpeak.warn_type
        WHERE NOT EXISTS (
            SELECT 1 FROM transpeak.warn
            WHERE user_id = %s AND warn_timestamp = %s AND warn_type = %s::transpeak.warn_type AND issuer_id = %s
        )
        ''',
        (user_id, reason, issuer_id, timestamp, warn_type_str, user_id, timestamp, warn_type_str, issuer_id)
    )

def get_hard_warns(lite_db: SQLite):
    return lite_db.fetchall("warns.db", 'SELECT * FROM warns;')

def get_soft_warns(lite_db: SQLite):
    return lite_db.fetchall("softwarns.db", 'SELECT * FROM warns;')

def get_staff_warns(lite_db: SQLite):
    return lite_db.fetchall("staffwarnings.db", 'SELECT * FROM staffwarnings;')

async def migrate_warns(lite_db: SQLite, pg_db: Postgres):
    hard_warn_list = get_hard_warns(lite_db)
    for entry in hard_warn_list:
        try:
            await create_warn_entry(lite_db, pg_db, int(entry[0]), entry[1], int(entry[2]), datetime.datetime.fromtimestamp(int(entry[3]), tz=datetime.timezone.utc), WarnType.Hard)
        except Exception as e:
            print(f"[ERROR] Failed to migrate hard warn {entry}: {e}")
    soft_warn_list = get_soft_warns(lite_db)
    for entry in soft_warn_list:
        try:
            await create_warn_entry(lite_db, pg_db, int(entry[0]), entry[1], int(entry[2]), datetime.datetime.fromtimestamp(int(entry[3]), tz=datetime.timezone.utc), WarnType.Soft)
        except Exception as e:
            print(f"[ERROR] Failed to migrate soft warn {entry}: {e}")
    staff_warn_list = get_staff_warns(lite_db)
    for entry in staff_warn_list:
        try:
            await create_warn_entry(lite_db, pg_db, int(entry[0]), entry[1], int(entry[2]), datetime.datetime.fromtimestamp(int(entry[3]), tz=datetime.timezone.utc), WarnType.Staff)
        except Exception as e:
            print(f"[ERROR] Failed to migrate staff warn {entry}: {e}")

### transpeak.ban

# transpeak.ban_type
class BanType(Enum):
    Permanent = "permanent"
    Temporary = "temporary"
    VC = "vc"
    VCSoft = "vc_soft"

async def create_ban_entry(lite_db: SQLite, pg_db: Postgres, user_id: int, reason: str, issuer_id: int, timestamp: datetime.datetime, ban_type: BanType):
    await create_user_if_not_exists(lite_db, pg_db, user_id)
    await create_user_if_not_exists(lite_db, pg_db, issuer_id)
    await pg_db.execute('''
                        INSERT INTO transpeak.ban (user_id, reason, issuer_id, ban_timestamp, ban_type) 
                        SELECT %s, %s, %s, %s, %s::transpeak.ban_type
                        WHERE NOT EXISTS (
                            SELECT 1 FROM transpeak.ban
                            WHERE user_id = %s AND issuer_id = %s AND ban_timestamp = %s AND ban_type = %s::transpeak.ban_type
                        )
                        ''',
                        (user_id, reason, issuer_id, timestamp, ban_type.value, user_id, issuer_id, timestamp, ban_type.value))

def get_bans(lite_db: SQLite):
    return lite_db.fetchall('bans.db', 'SELECT * FROM bans;')

def get_vc_bans(lite_db: SQLite):
    return lite_db.fetchall('vcban.db', 'SELECT * FROM vcban;')

async def migrate_bans(lite_db: SQLite, pg_db: Postgres):
    ban_list = get_bans(lite_db)
    for entry in ban_list:
        ban_type = BanType.Temporary if entry[4] == 1 else BanType.Permanent
        try:
            await create_ban_entry(lite_db, pg_db, int(entry[0]), entry[3], int(entry[1]), datetime.datetime.fromtimestamp(int(entry[2]) / 1000, tz=datetime.timezone.utc), ban_type)
        except Exception as e:
            print(f"[ERROR] Failed to migrate ban {entry}: {e}")
    vc_ban_list = get_vc_bans(lite_db)
    for entry in vc_ban_list:
        ban_type = BanType.VC if entry[4] == "False" else BanType.VCSoft
        try:
            await create_ban_entry(lite_db, pg_db, int(entry[0]), entry[1], int(entry[2]), datetime.datetime.fromtimestamp(int(entry[3]), tz=datetime.timezone.utc), ban_type)
        except Exception as e:
            print(f"[ERROR] Failed to migrate vc ban {entry}: {e}")

### transpeak.event

# transpeak.event_type
class EventType(Enum):
    Reminder = "reminder"
    StaffReminder = "staff_reminder"
    TempBanExpiry = "temp_ban_expiry"

async def create_event_entry(lite_db: SQLite, pg_db: Postgres, fire_time: datetime.datetime, event_type: EventType, data: str):
    await pg_db.execute('''
                        INSERT INTO transpeak.event (fire_time, type, data) 
                        SELECT %s, %s::transpeak.event_type, %s::json
                        WHERE NOT EXISTS (
                            SELECT 1 FROM transpeak.event
                            WHERE fire_time = %s AND type = %s::transpeak.event_type AND data::text = %s
                        )
                        ''',
                        (fire_time, event_type.value, data, fire_time, event_type.value, data))

def get_events(lite_db: SQLite):
    return lite_db.fetchall("events.db", 'SELECT * FROM events;')

async def migrate_events(lite_db: SQLite, pg_db: Postgres):
    event_list = get_events(lite_db)
    for entry in event_list:
        # TODO: REMOVE ONCE DB IS UPDATED
        if entry[1] == "selfies-refresh": continue

        if entry[1] == "tempban": entry[1] = "temp_ban_expiry"
        try:
            event_type = EventType(entry[1])
            await create_event_entry(lite_db, pg_db, datetime.datetime.fromtimestamp(int(entry[0]), tz=datetime.timezone.utc), event_type, entry[2])
        except Exception as e:
            print(f"[ERROR] Failed to migrate event {entry}: {e}")

### transpeak.bottom_pinned_message

async def create_bottom_pinned_message_entry(lite_db: SQLite, pg_db: Postgres, channel_id: int, message_id: int):
    await pg_db.execute('INSERT INTO transpeak.bottom_pinned_message VALUES (%s, %s) ON CONFLICT (channel_id) DO NOTHING', (channel_id, message_id))

def get_bottom_pinned_messages(lite_db: SQLite):
    return lite_db.fetchall("events.db", 'SELECT * FROM bottom_pinned_msgs;')

async def migrate_bottom_pinned_messages(lite_db: SQLite, pg_db: Postgres):
    bottom_pinned_messages_list = get_bottom_pinned_messages(lite_db)
    for entry in bottom_pinned_messages_list:
        try:
            await create_bottom_pinned_message_entry(lite_db, pg_db, int(entry[0]), int(entry[1]))
        except Exception as e:
            print(f"[ERROR] Failed to migrate bottom pinned message {entry}: {e}")

async def run(lite_db: SQLite, pg_db: Postgres):
    await pg_db.init()
    await migrate_watchlist(lite_db, pg_db)
    await migrate_vc_watch(lite_db, pg_db)
    await migrate_special_considerations(lite_db, pg_db)
    await migrate_names(lite_db, pg_db)
    await migrate_user_role(lite_db, pg_db)
    await migrate_msg_count_week(lite_db, pg_db)
    await migrate_warns(lite_db, pg_db)
    await migrate_bans(lite_db, pg_db)
    await migrate_events(lite_db, pg_db)
    await migrate_bottom_pinned_messages(lite_db, pg_db)
    await pg_db.close()

if __name__ == "__main__":
    sql_lite_db = SQLite()
    postgres_db = Postgres()
    asyncio.run(run(sql_lite_db, postgres_db))
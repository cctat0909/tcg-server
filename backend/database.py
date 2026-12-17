import datetime
import os
import sqlite3
from typing import Any, Dict, List, Optional

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tcg_server.db")

ADMIN_ACCOUNT = "113021114"
ADMIN_PASSWORD = "113021114"

DEFAULT_DAILY_QUESTS = [
    ("play_3_matches", "完成 3 場對戰", 3, 500),
    ("win_1_match", "獲得 1 場對戰勝利", 1, 800),
    ("trigger_5_effects", "於對戰中發動 5 次技能或陷阱", 5, 600),
]


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = get_conn()
    cur = conn.cursor()

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS members (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT UNIQUE NOT NULL,
            account TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            password TEXT NOT NULL,
            phone TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'user',
            wins INTEGER NOT NULL DEFAULT 0,
            losses INTEGER NOT NULL DEFAULT 0,
            currency INTEGER NOT NULL DEFAULT 10000,
            created_at TEXT NOT NULL
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_quests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            member_id INTEGER NOT NULL,
            quest_date TEXT NOT NULL,
            quest_key TEXT NOT NULL,
            title TEXT NOT NULL,
            progress INTEGER NOT NULL DEFAULT 0,
            target INTEGER NOT NULL,
            reward_currency INTEGER NOT NULL,
            claimed INTEGER NOT NULL DEFAULT 0,
            UNIQUE(member_id, quest_date, quest_key),
            FOREIGN KEY(member_id) REFERENCES members(id) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS owned_cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            member_id INTEGER NOT NULL,
            card_id TEXT NOT NULL,
            count INTEGER NOT NULL DEFAULT 0,
            UNIQUE(member_id, card_id),
            FOREIGN KEY(member_id) REFERENCES members(id) ON DELETE CASCADE
        )
        """
    )

    # 舊資料庫相容補欄位：special_currency / google_email / pending_google_email
    cols = [r["name"] for r in cur.execute("PRAGMA table_info(members)").fetchall()]
    if "special_currency" not in cols:
        cur.execute("ALTER TABLE members ADD COLUMN special_currency INTEGER NOT NULL DEFAULT 1000")
    if "google_email" not in cols:
        cur.execute("ALTER TABLE members ADD COLUMN google_email TEXT NOT NULL DEFAULT ''")
    if "pending_google_email" not in cols:
        cur.execute("ALTER TABLE members ADD COLUMN pending_google_email TEXT NOT NULL DEFAULT ''")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS match_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            member_uid TEXT NOT NULL,
            opponent_type TEXT NOT NULL,
            result TEXT NOT NULL,
            turns INTEGER NOT NULL DEFAULT 0,
            deck_name TEXT NOT NULL DEFAULT '',
            replay_json TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """
    )

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # 預設管理者（學號 113021114）
    cur.execute(
        """
        INSERT OR IGNORE INTO members (uid, account, name, password, phone, role, wins, losses, currency, created_at)
        VALUES (?, ?, ?, ?, ?, 'admin', 0, 0, 999999, ?)
        """,
        ("UID-000000", ADMIN_ACCOUNT, "系統管理者", ADMIN_PASSWORD, "0900-000-000", now),
    )

    # 學校作業規定之 2 筆預設一般會員資料
    seed_users = [
        ("UID-100001", "linyu_0823", "林冠宇", "3280_uynil", "0912-345-678", 12, 8, 15000),
        ("UID-100002", "yijun_0823", "陳怡君", "3280_uynil", "0923-456-789", 18, 10, 22000),
    ]
    for uid, acc, name, pwd, phone, wins, losses, cur_val in seed_users:
        cur.execute(
            """
            INSERT OR IGNORE INTO members (uid, account, name, password, phone, role, wins, losses, currency, created_at)
            VALUES (?, ?, ?, ?, ?, 'user', ?, ?, ?, ?)
            """,
            (uid, acc, name, pwd, phone, wins, losses, cur_val, now),
        )

    conn.commit()
    conn.close()


def next_uid(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT MAX(id) AS max_id FROM members").fetchone()
    n = (row["max_id"] or 0) + 100001
    while True:
        candidate = f"UID-{n}"
        exists = conn.execute("SELECT 1 FROM members WHERE uid = ?", (candidate,)).fetchone()
        if not exists:
            return candidate
        n += 1


def ensure_daily_quests(conn: sqlite3.Connection, member_id: int) -> List[Dict[str, Any]]:
    today = datetime.date.today().isoformat()
    for q_key, title, target, reward in DEFAULT_DAILY_QUESTS:
        conn.execute(
            """
            INSERT OR IGNORE INTO daily_quests
                (member_id, quest_date, quest_key, title, progress, target, reward_currency, claimed)
            VALUES (?, ?, ?, ?, 0, ?, ?, 0)
            """,
            (member_id, today, q_key, title, target, reward),
        )
    conn.commit()
    rows = conn.execute(
        """
        SELECT quest_key, title, progress, target, reward_currency, claimed
        FROM daily_quests
        WHERE member_id = ? AND quest_date = ?
        ORDER BY id ASC
        """,
        (member_id, today),
    ).fetchall()
    return [dict(r) for r in rows]


def member_to_dict(row: sqlite3.Row, include_password: bool = False) -> Dict[str, Any]:
    wins = int(row["wins"])
    losses = int(row["losses"])
    total = wins + losses
    win_rate = round((wins / total) * 100.0, 1) if total > 0 else 0.0
    d = {
        "id": row["id"],
        "uid": row["uid"],
        "account": row["account"],
        "name": row["name"],
        "phone": row["phone"],
        "role": row["role"],
        "wins": wins,
        "losses": losses,
        "total_matches": total,
        "win_rate": win_rate,
        "currency": int(row["currency"]),
        "special_currency": int(row["special_currency"]) if "special_currency" in row.keys() else 1000,
        "google_email": row["google_email"] if "google_email" in row.keys() else "",
        "pending_google_email": row["pending_google_email"] if "pending_google_email" in row.keys() else "",
        "created_at": row["created_at"],
    }
    if include_password:
        d["password"] = row["password"]
    return d


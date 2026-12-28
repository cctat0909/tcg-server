import datetime
import asyncio
import json
import os
import random
import secrets
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from database import (
    ensure_daily_quests,
    get_conn,
    init_db,
    member_to_dict,
    next_uid,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "web"))
CARDS_CATALOG_PATH = os.path.join(BASE_DIR, "cards_catalog.json")

init_db()

app = FastAPI(title="TCG Official Website & Game Server", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 簡易記憶體 Session（支援同時登入一般會員／管理者）
SESSIONS: Dict[str, int] = {}


class RegisterRequest(BaseModel):
    account: str
    name: str
    password: str
    phone: str


class LoginRequest(BaseModel):
    account: str
    password: str


class GuestLoginRequest(BaseModel):
    device_id: str
    local_uid: str = ""


class GoogleInheritRequest(BaseModel):
    google_email: str
    device_id: str = ""


class SecondaryPasswordRequest(BaseModel):
    enabled: bool
    password: str = ""
    current_password: str = ""


class VerifySecondaryPasswordRequest(BaseModel):
    password: str


class DeckEntryModel(BaseModel):
    cardId: str
    count: int


class SaveCloudDeckRequest(BaseModel):
    slot_index: int = 0
    deck_name: str = "我的卡組"
    main_deck: List[DeckEntryModel] = []
    extra_deck: List[DeckEntryModel] = []


class ValidateDeckRequest(BaseModel):
    main_deck: List[DeckEntryModel] = []
    extra_deck: List[DeckEntryModel] = []


class UpdateMemberRequest(BaseModel):
    account: str
    name: str
    password: str
    phone: str
    uid: Optional[str] = None
    currency: Optional[int] = None
    special_currency: Optional[int] = None


class MatchLogUploadRequest(BaseModel):
    member_uid: str
    opponent_type: str = "PPO_AI"
    result: str  # "win" or "loss"
    turns: int = 0
    deck_name: str = ""
    effects_triggered: int = 0
    replay_json: str = ""


class GachaDrawRequest(BaseModel):
    pack_name: str
    count: int = 1  # 1 or 10


class GoogleBindRequest(BaseModel):
    uid: str
    google_email: str


class GoogleConfirmRequest(BaseModel):
    uid: str
    accept: bool = True


class GoogleUnbindRequest(BaseModel):
    uid: str


def get_current_member(authorization: Optional[str]) -> Dict[str, Any]:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="尚未登入，請先登入會員。")
    token = authorization.split(" ", 1)[1].strip()
    member_id = SESSIONS.get(token)
    if not member_id:
        raise HTTPException(status_code=401, detail="登入狀態已過期，請重新登入。")
    conn = get_conn()
    row = conn.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=401, detail="帳號不存在或已被刪除。")
    return dict(row)


def require_admin(authorization: Optional[str]) -> Dict[str, Any]:
    member = get_current_member(authorization)
    if member["role"] != "admin":
        raise HTTPException(status_code=403, detail="權限不足，僅限管理者存取。")
    return member


@app.post("/api/auth/register")
def register(req: RegisterRequest):
    acc = req.account.strip()
    name = req.name.strip()
    pwd = req.password.strip()
    phone = req.phone.strip()
    if not acc or not name or not pwd or not phone:
        raise HTTPException(status_code=400, detail="所有欄位（帳號、姓名、密碼、連絡電話）皆為必填。")

    conn = get_conn()
    exists = conn.execute("SELECT 1 FROM members WHERE account = ?", (acc,)).fetchone()
    if exists:
        conn.close()
        raise HTTPException(status_code=409, detail="此會員帳號已被使用，請更換其他帳號。")

    uid = next_uid(conn)
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute(
        """
        INSERT INTO members (uid, account, name, password, phone, role, wins, losses, currency, created_at)
        VALUES (?, ?, ?, ?, ?, 'user', 0, 0, 10000, ?)
        """,
        (uid, acc, name, pwd, phone, now),
    )
    member_id = cur.lastrowid
    ensure_daily_quests(conn, member_id)
    row = conn.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
    conn.commit()
    conn.close()
    return {"message": "註冊成功！", "member": member_to_dict(row)}


@app.post("/api/auth/login")
def login(req: LoginRequest):
    acc = req.account.strip()
    pwd = req.password.strip()
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM members WHERE account = ? AND password = ?",
        (acc, pwd),
    ).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=401, detail="帳號或密碼錯誤。")

    token = secrets.token_hex(24)
    SESSIONS[token] = row["id"]
    quests = ensure_daily_quests(conn, row["id"]) if row["role"] == "user" else []
    conn.close()
    return {
        "token": token,
        "member": member_to_dict(row, include_password=True),
        "daily_quests": quests,
    }


@app.post("/api/auth/logout")
def logout(authorization: Optional[str] = Header(default=None)):
    if authorization and authorization.startswith("Bearer "):
        token = authorization.split(" ", 1)[1].strip()
        SESSIONS.pop(token, None)
    return {"message": "已登出。"}


def _ensure_guest_columns(conn):
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(members)").fetchall()}
    if "device_id" not in cols:
        conn.execute("ALTER TABLE members ADD COLUMN device_id TEXT DEFAULT ''")
    if "google_email" not in cols:
        conn.execute("ALTER TABLE members ADD COLUMN google_email TEXT DEFAULT ''")
    if "secondary_password_enabled" not in cols:
        conn.execute("ALTER TABLE members ADD COLUMN secondary_password_enabled INTEGER DEFAULT 0")
    if "secondary_password_hash" not in cols:
        conn.execute("ALTER TABLE members ADD COLUMN secondary_password_hash TEXT DEFAULT ''")
    if "special_currency" not in cols:
        conn.execute("ALTER TABLE members ADD COLUMN special_currency INTEGER DEFAULT 0")
    conn.commit()


def _next_recyclable_uid(conn) -> str:
    rows = conn.execute("SELECT uid FROM members").fetchall()
    used = set()
    for r in rows:
        u = (r[0] or "").strip()
        if u.startswith("UID-"):
            try:
                used.add(int(u[4:]))
            except ValueError:
                pass
    num = 100001
    while num in used:
        num += 1
    return f"UID-{num}"


@app.post("/api/auth/guest")
def guest_login(req: GuestLoginRequest):
    dev_id = (req.device_id or "").strip()
    local_uid = (req.local_uid or "").strip()
    if not dev_id:
        raise HTTPException(status_code=400, detail="缺少機器碼 device_id。")

    conn = get_conn()
    _ensure_guest_columns(conn)
    row = None
    is_new = False

    # 1. 若本機仍保留遊戲資料（local_uid），優先登入該帳號
    if local_uid:
        row = conn.execute("SELECT * FROM members WHERE uid = ?", (local_uid,)).fetchone()

    # 2. 若本機無資料（首次安裝或已清除資料），查詢同機器碼「未綁定 Google」的遊客帳號
    if row is None:
        row = conn.execute(
            "SELECT * FROM members WHERE device_id = ? AND (google_email IS NULL OR google_email = '') ORDER BY id DESC LIMIT 1",
            (dev_id,),
        ).fetchone()

    # 3. 若無未綁定遊客帳號（或原帳號已綁定 Google 且本機已清除），建立全新遊客帳號
    if row is None:
        uid = _next_recyclable_uid(conn)
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        acc = f"guest_{uid.lower()}"
        name = f"決鬥者_{uid}"
        cur = conn.execute(
            """
            INSERT INTO members (uid, account, name, password, phone, role, wins, losses, currency, created_at, device_id, google_email, secondary_password_enabled, secondary_password_hash)
            VALUES (?, ?, ?, '', '', 'user', 0, 0, 10000, ?, ?, '', 0, '')
            """,
            (uid, acc, name, now, dev_id),
        )
        ensure_daily_quests(conn, cur.lastrowid)
        row = conn.execute("SELECT * FROM members WHERE id = ?", (cur.lastrowid,)).fetchone()
        conn.commit()
        is_new = True

    token = secrets.token_hex(24)
    SESSIONS[token] = row["id"]
    quests = ensure_daily_quests(conn, row["id"]) if row["role"] == "user" else []
    member_dict = member_to_dict(row, include_password=False)
    member_dict["google_bound"] = bool(row["google_email"]) if "google_email" in row.keys() else False
    member_dict["secondary_password_enabled"] = bool(row["secondary_password_enabled"]) if "secondary_password_enabled" in row.keys() else False
    member_dict["secondary_password"] = (row["secondary_password_hash"] or "") if "secondary_password_hash" in row.keys() else ""
    conn.close()
    return {
        "token": token,
        "is_new_account": is_new,
        "member": member_dict,
        "daily_quests": quests,
    }


@app.post("/api/auth/google_inherit")
def google_inherit_login(req: GoogleInheritRequest):
    email = (req.google_email or "").strip().lower()
    if not email:
        raise HTTPException(status_code=400, detail="請輸入已綁定的 Google 帳號信箱。")

    conn = get_conn()
    _ensure_guest_columns(conn)
    row = conn.execute(
        "SELECT * FROM members WHERE LOWER(google_email) = ? LIMIT 1",
        (email,),
    ).fetchone()
    if row is None:
        conn.close()
        raise HTTPException(status_code=404, detail="找不到此 Google 帳號綁定的遊戲資料。")

    token = secrets.token_hex(24)
    SESSIONS[token] = row["id"]
    quests = ensure_daily_quests(conn, row["id"]) if row["role"] == "user" else []
    member_dict = member_to_dict(row, include_password=False)
    member_dict["google_bound"] = True
    member_dict["secondary_password_enabled"] = bool(row["secondary_password_enabled"]) if "secondary_password_enabled" in row.keys() else False
    member_dict["secondary_password"] = (row["secondary_password_hash"] or "") if "secondary_password_hash" in row.keys() else ""
    conn.close()
    return {
        "token": token,
        "member": member_dict,
        "daily_quests": quests,
    }


@app.post("/api/auth/secondary_password")
def set_secondary_password(req: SecondaryPasswordRequest, authorization: Optional[str] = Header(default=None)):
    member = get_current_member(authorization)
    conn = get_conn()
    _ensure_guest_columns(conn)

    new_pwd = (req.password or "").strip()
    enable = bool(req.enabled) and bool(new_pwd)

    conn.execute(
        "UPDATE members SET secondary_password_enabled = ?, secondary_password_hash = ? WHERE id = ?",
        (1 if enable else 0, new_pwd if enable else "", member["id"]),
    )
    conn.commit()
    conn.close()
    return {
        "message": "二級密碼設定已更新。",
        "secondary_password_enabled": enable,
        "secondary_password": new_pwd if enable else "",
    }


@app.post("/api/auth/delete_account")
def delete_account(authorization: Optional[str] = Header(default=None)):
    member = get_current_member(authorization)
    mid = member["id"]
    uid = member["uid"]
    conn = get_conn()
    _ensure_collection_tables(conn)
    for tbl in ("player_cards", "player_decks", "daily_quests", "owned_cards"):
        try:
            conn.execute(f"DELETE FROM {tbl} WHERE member_id = ?", (mid,))
        except Exception:
            pass
    try:
        conn.execute("DELETE FROM match_logs WHERE member_uid = ?", (uid,))
    except Exception:
        pass
    conn.execute("DELETE FROM members WHERE id = ?", (mid,))
    conn.commit()
    conn.close()

    if authorization and authorization.startswith("Bearer "):
        token = authorization.split(" ", 1)[1].strip()
        SESSIONS.pop(token, None)

    return {"deleted": True, "recycled_uid": uid, "message": "帳號已永久註銷，資料已清除。"}


@app.post("/api/auth/verify_secondary_password")
def verify_secondary_password(req: VerifySecondaryPasswordRequest, authorization: Optional[str] = Header(default=None)):
    member = get_current_member(authorization)
    conn = get_conn()
    _ensure_guest_columns(conn)
    row = conn.execute("SELECT * FROM members WHERE id = ?", (member["id"],)).fetchone()
    conn.close()
    enabled = bool(row["secondary_password_enabled"]) if "secondary_password_enabled" in row.keys() else False
    if not enabled:
        return {"verified": True}
    saved = (row["secondary_password_hash"] or "") if "secondary_password_hash" in row.keys() else ""
    if req.password.strip() != saved:
        raise HTTPException(status_code=403, detail="二級密碼錯誤。")
    return {"verified": True}


# ---------------------------------------------------------------------------
# 伺服器權威：玩家持有卡片庫存 + 卡片特效（主）、雲端卡組存檔與驗證（次）
# ---------------------------------------------------------------------------

STARTER_COLLECTION_CARDS = [
    ("A0001", 3), ("A0002", 3), ("A0003", 3),
    ("B0001", 3), ("B0002", 3), ("B0003", 3), ("B0004", 3), ("B0005", 3),
    ("B0006", 3), ("B0007", 3), ("B0008", 3), ("B0009", 3), ("B000A", 3),
    ("B000B", 3), ("B000C", 3), ("P0001", 3), ("P0002", 3),
    ("E0001", 3), ("E0002", 3), ("S0001", 3), ("S0002", 3), ("T0001", 3),
    ("R0001", 3), ("R0002", 3),
]


def _ensure_collection_tables(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS player_cards (
            member_id INTEGER NOT NULL,
            card_id TEXT NOT NULL,
            count INTEGER NOT NULL DEFAULT 0,
            effect_tier INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (member_id, card_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS player_decks (
            member_id INTEGER NOT NULL,
            slot_index INTEGER NOT NULL,
            deck_name TEXT NOT NULL DEFAULT '我的卡組',
            main_deck_json TEXT NOT NULL DEFAULT '[]',
            extra_deck_json TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (member_id, slot_index)
        )
        """
    )
    conn.commit()


def _get_all_basic_starter_cards():
    master_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cards_master.json")
    if os.path.exists(master_path):
        try:
            data = json.load(open(master_path, encoding="utf-8"))
            basic = []
            for c in data.get("cards", []):
                cid = c.get("cardId", "")
                if cid and "_P1" not in cid and "_P2" not in cid and "_P3" not in cid:
                    basic.append((cid, 3))
            if basic:
                return basic
        except Exception:
            pass
    return STARTER_COLLECTION_CARDS


def _seed_starter_cards_if_empty(conn, member_id: int):
    existing = conn.execute(
        "SELECT COUNT(*) FROM player_cards WHERE member_id = ?", (member_id,)
    ).fetchone()[0]
    if existing == 0:
        for cid, cnt in _get_all_basic_starter_cards():
            conn.execute(
                "INSERT OR IGNORE INTO player_cards (member_id, card_id, count, effect_tier) VALUES (?, ?, ?, 0)",
                (member_id, cid, cnt),
            )
        conn.commit()


@app.get("/api/collection/me")
def get_my_collection(authorization: Optional[str] = Header(default=None)):
    member = get_current_member(authorization)
    conn = get_conn()
    _ensure_collection_tables(conn)
    _seed_starter_cards_if_empty(conn, member["id"])

    card_rows = conn.execute(
        "SELECT card_id, count, effect_tier FROM player_cards WHERE member_id = ? AND count > 0",
        (member["id"],),
    ).fetchall()
    deck_rows = conn.execute(
        "SELECT slot_index, deck_name, main_deck_json, extra_deck_json, updated_at FROM player_decks WHERE member_id = ? ORDER BY slot_index",
        (member["id"],),
    ).fetchall()
    _ensure_guest_columns(conn)
    m_row = conn.execute("SELECT currency, special_currency FROM members WHERE id = ?", (member["id"],)).fetchone()
    conn.close()

    return {
        "uid": member["uid"],
        "currency": m_row["currency"] if m_row else 10000,
        "specialCurrency": m_row["special_currency"] if m_row and m_row["special_currency"] is not None else 0,
        "cards": [
            {"cardId": r["card_id"], "count": r["count"], "effectTier": r["effect_tier"]}
            for r in card_rows
        ],
        "decks": [
            {
                "slotIndex": r["slot_index"],
                "deckName": r["deck_name"],
                "mainDeckJson": r["main_deck_json"],
                "extraDeckJson": r["extra_deck_json"],
                "updatedAt": r["updated_at"],
            }
            for r in deck_rows
        ],
    }


@app.post("/api/decks/save")
def save_cloud_deck(req: SaveCloudDeckRequest, authorization: Optional[str] = Header(default=None)):
    member = get_current_member(authorization)
    conn = get_conn()
    _ensure_collection_tables(conn)
    _seed_starter_cards_if_empty(conn, member["id"])

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    main_json = json.dumps([e.model_dump() for e in req.main_deck], ensure_ascii=False)
    extra_json = json.dumps([e.model_dump() for e in req.extra_deck], ensure_ascii=False)
    conn.execute(
        """
        INSERT INTO player_decks (member_id, slot_index, deck_name, main_deck_json, extra_deck_json, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(member_id, slot_index) DO UPDATE SET
            deck_name = excluded.deck_name,
            main_deck_json = excluded.main_deck_json,
            extra_deck_json = excluded.extra_deck_json,
            updated_at = excluded.updated_at
        """,
        (member["id"], req.slot_index, req.deck_name.strip() or "我的卡組", main_json, extra_json, now),
    )
    conn.commit()
    conn.close()
    return {"saved": True, "slot_index": req.slot_index, "updated_at": now}


@app.post("/api/decks/validate")
def validate_cloud_deck(req: ValidateDeckRequest, authorization: Optional[str] = Header(default=None)):
    member = get_current_member(authorization)
    conn = get_conn()
    _ensure_collection_tables(conn)
    _seed_starter_cards_if_empty(conn, member["id"])

    owned_rows = conn.execute(
        "SELECT card_id, count FROM player_cards WHERE member_id = ?", (member["id"],)
    ).fetchall()
    conn.close()
    owned_map = {r["card_id"]: r["count"] for r in owned_rows}

    main_total = sum(max(0, e.count) for e in req.main_deck)
    extra_total = sum(max(0, e.count) for e in req.extra_deck)
    if main_total != 50:
        return {"valid": False, "error_code": "", "reason": f"主牌組須剛好 50 張（目前 {main_total} 張）"}
    if extra_total > 9:
        return {"valid": False, "error_code": "", "reason": f"EX 卡組最多 9 張（目前 {extra_total} 張）"}

    combined: Dict[str, int] = {}
    for e in list(req.main_deck) + list(req.extra_deck):
        if e.count <= 0:
            continue
        combined[e.cardId] = combined.get(e.cardId, 0) + e.count

    missing = []
    for cid, need in combined.items():
        if need > 3:
            return {"valid": False, "error_code": "", "reason": f"卡片 {cid} 超過同名 3 張上限"}
        have = owned_map.get(cid, 0)
        if need > have:
            missing.append(f"{cid}(持有 {have}/需要 {need})")

    if missing:
        return {
            "valid": False,
            "error_code": "",
            "reason": "卡組包含未持有或張數不足的卡片：" + "、".join(missing[:4]),
        }

    return {"valid": True, "reason": "驗證通過"}


class GachaSyncDrawRequest(BaseModel):
    cost_paid: int = 0
    card_ids: List[str] = []
    overflow_special_currency: int = 50


class CraftCardRequest(BaseModel):
    card_id: str
    craft_cost: int = 100


@app.post("/api/gacha/sync_draw")
def sync_gacha_draw(req: GachaSyncDrawRequest, authorization: Optional[str] = Header(default=None)):
    member = get_current_member(authorization)
    conn = get_conn()
    _ensure_guest_columns(conn)
    _ensure_collection_tables(conn)
    _seed_starter_cards_if_empty(conn, member["id"])

    m_row = conn.execute("SELECT currency, special_currency FROM members WHERE id = ?", (member["id"],)).fetchone()
    cur_coin = m_row["currency"] if m_row else 0
    cur_sp = m_row["special_currency"] if m_row and m_row["special_currency"] is not None else 0

    if req.cost_paid > 0 and cur_coin < req.cost_paid:
        conn.close()
        raise HTTPException(status_code=400, detail="貨幣不足。")

    cur_coin = max(0, cur_coin - max(0, req.cost_paid))
    for cid in req.card_ids:
        if not cid:
            continue
        r = conn.execute(
            "SELECT count FROM player_cards WHERE member_id = ? AND card_id = ?",
            (member["id"], cid),
        ).fetchone()
        owned = r["count"] if r else 0
        if owned < 3:
            new_cnt = min(3, owned + 1)
            conn.execute(
                """
                INSERT INTO player_cards (member_id, card_id, count, effect_tier)
                VALUES (?, ?, ?, 0)
                ON CONFLICT(member_id, card_id) DO UPDATE SET count = ?
                """,
                (member["id"], cid, new_cnt, new_cnt),
            )
        else:
            cur_sp += max(0, req.overflow_special_currency)

    conn.execute(
        "UPDATE members SET currency = ?, special_currency = ? WHERE id = ?",
        (cur_coin, cur_sp, member["id"]),
    )
    conn.commit()
    conn.close()
    return {"ok": True, "currency": cur_coin, "specialCurrency": cur_sp}


@app.post("/api/craft/card")
def craft_card(req: CraftCardRequest, authorization: Optional[str] = Header(default=None)):
    member = get_current_member(authorization)
    cid = (req.card_id or "").strip()
    if not cid:
        raise HTTPException(status_code=400, detail="缺少卡片 ID。")

    conn = get_conn()
    _ensure_guest_columns(conn)
    _ensure_collection_tables(conn)
    _seed_starter_cards_if_empty(conn, member["id"])

    m_row = conn.execute("SELECT special_currency FROM members WHERE id = ?", (member["id"],)).fetchone()
    cur_sp = m_row["special_currency"] if m_row and m_row["special_currency"] is not None else 0
    if cur_sp < req.craft_cost:
        conn.close()
        raise HTTPException(status_code=400, detail="分解貨幣不足。")

    r = conn.execute(
        "SELECT count FROM player_cards WHERE member_id = ? AND card_id = ?",
        (member["id"], cid),
    ).fetchone()
    owned = r["count"] if r else 0
    if owned >= 3:
        conn.close()
        raise HTTPException(status_code=400, detail="此卡片已達持有上限（3 張）。")

    cur_sp -= req.craft_cost
    new_cnt = owned + 1
    conn.execute(
        """
        INSERT INTO player_cards (member_id, card_id, count, effect_tier)
        VALUES (?, ?, ?, 0)
        ON CONFLICT(member_id, card_id) DO UPDATE SET count = ?
        """,
        (member["id"], cid, new_cnt, new_cnt),
    )
    conn.execute("UPDATE members SET special_currency = ? WHERE id = ?", (cur_sp, member["id"]))
    conn.commit()
    conn.close()
    return {"ok": True, "cardId": cid, "count": new_cnt, "specialCurrency": cur_sp}


@app.get("/api/member/me")
def get_me(authorization: Optional[str] = Header(default=None)):
    member = get_current_member(authorization)
    conn = get_conn()
    row = conn.execute("SELECT * FROM members WHERE id = ?", (member["id"],)).fetchone()
    quests = ensure_daily_quests(conn, member["id"]) if member["role"] == "user" else []
    conn.close()
    return {
        "member": member_to_dict(row, include_password=True),
        "daily_quests": quests,
    }


@app.put("/api/member/me")
def update_me(req: UpdateMemberRequest, authorization: Optional[str] = Header(default=None)):
    member = get_current_member(authorization)
    if member["role"] != "user":
        raise HTTPException(status_code=403, detail="管理者請透過後台管理一般會員資料。")

    acc = req.account.strip()
    name = req.name.strip()
    pwd = req.password.strip()
    phone = req.phone.strip()
    if not acc or not name or not pwd or not phone:
        raise HTTPException(status_code=400, detail="所有欄位皆不可為空。")

    conn = get_conn()
    conflict = conn.execute(
        "SELECT id FROM members WHERE account = ? AND id != ?",
        (acc, member["id"]),
    ).fetchone()
    if conflict:
        conn.close()
        raise HTTPException(status_code=409, detail="修改失敗：此帳號已經被其他會員使用！")

    conn.execute(
        "UPDATE members SET account = ?, name = ?, password = ?, phone = ? WHERE id = ?",
        (acc, name, pwd, phone, member["id"]),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM members WHERE id = ?", (member["id"],)).fetchone()
    conn.close()
    return {"message": "個人資料已更新。", "member": member_to_dict(row, include_password=True)}


@app.delete("/api/member/me")
def delete_me(authorization: Optional[str] = Header(default=None)):
    member = get_current_member(authorization)
    if member["role"] != "user":
        raise HTTPException(status_code=403, detail="管理者帳號不可透過此介面刪除。")

    conn = get_conn()
    conn.execute("DELETE FROM daily_quests WHERE member_id = ?", (member["id"],))
    conn.execute("DELETE FROM members WHERE id = ?", (member["id"],))
    conn.commit()
    conn.close()

    # 清除該會員所有 session
    for tk in [k for k, v in SESSIONS.items() if v == member["id"]]:
        SESSIONS.pop(tk, None)
    return {"message": "您的會員帳號已永久刪除。"}


@app.get("/api/admin/members")
def admin_list_members(
    q: str = Query(default="", description="關鍵字查詢（僅比對帳號、姓名、電話、UID，不可查詢密碼）"),
    authorization: Optional[str] = Header(default=None),
):
    require_admin(authorization)
    keyword = q.strip()
    conn = get_conn()
    if keyword:
        like = f"%{keyword}%"
        # 嚴格排除 password 欄位查詢（符合學校作業第 8 項規範）
        rows = conn.execute(
            """
            SELECT * FROM members
            WHERE role = 'user'
              AND (account LIKE ? OR name LIKE ? OR phone LIKE ? OR uid LIKE ?)
            ORDER BY id ASC
            """,
            (like, like, like, like),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM members WHERE role = 'user' ORDER BY id ASC"
        ).fetchall()
    conn.close()
    return {"members": [member_to_dict(r, include_password=True) for r in rows]}


@app.put("/api/admin/members/{member_id}")
def admin_update_member(
    member_id: int,
    req: UpdateMemberRequest,
    authorization: Optional[str] = Header(default=None),
):
    require_admin(authorization)
    acc = req.account.strip()
    name = req.name.strip()
    pwd = req.password.strip()
    phone = req.phone.strip()
    if not acc or not name or not pwd or not phone:
        raise HTTPException(status_code=400, detail="所有欄位皆不可為空。")

    conn = get_conn()
    target = conn.execute(
        "SELECT * FROM members WHERE id = ? AND role = 'user'", (member_id,)
    ).fetchone()
    if not target:
        conn.close()
        raise HTTPException(status_code=404, detail="找不到指定的一般會員。")

    conflict = conn.execute(
        "SELECT id FROM members WHERE account = ? AND id != ?", (acc, member_id)
    ).fetchone()
    if conflict:
        conn.close()
        raise HTTPException(status_code=409, detail="修改失敗：此帳號已經被其他會員使用！")

    new_uid = (req.uid.strip() if req.uid is not None else "") or target["uid"]
    if new_uid != target["uid"]:
        uid_conflict = conn.execute(
            "SELECT id FROM members WHERE uid = ? AND id != ?", (new_uid, member_id)
        ).fetchone()
        if uid_conflict:
            conn.close()
            raise HTTPException(status_code=409, detail="修改失敗：此 UID 已經被其他會員使用！")

    new_currency = req.currency if req.currency is not None else target["currency"]
    new_special = req.special_currency if req.special_currency is not None else (target["special_currency"] if "special_currency" in target.keys() else 0)

    conn.execute(
        "UPDATE members SET uid = ?, account = ?, name = ?, password = ?, phone = ?, currency = ?, special_currency = ? WHERE id = ?",
        (new_uid, acc, name, pwd, phone, new_currency, new_special, member_id),
    )
    if new_uid != target["uid"]:
        conn.execute("UPDATE match_logs SET member_uid = ? WHERE member_uid = ?", (new_uid, target["uid"]))
    conn.commit()
    row = conn.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
    conn.close()
    return {"message": "已更新該會員資料。", "member": member_to_dict(row, include_password=True)}


@app.delete("/api/admin/members/{member_id}")
def admin_delete_member(
    member_id: int,
    authorization: Optional[str] = Header(default=None),
):
    require_admin(authorization)
    conn = get_conn()
    target = conn.execute(
        "SELECT * FROM members WHERE id = ? AND role = 'user'", (member_id,)
    ).fetchone()
    if not target:
        conn.close()
        raise HTTPException(status_code=404, detail="找不到指定的一般會員。")

    conn.execute("DELETE FROM daily_quests WHERE member_id = ?", (member_id,))
    conn.execute("DELETE FROM members WHERE id = ?", (member_id,))
    conn.commit()
    conn.close()

    for tk in [k for k, v in SESSIONS.items() if v == member_id]:
        SESSIONS.pop(tk, None)
    return {"message": f"已刪除會員 {target['name']} ({target['account']})。"}


@app.post("/api/quests/claim/{quest_key}")
def claim_daily_quest(quest_key: str, authorization: Optional[str] = Header(default=None)):
    member = get_current_member(authorization)
    today = datetime.date.today().isoformat()
    conn = get_conn()
    q = conn.execute(
        """
        SELECT * FROM daily_quests
        WHERE member_id = ? AND quest_date = ? AND quest_key = ?
        """,
        (member["id"], today, quest_key),
    ).fetchone()
    if not q:
        conn.close()
        raise HTTPException(status_code=404, detail="找不到該當日任務。")
    if q["claimed"]:
        conn.close()
        raise HTTPException(status_code=400, detail="此任務獎勵已領取過。")
    if q["progress"] < q["target"]:
        conn.close()
        raise HTTPException(status_code=400, detail="任務尚未達成條件。")

    conn.execute("UPDATE daily_quests SET claimed = 1 WHERE id = ?", (q["id"],))
    conn.execute(
        "UPDATE members SET currency = currency + ? WHERE id = ?",
        (q["reward_currency"], member["id"]),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM members WHERE id = ?", (member["id"],)).fetchone()
    quests = ensure_daily_quests(conn, member["id"])
    conn.close()
    return {
        "message": f"已領取獎勵 +{q['reward_currency']} 卡包貨幣！",
        "member": member_to_dict(row, include_password=True),
        "daily_quests": quests,
    }


@app.post("/api/match-log/upload")
def upload_match_log(req: MatchLogUploadRequest):
    """供 Unity 遊戲端在對戰結束後上傳對戰紀錄（供 AI 訓練）並同步更新玩家勝率與當日任務。"""
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    today = datetime.date.today().isoformat()
    is_win = req.result.lower() == "win"

    conn = get_conn()
    conn.execute(
        """
        INSERT INTO match_logs (member_uid, opponent_type, result, turns, deck_name, replay_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (req.member_uid, req.opponent_type, req.result.lower(), req.turns, req.deck_name, req.replay_json, now),
    )

    member = conn.execute("SELECT * FROM members WHERE uid = ?", (req.member_uid,)).fetchone()
    if member:
        if is_win:
            conn.execute("UPDATE members SET wins = wins + 1 WHERE id = ?", (member["id"],))
        else:
            conn.execute("UPDATE members SET losses = losses + 1 WHERE id = ?", (member["id"],))

        ensure_daily_quests(conn, member["id"])
        conn.execute(
            """
            UPDATE daily_quests SET progress = MIN(target, progress + 1)
            WHERE member_id = ? AND quest_date = ? AND quest_key = 'play_3_matches'
            """,
            (member["id"], today),
        )
        if is_win:
            conn.execute(
                """
                UPDATE daily_quests SET progress = MIN(target, progress + 1)
                WHERE member_id = ? AND quest_date = ? AND quest_key = 'win_1_match'
                """,
                (member["id"], today),
            )
        if req.effects_triggered > 0:
            conn.execute(
                """
                UPDATE daily_quests SET progress = MIN(target, progress + ?)
                WHERE member_id = ? AND quest_date = ? AND quest_key = 'trigger_5_effects'
                """,
                (req.effects_triggered, member["id"], today),
            )

    conn.commit()
    conn.close()
    return {"message": "對戰紀錄已上傳並同步戰績與當日任務。"}


@app.get("/api/cards")
def get_cards():
    if not os.path.exists(CARDS_CATALOG_PATH):
        return {"cards": []}
    with open(CARDS_CATALOG_PATH, "r", encoding="utf-8") as f:
        return {"cards": json.load(f)}


@app.post("/api/google/request-bind")
def google_request_bind(req: GoogleBindRequest):
    """官網端以 Google 登入後輸入遊戲 UID，送出待遊戲大廳確認的綁定請求。"""
    uid = req.uid.strip().upper()
    email = req.google_email.strip().lower()
    if not uid or "@" not in email:
        raise HTTPException(status_code=400, detail="請輸入正確的遊戲 UID 與 Google 信箱。")

    conn = get_conn()
    member = conn.execute("SELECT * FROM members WHERE UPPER(uid) = ?", (uid,)).fetchone()
    if not member:
        conn.close()
        raise HTTPException(status_code=404, detail=f"找不到遊戲 UID：{uid}")

    if member["google_email"]:
        conn.close()
        raise HTTPException(status_code=409, detail=f"此 UID 已綁定 {member['google_email']}，請先解除綁定。")

    conn.execute("UPDATE members SET pending_google_email = ? WHERE id = ?", (email, member["id"]))
    conn.commit()
    conn.close()
    return {
        "message": f"已送出綁定請求至遊戲大廳（{uid}）！請於 Unity 遊戲大廳點擊確認綁定。",
        "uid": member["uid"],
        "pending_google_email": email,
    }


@app.get("/api/google/status")
def google_bind_status(uid: str = Query(..., description="遊戲 UID")):
    """供官網與 Unity 遊戲大廳查詢目前 Google 綁定與待確認狀態。"""
    conn = get_conn()
    member = conn.execute("SELECT uid, name, google_email, pending_google_email FROM members WHERE UPPER(uid) = ?", (uid.strip().upper(),)).fetchone()
    conn.close()
    if not member:
        raise HTTPException(status_code=404, detail=f"找不到遊戲 UID：{uid}")
    return {
        "uid": member["uid"],
        "name": member["name"],
        "google_email": member["google_email"] or "",
        "pending_google_email": member["pending_google_email"] or "",
    }


@app.post("/api/google/confirm")
def google_confirm_bind(req: GoogleConfirmRequest):
    """由 Unity 遊戲大廳確認（同意或拒絕）來自官網的 Google 綁定請求。"""
    uid = req.uid.strip().upper()
    conn = get_conn()
    member = conn.execute("SELECT * FROM members WHERE UPPER(uid) = ?", (uid,)).fetchone()
    if not member:
        conn.close()
        raise HTTPException(status_code=404, detail=f"找不到遊戲 UID：{uid}")

    pending = member["pending_google_email"] or ""
    if not pending:
        conn.close()
        raise HTTPException(status_code=400, detail="目前沒有待確認的 Google 綁定請求。")

    if req.accept:
        conn.execute(
            "UPDATE members SET google_email = ?, pending_google_email = '' WHERE id = ?",
            (pending, member["id"]),
        )
        msg = f"已成功綁定 Google 帳號：{pending}"
    else:
        conn.execute("UPDATE members SET pending_google_email = '' WHERE id = ?", (member["id"],))
        msg = "已拒絕該筆 Google 綁定請求。"

    conn.commit()
    updated = conn.execute("SELECT uid, google_email, pending_google_email FROM members WHERE id = ?", (member["id"],)).fetchone()
    conn.close()
    return {
        "message": msg,
        "uid": updated["uid"],
        "google_email": updated["google_email"] or "",
        "pending_google_email": updated["pending_google_email"] or "",
    }


@app.post("/api/google/unbind")
def google_unbind(req: GoogleUnbindRequest):
    """官網端與 Unity 遊戲大廳雙方皆可呼叫此 API 解除 Google 綁定。"""
    uid = req.uid.strip().upper()
    conn = get_conn()
    member = conn.execute("SELECT * FROM members WHERE UPPER(uid) = ?", (uid,)).fetchone()
    if not member:
        conn.close()
        raise HTTPException(status_code=404, detail=f"找不到遊戲 UID：{uid}")

    conn.execute(
        "UPDATE members SET google_email = '', pending_google_email = '' WHERE id = ?",
        (member["id"],),
    )
    conn.commit()
    conn.close()
    return {"message": f"已解除 {member['uid']} 的 Google 帳號綁定。", "uid": member["uid"]}


@app.get("/api/collection")
def get_collection(authorization: Optional[str] = Header(default=None)):
    """取得伺服器端權威的玩家貨幣與卡片收藏（防本地改檔作弊）。"""
    member = get_current_member(authorization)
    conn = get_conn()
    row = conn.execute("SELECT * FROM members WHERE id = ?", (member["id"],)).fetchone()
    owned = conn.execute(
        "SELECT card_id, count FROM owned_cards WHERE member_id = ? ORDER BY card_id ASC",
        (member["id"],),
    ).fetchall()
    conn.close()
    return {
        "uid": row["uid"],
        "currency": int(row["currency"]),
        "special_currency": int(row["special_currency"]),
        "owned_cards": [dict(r) for r in owned],
    }


@app.post("/api/gacha/draw")
def gacha_draw(req: GachaDrawRequest, authorization: Optional[str] = Header(default=None)):
    """伺服器端權威抽卡（反外掛：伺服器驗證扣款、伺服器安全亂數抽卡、原子寫入收藏）。"""
    member = get_current_member(authorization)
    draw_count = 10 if req.count >= 10 else 1
    cost_per_draw = 100
    total_cost = draw_count * cost_per_draw

    if not os.path.exists(CARDS_CATALOG_PATH):
        raise HTTPException(status_code=500, detail="伺服器尚未載入卡片圖鑑資料。")
    with open(CARDS_CATALOG_PATH, "r", encoding="utf-8") as f:
        catalog = json.load(f)

    pool = [
        c for c in catalog
        if req.pack_name in c.get("packName", "") and "基礎" not in c.get("packName", "")
    ]
    if not pool:
        raise HTTPException(status_code=400, detail=f"找不到指定卡包：{req.pack_name}")

    conn = get_conn()
    row = conn.execute("SELECT * FROM members WHERE id = ?", (member["id"],)).fetchone()
    current_currency = int(row["currency"])
    if current_currency < total_cost:
        conn.close()
        raise HTTPException(
            status_code=400,
            detail=f"卡包貨幣不足（需要 {total_cost}，目前僅有 {current_currency}）。",
        )

    drawn = []
    for _ in range(draw_count):
        card = secrets.choice(pool)
        cid = card["cardId"]
        prev = conn.execute(
            "SELECT count FROM owned_cards WHERE member_id = ? AND card_id = ?",
            (member["id"], cid),
        ).fetchone()
        is_new = prev is None or int(prev["count"]) == 0
        new_count = (int(prev["count"]) if prev else 0) + 1
        conn.execute(
            """
            INSERT INTO owned_cards (member_id, card_id, count)
            VALUES (?, ?, 1)
            ON CONFLICT(member_id, card_id) DO UPDATE SET count = count + 1
            """,
            (member["id"], cid),
        )
        drawn.append({
            "cardId": cid,
            "cardName": card["cardName"],
            "category": card["category"],
            "isNew": is_new,
            "ownedCount": new_count,
        })

    conn.execute(
        "UPDATE members SET currency = currency - ? WHERE id = ?",
        (total_cost, member["id"]),
    )
    conn.commit()
    updated = conn.execute("SELECT currency, special_currency FROM members WHERE id = ?", (member["id"],)).fetchone()
    conn.close()
    return {
        "message": f"抽卡成功！消耗 {total_cost} 卡包貨幣。",
        "currency": int(updated["currency"]),
        "special_currency": int(updated["special_currency"]),
        "drawn_cards": drawn,
    }


# ==============================================================================
# 即時 PvP WebSocket 房間配對與動作同步中繼
# ==============================================================================
class PvpPlayerConn:
    def __init__(self, ws: WebSocket, player_name: str, deck_ids: List[str]):
        self.ws = ws
        self.player_name = player_name
        self.deck_ids = deck_ids


class PvpRoom:
    def __init__(self, room_id: str):
        self.room_id = room_id
        self.players: List[PvpPlayerConn] = []
        self.seed: int = random.randint(100000, 999999999)
        self.started: bool = False
        self.ready_players: set = set()


PVP_ROOMS: Dict[str, PvpRoom] = {}
PVP_AUTO_QUEUE: List[PvpPlayerConn] = []
PVP_MATCH_LOCK = asyncio.Lock()


class SendMailRequest(BaseModel):
    target_uid: str = "ALL"
    title: str
    body: str
    reward_currency: int = 0
    reward_special: int = 0
    is_permanent: bool = False
    expires_at: str = ""


@app.post("/api/admin/mails/send")
def admin_send_mail(req: SendMailRequest, authorization: Optional[str] = Header(default=None)):
    require_admin(authorization)
    target = "ALL" if req.is_permanent else ((req.target_uid or "ALL").strip() or "ALL")
    title = req.title.strip()
    body = req.body.strip()
    if not title or not body:
        raise HTTPException(status_code=400, detail="信件標題與內容不可為空。")
    rc = max(0, int(req.reward_currency or 0))
    rs = max(0, int(req.reward_special or 0))
    exp = (req.expires_at or "").strip()
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = get_conn()
    conn.execute(
        """
        INSERT INTO player_mails (target_uid, title, body, reward_currency, reward_special, is_permanent, is_active, expires_at, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
        """,
        (target, title, body, rc, rs, 1 if req.is_permanent else 0, exp, now),
    )
    conn.commit()
    conn.close()
    mode_lbl = "常駐郵件(含後續新玩家)" if req.is_permanent else f"對象 {target}"
    exp_lbl = f"｜期限 {exp}" if exp else "｜無期限"
    return {"message": f"已發送郵件（{mode_lbl}{exp_lbl}，一般貨幣 +{rc} / 特殊貨幣 +{rs}）"}


@app.get("/api/admin/mails")
def admin_list_mails(authorization: Optional[str] = Header(default=None)):
    require_admin(authorization)
    conn = get_conn()
    rows = conn.execute("SELECT * FROM player_mails ORDER BY id DESC LIMIT 50").fetchall()
    conn.close()
    return {
        "mails": [
            {
                "id": r["id"],
                "target_uid": r["target_uid"],
                "title": r["title"],
                "body": r["body"],
                "reward_currency": r["reward_currency"],
                "reward_special": r["reward_special"],
                "is_permanent": bool(r["is_permanent"]),
                "is_active": bool(r["is_active"]),
                "expires_at": r["expires_at"] or "",
                "created_at": r["created_at"],
            }
            for r in rows
        ]
    }


@app.post("/api/admin/mails/{mail_id}/stop")
def admin_stop_mail(mail_id: int, authorization: Optional[str] = Header(default=None)):
    require_admin(authorization)
    conn = get_conn()
    conn.execute("UPDATE player_mails SET is_active = 0 WHERE id = ?", (mail_id,))
    conn.commit()
    conn.close()
    return {"message": f"已終止郵件 #{mail_id} 的發送，後續玩家將不會再收到此郵件。"}


@app.get("/api/mails/me")
def get_my_mails(authorization: Optional[str] = Header(default=None)):
    member = get_current_member(authorization)
    today = datetime.date.today().isoformat()
    conn = get_conn()
    rows = conn.execute(
        """
        SELECT m.id, m.target_uid, m.title, m.body, m.reward_currency, m.reward_special, m.expires_at, m.created_at,
               CASE WHEN c.id IS NOT NULL THEN 1 ELSE 0 END AS claimed
        FROM player_mails m
        LEFT JOIN player_mail_claims c ON c.mail_id = m.id AND c.member_id = ?
        WHERE (m.target_uid = ? OR UPPER(m.target_uid) = 'ALL')
          AND m.is_active = 1
          AND (m.expires_at = '' OR m.expires_at >= ?)
        ORDER BY m.id DESC
        LIMIT 30
        """,
        (member["id"], member["uid"], today),
    ).fetchall()
    conn.close()
    mails = [
        {
            "id": r["id"],
            "title": r["title"],
            "body": r["body"],
            "reward_currency": r["reward_currency"],
            "reward_special": r["reward_special"],
            "expires_at": r["expires_at"] or "",
            "claimed": bool(r["claimed"]),
            "created_at": r["created_at"],
        }
        for r in rows
    ]
    unclaimed = sum(1 for m in mails if not m["claimed"])
    return {"mails": mails, "unclaimed_count": unclaimed}


@app.post("/api/mails/claim_all")
def claim_all_mails(authorization: Optional[str] = Header(default=None)):
    member = get_current_member(authorization)
    today = datetime.date.today().isoformat()
    conn = get_conn()
    rows = conn.execute(
        """
        SELECT m.id, m.reward_currency, m.reward_special
        FROM player_mails m
        LEFT JOIN player_mail_claims c ON c.mail_id = m.id AND c.member_id = ?
        WHERE (m.target_uid = ? OR UPPER(m.target_uid) = 'ALL')
          AND m.is_active = 1
          AND (m.expires_at = '' OR m.expires_at >= ?)
          AND c.id IS NULL
        """,
        (member["id"], member["uid"], today),
    ).fetchall()

    gained_c = 0
    gained_s = 0
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for r in rows:
        gained_c += int(r["reward_currency"] or 0)
        gained_s += int(r["reward_special"] or 0)
        conn.execute(
            "INSERT OR IGNORE INTO player_mail_claims (mail_id, member_id, claimed_at) VALUES (?, ?, ?)",
            (r["id"], member["id"], now),
        )

    if gained_c > 0 or gained_s > 0:
        conn.execute(
            "UPDATE members SET currency = currency + ?, special_currency = special_currency + ? WHERE id = ?",
            (gained_c, gained_s, member["id"]),
        )
    conn.commit()
    updated = conn.execute("SELECT currency, special_currency FROM members WHERE id = ?", (member["id"],)).fetchone()
    conn.close()
    return {
        "claimed_count": len(rows),
        "gained_currency": gained_c,
        "gained_special": gained_s,
        "currency": updated["currency"],
        "special_currency": updated["special_currency"],
    }


@app.get("/api/version")
def get_client_version():
    """
    客戶端版本偵測與自動更新端點：
    可在 Render 後台環境變數直接修改，或直接改這裡的預設值：
    - TCG_LATEST_VERSION: 最新版本號 (例如 0.1.1)
    - TCG_MIN_VERSION: 最低相容版本號 (低於此版本強制更新)
    - TCG_DOWNLOAD_URL: 新版遊戲 ZIP 直連下載網址 (建議放 GitHub Releases)
    - TCG_CHANGELOG: 更新內容說明
    - TCG_FORCE_UPDATE: "true" 或 "false"
    """
    return {
        "latest_version": os.environ.get("TCG_LATEST_VERSION", "0.1.0"),
        "min_version": os.environ.get("TCG_MIN_VERSION", "0.1.0"),
        "download_url": os.environ.get("TCG_DOWNLOAD_URL", ""),
        "changelog": os.environ.get("TCG_CHANGELOG", "目前為最新測試版本 v0.1.0"),
        "force_update": os.environ.get("TCG_FORCE_UPDATE", "false").lower() == "true",
    }


@app.get("/api/pvp/rooms")
def list_pvp_rooms():
    return {
        "rooms": [
            {
                "room_id": r.room_id,
                "players": [p.player_name for p in r.players],
                "count": len(r.players),
                "started": r.started,
            }
            for r in PVP_ROOMS.values()
        ]
    }


@app.websocket("/ws/pvp")
async def pvp_websocket(ws: WebSocket):
    await ws.accept()
    current_room: Optional[PvpRoom] = None
    my_conn: Optional[PvpPlayerConn] = None
    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except Exception:
                await ws.send_text(json.dumps({"type": "error", "message": "無效的 JSON 訊息"}))
                continue

            msg_type = msg.get("type", "")
            if msg_type == "join":
                req_room = str(msg.get("room_id", "auto")).strip() or "auto"
                player_name = str(msg.get("player_name", "Player")).strip() or "Player"
                deck_ids = msg.get("deck_ids") or []

                my_conn = PvpPlayerConn(ws, player_name, deck_ids)
                match_pair_room: Optional[PvpRoom] = None
                wait_room_id: Optional[str] = None
                err_msg: Optional[str] = None

                async with PVP_MATCH_LOCK:
                    # 清理佇列中已斷線的幽靈連線
                    PVP_AUTO_QUEUE[:] = [c for c in PVP_AUTO_QUEUE if c.ws.client_state.name == "CONNECTED"]

                    if req_room.lower() == "auto":
                        # 若同一個連線重複送 join，先移除避免自配
                        if my_conn not in PVP_AUTO_QUEUE:
                            PVP_AUTO_QUEUE.append(my_conn)
                        if len(PVP_AUTO_QUEUE) >= 2:
                            p0 = PVP_AUTO_QUEUE.pop(0)
                            p1 = PVP_AUTO_QUEUE.pop(0)
                            new_id = f"AUTO-{secrets.token_hex(2).upper()}"
                            room = PvpRoom(new_id)
                            room.players.extend([p0, p1])
                            room.started = True
                            PVP_ROOMS[new_id] = room
                            current_room = room
                            match_pair_room = room
                            print(f"[PvP] 隨機配對成功：{p0.player_name} vs {p1.player_name} -> 房間 {new_id}（佇列剩餘 {len(PVP_AUTO_QUEUE)} 人）", flush=True)
                        else:
                            wait_room_id = "AUTO-QUEUE"
                            print(f"[PvP] 玩家 {player_name} 進入隨機配對佇列（目前排隊人數={len(PVP_AUTO_QUEUE)}）", flush=True)
                    else:
                        if req_room not in PVP_ROOMS:
                            PVP_ROOMS[req_room] = PvpRoom(req_room)
                        room = PVP_ROOMS[req_room]
                        if len(room.players) >= 2 or room.started:
                            err_msg = f"房間 {room.room_id} 已滿"
                        else:
                            room.players.append(my_conn)
                            current_room = room
                            print(f"[PvP] 玩家 {player_name} 加入私人房 {room.room_id} | 人數={len(room.players)}", flush=True)
                            if len(room.players) == 1:
                                wait_room_id = room.room_id
                            elif len(room.players) == 2:
                                room.started = True
                                match_pair_room = room

                if err_msg:
                    await ws.send_text(json.dumps({"type": "error", "message": err_msg}))
                    current_room = None
                    my_conn = None
                    continue

                if wait_room_id is not None:
                    await ws.send_text(json.dumps({
                        "type": "waiting",
                        "room_id": wait_room_id,
                        "message": f"已加入配對佇列（{wait_room_id}），等待對手加入...",
                    }))
                elif match_pair_room is not None:
                    p0, p1 = match_pair_room.players[0], match_pair_room.players[1]
                    for idx, conn in enumerate(match_pair_room.players):
                        opp = p1 if idx == 0 else p0
                        await conn.ws.send_text(json.dumps({
                            "type": "match_start",
                            "room_id": match_pair_room.room_id,
                            "seed": match_pair_room.seed,
                            "player_index": idx,
                            "player_name": conn.player_name,
                            "opponent_name": opp.player_name,
                            "opponent_deck_ids": opp.deck_ids,
                        }))
            elif msg_type == "action":
                # 若玩家是先進入佇列的人，配對成功後從 PVP_ROOMS 補抓 current_room
                if current_room is None and my_conn is not None:
                    for r in PVP_ROOMS.values():
                        if my_conn in r.players:
                            current_room = r
                            break
                if current_room is None or my_conn is None:
                    await ws.send_text(json.dumps({"type": "error", "message": "尚未加入房間"}))
                    continue
                sender_idx = current_room.players.index(my_conn) if my_conn in current_room.players else -1
                act_name = msg.get("action", "")
                if act_name == "load_ready":
                    current_room.ready_players.add(sender_idx)
                    if len(current_room.ready_players) >= 2:
                        both_msg = json.dumps({
                            "type": "opponent_action",
                            "room_id": current_room.room_id,
                            "sender_index": -1,
                            "action": "both_load_ready",
                            "payload": {},
                        })
                        for conn in current_room.players:
                            await conn.ws.send_text(both_msg)
                    continue
                relay_payload = json.dumps({
                    "type": "opponent_action",
                    "room_id": current_room.room_id,
                    "sender_index": sender_idx,
                    "action": act_name,
                    "payload": msg.get("payload", {}),
                })
                for conn in current_room.players:
                    if conn is not my_conn:
                        await conn.ws.send_text(relay_payload)
            elif msg_type == "ping":
                await ws.send_text(json.dumps({"type": "pong"}))
    except WebSocketDisconnect:
        pass
    finally:
        async with PVP_MATCH_LOCK:
            if my_conn is not None and my_conn in PVP_AUTO_QUEUE:
                PVP_AUTO_QUEUE.remove(my_conn)
            if current_room is None and my_conn is not None:
                for r in list(PVP_ROOMS.values()):
                    if my_conn in r.players:
                        current_room = r
                        break
            if current_room is not None and my_conn is not None:
                if my_conn in current_room.players:
                    current_room.players.remove(my_conn)
                remaining_others = list(current_room.players)
                if len(current_room.players) == 0 and current_room.room_id in PVP_ROOMS:
                    del PVP_ROOMS[current_room.room_id]
            else:
                remaining_others = []
        for other in remaining_others:
            try:
                await other.ws.send_text(json.dumps({
                    "type": "opponent_disconnected",
                    "room_id": current_room.room_id,
                    "message": f"對手 {my_conn.player_name} 已斷線",
                }))
            except Exception:
                pass


# 靜態官網前端
if os.path.isdir(WEB_DIR):
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/")
def serve_index():
    return FileResponse(os.path.join(WEB_DIR, "index.html"))


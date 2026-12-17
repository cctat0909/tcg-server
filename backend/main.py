import datetime
import json
import os
import secrets
from typing import Any, Dict, Optional

from fastapi import FastAPI, Header, HTTPException, Query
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


class UpdateMemberRequest(BaseModel):
    account: str
    name: str
    password: str
    phone: str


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

    conn.execute(
        "UPDATE members SET account = ?, name = ?, password = ?, phone = ? WHERE id = ?",
        (acc, name, pwd, phone, member_id),
    )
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


# 靜態官網前端
if os.path.isdir(WEB_DIR):
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/")
def serve_index():
    return FileResponse(os.path.join(WEB_DIR, "index.html"))


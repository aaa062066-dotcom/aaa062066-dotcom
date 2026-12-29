
import hashlib
import hmac
import json
import os
import sqlite3
import time
import uuid
import secrets

from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qsl
from urllib.request import Request, urlopen

from fastapi import (
    FastAPI,
    Header,
    Body,
    HTTPException,
    UploadFile,
    File,
    Form,
    Query,
)
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field


# =========================================================
# CONFIGURATION
# =========================================================

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"

DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

UPLOAD_DIR = DATA_DIR / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

MAX_UPLOAD_SIZE = 30 * 1024 * 1024

DB_PATH = Path(
    os.getenv("DATABASE_PATH", str(DATA_DIR / "uase.db"))
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
# Accept multiple Telegram bot tokens so the same UASE platform can be opened
# safely from the production bot and a separate test bot.
BOT_TOKENS = tuple(dict.fromkeys(
    token.strip()
    for token in [BOT_TOKEN, *os.getenv("BOT_TOKENS", "").split(",")]
    if token.strip()
))

WEBAPP_URL = os.getenv(
    "WEBAPP_URL", ""
).strip().rstrip("/")

BOT_USERNAME = os.getenv(
    "BOT_USERNAME", "Aliak_bot"
).strip().lstrip("@")

BRIDGE_SECRET = os.getenv(
    "UASE_BRIDGE_SECRET", ""
).strip()

ADMIN_IDS = {
    int(x.strip())
    for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}

INIT_DATA_MAX_AGE = int(
    os.getenv("INIT_DATA_MAX_AGE", "86400")
)


# =========================================================
# FASTAPI
# =========================================================

app = FastAPI(
    title="UASE Aviation Command Center",
    version="1.0.0"
)

app.mount(
    "/static",
    StaticFiles(directory=STATIC_DIR),
    name="static"
)


# =========================================================
# DEFAULT ITEMS
# =========================================================

DEFAULT_ITEMS = [
    (
        "num-analysis",
        "التحليلات العددية",
        "Numerical Analysis",
        "subject",
        "🔢",
        "المحاضرات والملفات الخاصة بالتحليلات العددية.",
        "",
        10
    ),
    (
        "analog-communications",
        "الاتصالات التماثلية",
        "Analog Communications",
        "subject",
        "〰️",
        "المحاضرات والملفات الخاصة بالاتصالات التماثلية.",
        "",
        20
    ),
    (
        "control-theory",
        "نظرية السيطرة",
        "Control Theory",
        "subject",
        "🕹️",
        "المحاضرات والملفات الخاصة بنظرية السيطرة.",
        "",
        30
    ),
    (
        "aircraft-dynamics",
        "ديناميك الطائرة",
        "Aircraft Dynamics",
        "subject",
        "🌀",
        "المحاضرات والملفات الخاصة بديناميك الطائرة.",
        "",
        40
    ),
    (
        "antennas",
        "الهوائيات وانتشار الموجات",
        "Antennas & Wave Propagation",
        "subject",
        "📡",
        "المحاضرات والملفات الخاصة بالهوائيات وانتشار الموجات.",
        "",
        50
    ),
    (
        "aircraft-systems",
        "أنظمة الطائرة",
        "Aircraft Systems",
        "subject",
        "🛩️",
        "المحاضرات والملفات الخاصة بأنظمة الطائرة.",
        "",
        60
    ),
    (
        "vibration-lab",
        "مختبر الاهتزازات",
        "Vibration Laboratory",
        "lab",
        "📳",
        "التجارب والقراءات والتقارير المختبرية.",
        "",
        10
    ),
    (
        "analog-lab",
        "مختبر الاتصالات التماثلية",
        "Analog Communications Lab",
        "lab",
        "📻",
        "التجارب والقراءات والتقارير المختبرية.",
        "",
        20
    ),
    (
        "timetable",
        "جدول المحاضرات",
        "Class Timetable",
        "schedule",
        "📅",
        "جدول المحاضرات الأسبوعي.",
        "",
        10
    ),
]


# =========================================================
# DATABASE
# =========================================================

@contextmanager
def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row

    try:
        yield con
        con.commit()
    finally:
        con.close()


def init_db():

    with db() as con:

        con.execute("""
            CREATE TABLE IF NOT EXISTS items (
                id TEXT PRIMARY KEY,
                title_ar TEXT NOT NULL,
                title_en TEXT NOT NULL,
                category TEXT NOT NULL,
                icon TEXT NOT NULL DEFAULT '📘',
                description TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0,
                stage INTEGER NOT NULL DEFAULT 3,
                updated_at INTEGER NOT NULL
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS courses (
                id TEXT PRIMARY KEY,
                stage INTEGER NOT NULL,
                name TEXT NOT NULL,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS item_files (
                id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                display_name TEXT NOT NULL,
                stored_name TEXT NOT NULL,
                content_type TEXT NOT NULL DEFAULT 'application/octet-stream',
                file_size INTEGER NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                FOREIGN KEY(item_id) REFERENCES items(id) ON DELETE CASCADE
            )
        """)

        # Telegram upload sessions
        con.execute("""
            CREATE TABLE IF NOT EXISTS telegram_upload_sessions (
                token TEXT PRIMARY KEY,
                admin_id INTEGER NOT NULL,
                item_id TEXT NOT NULL,
                position INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS item_sections (
                id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                title TEXT NOT NULL,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                FOREIGN KEY(item_id) REFERENCES items(id) ON DELETE CASCADE
            )
        """)

        file_columns_existing = {
            row[1] for row in con.execute("PRAGMA table_info(item_files)").fetchall()
        }
        if "section_id" not in file_columns_existing:
            con.execute("ALTER TABLE item_files ADD COLUMN section_id TEXT")

        session_columns_existing = {
            row[1] for row in con.execute("PRAGMA table_info(telegram_upload_sessions)").fetchall()
        }
        if "section_id" not in session_columns_existing:
            con.execute("ALTER TABLE telegram_upload_sessions ADD COLUMN section_id TEXT")

        # Backward-compatible migrations
        item_columns = {
            row[1]
            for row in con.execute(
                "PRAGMA table_info(items)"
            ).fetchall()
        }

        if "stage" not in item_columns:
            con.execute("""
                ALTER TABLE items
                ADD COLUMN stage INTEGER NOT NULL DEFAULT 3
            """)

        if "course_id" not in item_columns:
            con.execute("ALTER TABLE items ADD COLUMN course_id TEXT")

        file_columns = {
            row[1]
            for row in con.execute(
                "PRAGMA table_info(item_files)"
            ).fetchall()
        }

        if "sort_order" not in file_columns:

            con.execute("""
                ALTER TABLE item_files
                ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0
            """)

            file_rows = con.execute("""
                SELECT id,item_id
                FROM item_files
                ORDER BY item_id,created_at DESC,id DESC
            """).fetchall()

            counters = {}

            for file_row in file_rows:

                item_key = file_row["item_id"]

                counters[item_key] = (
                    counters.get(item_key, 0) + 10
                )

                con.execute(
                    "UPDATE item_files SET sort_order=? WHERE id=?",
                    (counters[item_key], file_row["id"])
                )

        count = con.execute(
            "SELECT COUNT(*) FROM items"
        ).fetchone()[0]

        if count == 0:

            now = int(time.time())

            con.executemany("""
                INSERT INTO items
                (
                    id,title_ar,title_en,category,icon,
                    description,url,sort_order,stage,updated_at
                )
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, [
                (*item, 3, now)
                for item in DEFAULT_ITEMS
            ])


        # Ensure both standard courses exist for every stage, even when a
        # previous/partial database initialization created only one course.
        # Keep existing course IDs and all uploaded files/sections intact.
        now = int(time.time())
        for stage_number in range(1, 5):
            for course_number, course_name, sort_order in (
                (1, "الكورس الأول", 10),
                (2, "الكورس الثاني", 20),
            ):
                existing = con.execute(
                    "SELECT id FROM courses WHERE stage=? AND name=? LIMIT 1",
                    (stage_number, course_name),
                ).fetchone()
                if existing:
                    continue

                course_id = f"stage-{stage_number}-course-{course_number}"
                id_taken = con.execute(
                    "SELECT id FROM courses WHERE id=?",
                    (course_id,),
                ).fetchone()
                if id_taken:
                    course_id = uuid.uuid4().hex

                con.execute(
                    "INSERT INTO courses(id,stage,name,sort_order,created_at) VALUES(?,?,?,?,?)",
                    (course_id, stage_number, course_name, sort_order, now),
                )

            first = con.execute(
                "SELECT id FROM courses WHERE stage=? ORDER BY sort_order,id LIMIT 1",
                (stage_number,),
            ).fetchone()
            if first:
                # Repair missing or cross-stage course references without
                # touching item files, sections, or their stored file bytes.
                con.execute("""
                    UPDATE items
                    SET course_id=?
                    WHERE stage=?
                      AND (
                        course_id IS NULL
                        OR course_id=''
                        OR NOT EXISTS (
                            SELECT 1 FROM courses c
                            WHERE c.id=items.course_id AND c.stage=items.stage
                        )
                      )
                """, (first["id"], stage_number))


# =========================================================
# STARTUP
# =========================================================

@app.on_event("startup")
def startup():

    init_db()

    if BOT_TOKEN and WEBAPP_URL.startswith("https://"):

        try:
            set_menu_button()

        except Exception as exc:
            print(
                f"Menu button setup warning: {exc}"
            )

    else:
        print(
            "Menu button not configured. "
            "Set BOT_TOKEN and HTTPS WEBAPP_URL."
        )


def set_menu_button():

    payload = json.dumps({
        "menu_button": {
            "type": "web_app",
            "text": "Open Student Portal",
            "web_app": {
                "url": WEBAPP_URL
            }
        }
    }).encode()

    req = Request(
        f"https://api.telegram.org/bot{BOT_TOKEN}/setChatMenuButton",
        data=payload,
        headers={
            "Content-Type": "application/json"
        },
        method="POST",
    )

    with urlopen(req, timeout=15) as response:
        result = json.loads(
            response.read().decode()
        )

    if not result.get("ok"):
        raise RuntimeError(
            result.get(
                "description",
                "Telegram API error"
            )
        )

    print("Telegram menu button configured.")


# =========================================================
# TELEGRAM AUTHENTICATION
# =========================================================

def validate_init_data(raw: str) -> dict:

    if not BOT_TOKENS:
        raise HTTPException(
            503,
            "Server is missing BOT_TOKEN configuration."
        )

    if not raw:
        raise HTTPException(
            401,
            "Open this app from its Telegram bot."
        )

    try:

        pairs = dict(
            parse_qsl(
                raw,
                keep_blank_values=True,
                strict_parsing=True
            )
        )

        received_hash = pairs.pop("hash", None)

        if not received_hash:
            raise ValueError("Missing hash")

        data_check_string = "\n".join(
            f"{key}={value}"
            for key, value in sorted(pairs.items())
        )

        signature_valid = False
        for bot_token in BOT_TOKENS:
            secret_key = hmac.new(
                b"WebAppData",
                bot_token.encode(),
                hashlib.sha256
            ).digest()

            calculated_hash = hmac.new(
                secret_key,
                data_check_string.encode(),
                hashlib.sha256
            ).hexdigest()

            if hmac.compare_digest(calculated_hash, received_hash):
                signature_valid = True
                break

        if not signature_valid:
            raise ValueError("Invalid signature")

        auth_date = int(
            pairs.get("auth_date", "0")
        )

        if (
            auth_date <= 0
            or time.time() - auth_date > INIT_DATA_MAX_AGE
        ):
            raise ValueError("Expired init data")

        user = json.loads(
            pairs.get("user", "{}")
        )

        if not isinstance(user, dict) or not user.get("id"):
            raise ValueError("Missing Telegram user")

        return user

    except HTTPException:
        raise

    except Exception:
        raise HTTPException(
            401,
            "Telegram session could not be verified."
        )


def get_user(authorization: str | None) -> dict:

    if (
        not authorization
        or not authorization.startswith("tma ")
    ):
        raise HTTPException(
            401,
            "Telegram authentication required."
        )

    return validate_init_data(
        authorization[4:].strip()
    )


def require_admin(user: dict):

    if int(user.get("id", 0)) not in ADMIN_IDS:
        raise HTTPException(
            403,
            "Admin access only."
        )


# =========================================================
# MODELS
# =========================================================

class ItemInput(BaseModel):

    id: str = Field(
        min_length=2,
        max_length=80,
        pattern=r"^[a-z0-9-]+$"
    )

    title_ar: str = Field(
        min_length=1,
        max_length=100
    )

    title_en: str = Field(
        min_length=1,
        max_length=100
    )

    category: str = Field(
        pattern=r"^(subject|lab)$"
    )

    icon: str = Field(
        default="📘",
        max_length=12
    )

    description: str = Field(
        default="",
        max_length=500
    )

    url: str = Field(
        default="",
        max_length=2000
    )

    sort_order: int = Field(
        default=100,
        ge=0,
        le=10000
    )

    stage: int = Field(
        default=3,
        ge=1,
        le=4
    )

    course_id: str | None = Field(default=None, min_length=3, max_length=80)


class TelegramUploadSessionInput(BaseModel):

    item_id: str = Field(
        min_length=2,
        max_length=80
    )

    position: int = Field(
        ge=1,
        le=10000
    )

    section_id: str | None = Field(
        default=None,
        min_length=2,
        max_length=80
    )


def item_dict(row):
    return dict(row)


# =========================================================
# MAIN PAGE
# =========================================================

@app.get("/")
def index():
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"}
    )


@app.get("/health")
def health():

    return {
        "ok": True,
        "app": "UASE Aviation Command Center",
        "version": "1.0.0"
    }


# =========================================================
# BOOTSTRAP
# =========================================================

@app.get("/api/bootstrap")
def bootstrap(
    authorization: str | None = Header(default=None)
):

    user = get_user(authorization)

    with db() as con:

        rows = con.execute("""
            SELECT *
            FROM items
            ORDER BY stage, course_id, category, sort_order, title_ar
        """).fetchall()
        courses = con.execute("SELECT id,stage,name,sort_order FROM courses ORDER BY stage,sort_order,id").fetchall()
        ui_row = con.execute(
            "SELECT value FROM settings WHERE key='ui_texts'"
        ).fetchone()

    try:
        ui_texts = json.loads(ui_row["value"]) if ui_row else {}
        if not isinstance(ui_texts, dict):
            ui_texts = {}
    except (TypeError, ValueError, json.JSONDecodeError):
        ui_texts = {}

    with db() as con:
        deleted_rows = con.execute("SELECT key FROM settings WHERE key LIKE 'deleted_category:%' AND value='1'").fetchall()
    deleted_categories = [":".join(row["key"].split(":")[1:]) for row in deleted_rows]

    return {
        "deleted_categories": deleted_categories,
        "ui_texts": ui_texts,
        "user": {
            "id": user["id"],
            "first_name": user.get("first_name", ""),
            "username": user.get("username", ""),
        },
        "is_admin": int(user["id"]) in ADMIN_IDS,
        "items": [
            item_dict(row)
            for row in rows
        ],
        "courses": [dict(row) for row in courses],
    }


@app.put("/api/admin/ui-texts")
def update_ui_texts(
    payload: dict = Body(default={}),
    authorization: str | None = Header(default=None)
):
    user = get_user(authorization)
    require_admin(user)
    allowed_keys = {"brand.logo", "brand.eyebrow", "brand.status", "brand.title", "brand.subtitle", "brand.university", "brand.slogan", "nav.home", "nav.admin", "home.title", "home.eyebrow", "home.hint", "home.stagePrefix", "home.stageSuffix", "home.countLabel", "home.footer", "stage.1", "stage.2", "stage.3", "stage.4", "category.subject.ar", "category.subject.en", "category.subject.icon", "category.lab.ar", "category.lab.en", "category.lab.icon", "category.open", "category.empty", "category.itemCountSubjects", "category.itemCountLabs", "admin.title", "admin.backHome", "admin.backStages", "admin.stageTitle", "admin.stageAction", "admin.stageEnglish", "admin.editButton", "admin.addSubject", "admin.addLab", "admin.save", "files.back", "files.loading", "files.empty", "files.open", "files.addTitle", "files.pickLabel", "files.positionLabel", "files.uploadPhone", "files.uploadTelegram", "files.uploading", "files.addSuccess", "files.deleteConfirm", "files.deleted", "files.reorderSuccess", "search.title", "search.eyebrow", "search.empty", "messages.noItems", "home.heading", "category.subject.label", "category.lab.label", "admin.heading", "admin.stageLabel", "search.heading"}
    incoming = payload.get("texts", {})
    if not isinstance(incoming, dict):
        raise HTTPException(422, "Invalid UI text data.")
    clean = {}
    for key, value in incoming.items():
        if key not in allowed_keys or not isinstance(value, str):
            continue
        value = value.strip()
        if len(value) > 180:
            raise HTTPException(422, f"Text is too long: {key}")
        clean[key] = value
    with db() as con:
        row = con.execute("SELECT value FROM settings WHERE key='ui_texts'").fetchone()
        try:
            current = json.loads(row["value"]) if row else {}
            if not isinstance(current, dict):
                current = {}
        except (TypeError, ValueError, json.JSONDecodeError):
            current = {}
        current.update(clean)
        con.execute("""
            INSERT INTO settings(key, value) VALUES('ui_texts', ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, (json.dumps(current, ensure_ascii=False),))
    return {"ok": True, "ui_texts": current}


# =========================================================
# ITEMS MANAGEMENT
# =========================================================

@app.post("/api/items")
def create_item(
    payload: ItemInput,
    authorization: str | None = Header(default=None)
):

    user = get_user(authorization)
    require_admin(user)

    if payload.url and not payload.url.startswith("https://"):
        raise HTTPException(
            422,
            "Only HTTPS links are allowed."
        )

    now = int(time.time())

    with db() as con:

        exists = con.execute(
            "SELECT id FROM items WHERE id=?",
            (payload.id,)
        ).fetchone()

        if exists:
            raise HTTPException(
                409,
                "This item ID already exists."
            )

        course_id = payload.course_id
        if not course_id:
            course = con.execute("SELECT id FROM courses WHERE stage=? ORDER BY sort_order,id LIMIT 1", (payload.stage,)).fetchone()
            course_id = course["id"] if course else None
        if not con.execute("SELECT id FROM courses WHERE id=? AND stage=?", (course_id, payload.stage)).fetchone():
            raise HTTPException(422, "اختر كورساً صحيحاً تابعاً للمرحلة.")
        con.execute("""
            INSERT INTO items
            (id,title_ar,title_en,category,icon,description,url,sort_order,stage,updated_at,course_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """, (
            payload.id,payload.title_ar,payload.title_en,payload.category,payload.icon,
            payload.description,payload.url,payload.sort_order,payload.stage,now,course_id
        ))

    return {"ok": True}


@app.put("/api/items/{item_id}")
def update_item(
    item_id: str,
    payload: ItemInput,
    authorization: str | None = Header(default=None)
):

    user = get_user(authorization)
    require_admin(user)

    if item_id != payload.id:
        raise HTTPException(
            400,
            "Item ID cannot be changed."
        )

    if payload.url and not payload.url.startswith("https://"):
        raise HTTPException(
            422,
            "Only HTTPS links are allowed."
        )

    with db() as con:

        course_id = payload.course_id
        if not course_id:
            course = con.execute("SELECT id FROM courses WHERE stage=? ORDER BY sort_order,id LIMIT 1", (payload.stage,)).fetchone()
            course_id = course["id"] if course else None
        if not con.execute("SELECT id FROM courses WHERE id=? AND stage=?", (course_id, payload.stage)).fetchone():
            raise HTTPException(422, "اختر كورساً صحيحاً تابعاً للمرحلة.")
        cur = con.execute("""
            UPDATE items
            SET title_ar=?,title_en=?,category=?,icon=?,description=?,url=?,sort_order=?,stage=?,updated_at=?,course_id=?
            WHERE id=?
        """, (
            payload.title_ar,payload.title_en,payload.category,payload.icon,
            payload.description,payload.url,payload.sort_order,payload.stage,
            int(time.time()),course_id,item_id
        ))

        if cur.rowcount == 0:
            raise HTTPException(
                404,
                "Item not found."
            )

    return {"ok": True}


@app.delete("/api/items/{item_id}")
def delete_item(
    item_id: str,
    authorization: str | None = Header(default=None)
):

    user = get_user(authorization)
    require_admin(user)

    with db() as con:

        rows = con.execute(
            "SELECT stored_name FROM item_files WHERE item_id=?",
            (item_id,)
        ).fetchall()

        cur = con.execute(
            "DELETE FROM items WHERE id=?",
            (item_id,)
        )

        if cur.rowcount == 0:
            raise HTTPException(
                404,
                "Item not found."
            )

        con.execute(
            "DELETE FROM item_files WHERE item_id=?",
            (item_id,)
        )
        con.execute(
            "DELETE FROM item_sections WHERE item_id=?",
            (item_id,)
        )

    for row in rows:

        try:
            (
                UPLOAD_DIR / row["stored_name"]
            ).unlink(missing_ok=True)

        except OSError:
            pass

    return {"ok": True}


@app.get("/api/categories/{category}/summary")
def category_delete_summary(
    category: str,
    stage: int = Query(..., ge=1, le=4),
    course_id: str = Query(..., min_length=3, max_length=80),
    authorization: str | None = Header(default=None),
):
    user = get_user(authorization)
    require_admin(user)
    if category not in {"subject", "lab"}:
        raise HTTPException(404, "القسم غير موجود.")
    with db() as con:
        if not con.execute("SELECT id FROM courses WHERE id=? AND stage=?", (course_id, stage)).fetchone():
            raise HTTPException(404, "الكورس غير موجود.")
        item_count = con.execute(
            "SELECT COUNT(*) FROM items WHERE stage=? AND course_id=? AND category=?",
            (stage, course_id, category)
        ).fetchone()[0]
        file_count = con.execute("""
            SELECT COUNT(*) FROM item_files f JOIN items i ON i.id=f.item_id
            WHERE i.stage=? AND i.course_id=? AND i.category=?
        """, (stage, course_id, category)).fetchone()[0]
    return {"item_count": item_count, "file_count": file_count}


@app.delete("/api/categories/{category}")
def delete_category(
    category: str,
    stage: int = Query(..., ge=1, le=4),
    course_id: str = Query(..., min_length=3, max_length=80),
    authorization: str | None = Header(default=None),
):
    user = get_user(authorization)
    require_admin(user)
    if category not in {"subject", "lab"}:
        raise HTTPException(404, "القسم غير موجود.")

    with db() as con:
        if not con.execute("SELECT id FROM courses WHERE id=? AND stage=?", (course_id, stage)).fetchone():
            raise HTTPException(404, "الكورس غير موجود.")
        items = con.execute(
            "SELECT id FROM items WHERE stage=? AND course_id=? AND category=?",
            (stage, course_id, category)
        ).fetchall()
        item_ids = [row["id"] for row in items]
        if item_ids:
            placeholders = ",".join("?" for _ in item_ids)
            files = con.execute(
                f"SELECT stored_name FROM item_files WHERE item_id IN ({placeholders})",
                item_ids
            ).fetchall()
            file_count = len(files)
            con.execute(f"DELETE FROM item_files WHERE item_id IN ({placeholders})", item_ids)
            con.execute(f"DELETE FROM item_sections WHERE item_id IN ({placeholders})", item_ids)
            con.execute(f"DELETE FROM items WHERE id IN ({placeholders})", item_ids)
        else:
            files = []
            file_count = 0

        hidden_key = f"deleted_category:{stage}:{course_id}:{category}"
        con.execute(
            "INSERT INTO settings(key,value) VALUES(?, '1') "
            "ON CONFLICT(key) DO UPDATE SET value='1'",
            (hidden_key,)
        )

    for row in files:
        try:
            (UPLOAD_DIR / row["stored_name"]).unlink(missing_ok=True)
        except OSError:
            pass

    return {"ok": True, "item_count": len(items), "file_count": file_count}


@app.get("/api/courses")
def list_courses(stage: int = Query(..., ge=1, le=4), authorization: str | None = Header(default=None)):
    get_user(authorization)
    with db() as con:
        rows = con.execute("SELECT id,stage,name,sort_order FROM courses WHERE stage=? ORDER BY sort_order,id", (stage,)).fetchall()
    return {"courses": [dict(row) for row in rows]}


@app.delete("/api/courses/{course_id}")
def delete_course(course_id: str, authorization: str | None = Header(default=None)):
    user = get_user(authorization)
    require_admin(user)
    with db() as con:
        course = con.execute("SELECT id FROM courses WHERE id=?", (course_id,)).fetchone()
        if not course:
            raise HTTPException(404, "الكورس غير موجود.")
        item_ids = [row["id"] for row in con.execute("SELECT id FROM items WHERE course_id=?", (course_id,)).fetchall()]
        stored_files = con.execute("""
            SELECT f.stored_name FROM item_files f JOIN items i ON i.id=f.item_id
            WHERE i.course_id=?
        """, (course_id,)).fetchall()
        con.execute("DELETE FROM telegram_upload_sessions WHERE item_id IN (SELECT id FROM items WHERE course_id=?)", (course_id,))
        con.execute("DELETE FROM item_files WHERE item_id IN (SELECT id FROM items WHERE course_id=?)", (course_id,))
        con.execute("DELETE FROM item_sections WHERE item_id IN (SELECT id FROM items WHERE course_id=?)", (course_id,))
        con.execute("DELETE FROM items WHERE course_id=?", (course_id,))
        con.execute("DELETE FROM courses WHERE id=?", (course_id,))
    for row in stored_files:
        try:
            (UPLOAD_DIR / row["stored_name"]).unlink(missing_ok=True)
        except OSError:
            pass
    return {"ok": True, "item_count": len(item_ids), "file_count": len(stored_files)}


@app.get("/api/items/{item_id}/sections")
def list_item_sections(item_id: str, authorization: str | None = Header(default=None)):
    get_user(authorization)
    with db() as con:
        if not con.execute("SELECT id FROM items WHERE id=?", (item_id,)).fetchone():
            raise HTTPException(404, "المادة غير موجودة.")
        rows = con.execute("SELECT id,item_id,title,sort_order FROM item_sections WHERE item_id=? ORDER BY sort_order,title", (item_id,)).fetchall()
    return {"sections":[dict(row) for row in rows]}


@app.post("/api/items/{item_id}/sections")
def create_item_section(item_id: str, payload: dict = Body(...), authorization: str | None = Header(default=None)):
    user = get_user(authorization); require_admin(user)
    title = str(payload.get("title","")).strip()
    if not title or len(title)>100: raise HTTPException(422,"اسم القسم مطلوب وبحد أقصى 100 حرف.")
    section_id = uuid.uuid4().hex
    with db() as con:
        if not con.execute("SELECT id FROM items WHERE id=?", (item_id,)).fetchone():
            raise HTTPException(404,"المادة غير موجودة.")
        order = con.execute("SELECT COUNT(*) FROM item_sections WHERE item_id=?", (item_id,)).fetchone()[0]
        con.execute("INSERT INTO item_sections(id,item_id,title,sort_order,created_at) VALUES(?,?,?,?,?)",(section_id,item_id,title,(order+1)*10,int(time.time())))
    return {"ok":True,"section":{"id":section_id,"item_id":item_id,"title":title}}


@app.put("/api/sections/{section_id}")
def rename_item_section(section_id: str, payload: dict = Body(...), authorization: str | None = Header(default=None)):
    user=get_user(authorization); require_admin(user)
    title=str(payload.get("title","")).strip()
    if not title or len(title)>100: raise HTTPException(422,"اسم القسم مطلوب وبحد أقصى 100 حرف.")
    with db() as con:
        cur=con.execute("UPDATE item_sections SET title=? WHERE id=?",(title,section_id))
        if not cur.rowcount: raise HTTPException(404,"القسم غير موجود.")
    return {"ok":True}


@app.delete("/api/sections/{section_id}")
def delete_item_section(section_id: str, authorization: str | None = Header(default=None)):
    user=get_user(authorization); require_admin(user)
    with db() as con:
        section=con.execute("SELECT id FROM item_sections WHERE id=?",(section_id,)).fetchone()
        if not section: raise HTTPException(404,"القسم غير موجود.")
        files=con.execute("SELECT stored_name FROM item_files WHERE section_id=?",(section_id,)).fetchall()
        con.execute("DELETE FROM item_files WHERE section_id=?",(section_id,))
        con.execute("DELETE FROM item_sections WHERE id=?",(section_id,))
    for row in files:
        try: (UPLOAD_DIR/row["stored_name"]).unlink(missing_ok=True)
        except OSError: pass
    return {"ok":True}


@app.get("/api/sections/{section_id}/files")
def list_section_files(section_id: str, authorization: str | None = Header(default=None)):
    get_user(authorization)
    with db() as con:
        if not con.execute("SELECT id FROM item_sections WHERE id=?",(section_id,)).fetchone():
            raise HTTPException(404,"القسم غير موجود.")
        rows=con.execute("SELECT * FROM item_files WHERE section_id=? ORDER BY sort_order,created_at",(section_id,)).fetchall()
    return {"files":[file_dict(row) for row in rows]}


@app.post("/api/sections/{section_id}/files")
async def upload_section_file(section_id: str, file: UploadFile = File(...), position: int | None = Form(default=None), authorization: str | None = Header(default=None)):
    user=get_user(authorization); require_admin(user)
    with db() as con:
        section=con.execute("SELECT id,item_id FROM item_sections WHERE id=?",(section_id,)).fetchone()
    if not section: raise HTTPException(404,"القسم غير موجود.")
    original=Path(file.filename or "file").name
    suffix=Path(original).suffix.lower()
    allowed={".pdf",".png",".jpg",".jpeg",".webp",".gif",".doc",".docx",".ppt",".pptx",".xls",".xlsx",".txt",".zip",".mp4"}
    if suffix not in allowed: raise HTTPException(415,"نوع الملف غير مدعوم.")
    stored=f"{uuid.uuid4().hex}{suffix}"; dest=UPLOAD_DIR/stored; total=0
    try:
        with dest.open("wb") as out:
            while True:
                chunk=await file.read(1024*1024)
                if not chunk: break
                total+=len(chunk)
                if total>MAX_UPLOAD_SIZE: raise HTTPException(413,"حجم الملف يتجاوز 30 MB.")
                out.write(chunk)
    except Exception:
        dest.unlink(missing_ok=True); raise
    finally: await file.close()
    if not total: dest.unlink(missing_ok=True); raise HTTPException(400,"الملف فارغ.")
    fid=uuid.uuid4().hex
    with db() as con:
        current=con.execute("SELECT id FROM item_files WHERE section_id=? ORDER BY sort_order,created_at",(section_id,)).fetchall()
        at=max(1,min(int(position or len(current)+1),len(current)+1))
        for i,row in enumerate(current,1):
            con.execute("UPDATE item_files SET sort_order=? WHERE id=?",( (i+1 if i>=at else i)*10,row["id"]))
        con.execute("""INSERT INTO item_files(id,item_id,section_id,display_name,stored_name,content_type,file_size,sort_order,created_at)
                       VALUES(?,?,?,?,?,?,?,?,?)""",(fid,section["item_id"],section_id,Path(original).stem[:160],stored,file.content_type or "application/octet-stream",total,at*10,int(time.time())))
    return {"ok":True,"file":{"id":fid,"name":Path(original).stem[:160]}}


@app.get("/api/admin/status")
def admin_status(
    authorization: str | None = Header(default=None)
):

    user = get_user(authorization)

    return {
        "is_admin": int(user["id"]) in ADMIN_IDS
    }


# =========================================================
# FILE HELPERS
# =========================================================

def file_dict(row):

    return {
        "id": row["id"],
        "item_id": row["item_id"],
        "name": row["display_name"],
        "content_type": row["content_type"],
        "size": row["file_size"],
        "created_at": row["created_at"],
        "sort_order": row["sort_order"],
        "url": f"/api/files/{row['id']}/download",
        "preview_url": f"/api/files/{row['id']}/preview",
    }


def verify_file_user(
    authorization: str | None = None,
    auth: str | None = None
):

    raw = (
        authorization[4:].strip()
        if authorization and authorization.startswith("tma ")
        else (auth or "")
    )

    return validate_init_data(raw)


# =========================================================
# LIST ITEM FILES
# =========================================================

@app.get("/api/items/{item_id}/files")
def list_item_files(
    item_id: str,
    authorization: str | None = Header(default=None)
):

    get_user(authorization)

    with db() as con:

        exists = con.execute(
            "SELECT id FROM items WHERE id=?",
            (item_id,)
        ).fetchone()

        if not exists:
            raise HTTPException(
                404,
                "المادة غير موجودة."
            )

        rows = con.execute("""
            SELECT *
            FROM item_files
            WHERE item_id=? AND section_id IS NULL
            ORDER BY sort_order ASC, created_at ASC
        """, (item_id,)).fetchall()

    return {
        "files": [
            file_dict(row)
            for row in rows
        ]
    }


# =========================================================
# UPLOAD FILE FROM PHONE
# =========================================================

@app.post("/api/items/{item_id}/files")
async def upload_item_file(
    item_id: str,
    file: UploadFile = File(...),
    display_name: str = Form(""),
    position: int | None = Form(default=None),
    authorization: str | None = Header(default=None),
):

    user = get_user(authorization)
    require_admin(user)

    with db() as con:

        exists = con.execute(
            "SELECT id FROM items WHERE id=?",
            (item_id,)
        ).fetchone()

    if not exists:
        raise HTTPException(
            404,
            "المادة غير موجودة."
        )

    original_name = Path(
        file.filename or "file"
    ).name

    suffix = Path(original_name).suffix.lower()

    allowed_extensions = {
        ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif",
        ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx",
        ".txt", ".zip", ".mp4"
    }

    if suffix not in allowed_extensions:
        raise HTTPException(
            415,
            "نوع الملف غير مدعوم."
        )

    stored_name = f"{uuid.uuid4().hex}{suffix}"

    destination = UPLOAD_DIR / stored_name
    total = 0

    try:

        with destination.open("wb") as out:

            while True:

                chunk = await file.read(
                    1024 * 1024
                )

                if not chunk:
                    break

                total += len(chunk)

                if total > MAX_UPLOAD_SIZE:
                    raise HTTPException(
                        413,
                        "حجم الملف يتجاوز 30 MB."
                    )

                out.write(chunk)

    except Exception:

        destination.unlink(missing_ok=True)
        raise

    finally:
        await file.close()

    if total == 0:

        destination.unlink(missing_ok=True)

        raise HTTPException(
            400,
            "الملف فارغ."
        )

    file_id = uuid.uuid4().hex

    clean_name = (
        (display_name or "").strip()
        or Path(original_name).stem
    )

    clean_name = clean_name[:160]

    content_type = (
        file.content_type
        or "application/octet-stream"
    )

    with db() as con:

        current = con.execute("""
            SELECT id,sort_order
            FROM item_files
            WHERE item_id=? AND section_id IS NULL
            ORDER BY sort_order,created_at
        """, (item_id,)).fetchall()

        insert_at = (
            len(current) + 1
            if position is None
            else max(
                1,
                min(
                    int(position),
                    len(current) + 1
                )
            )
        )

        for index, existing_file in enumerate(
            current,
            start=1
        ):

            new_index = (
                index + 1
                if index >= insert_at
                else index
            )

            con.execute(
                "UPDATE item_files SET sort_order=? WHERE id=?",
                (
                    new_index * 10,
                    existing_file["id"]
                )
            )

        con.execute("""
            INSERT INTO item_files
            (
                id,item_id,display_name,stored_name,
                content_type,file_size,sort_order,created_at
            )
            VALUES (?,?,?,?,?,?,?,?)
        """, (
            file_id,
            item_id,
            clean_name,
            stored_name,
            content_type,
            total,
            insert_at * 10,
            int(time.time())
        ))

    return {
        "ok": True,
        "file": {
            "id": file_id,
            "name": clean_name
        }
    }


# =========================================================
# TELEGRAM: CREATE UPLOAD SESSION
# =========================================================

@app.post("/api/telegram-upload/session")
def create_telegram_upload_session(
    payload: TelegramUploadSessionInput,
    authorization: str | None = Header(default=None),
):

    user = get_user(authorization)
    require_admin(user)

    if not BOT_USERNAME:
        raise HTTPException(
            503,
            "BOT_USERNAME is not configured."
        )

    if not BRIDGE_SECRET:
        raise HTTPException(
            503,
            "UASE_BRIDGE_SECRET is not configured."
        )

    with db() as con:

        item = con.execute(
            "SELECT id FROM items WHERE id=?",
            (payload.item_id,)
        ).fetchone()

        if not item:
            raise HTTPException(
                404,
                "المادة أو المختبر غير موجود."
            )

        if payload.section_id:
            section = con.execute(
                "SELECT id FROM item_sections WHERE id=? AND item_id=?",
                (payload.section_id, payload.item_id)
            ).fetchone()
            if not section:
                raise HTTPException(404, "القسم غير موجود داخل هذه المادة.")
            count = con.execute(
                "SELECT COUNT(*) FROM item_files WHERE section_id=?",
                (payload.section_id,)
            ).fetchone()[0]
        else:
            count = con.execute(
                "SELECT COUNT(*) FROM item_files WHERE item_id=? AND section_id IS NULL",
                (payload.item_id,)
            ).fetchone()[0]

        position = min(payload.position, count + 1)

        token = secrets.token_urlsafe(32)

        now = int(time.time())
        expires_at = now + 600

        con.execute("""
            INSERT INTO telegram_upload_sessions
            (
                token,admin_id,item_id,section_id,position,
                expires_at,used,created_at
            )
            VALUES (?,?,?,?,?,?,0,?)
        """, (
            token,
            int(user["id"]),
            payload.item_id,
            payload.section_id,
            position,
            expires_at,
            now
        ))

    return {
        "ok": True,
        "bot_url": (
            f"https://t.me/{BOT_USERNAME}"
            f"?start=uaseupload_{token}"
        ),
        "expires_at": expires_at,
        "position": position
    }


# =========================================================
# TELEGRAM: RECEIVE FILE FROM HARD STUDY BOT
# =========================================================

@app.post("/api/telegram-upload/complete")
async def complete_telegram_upload(
    token: str = Form(...),
    admin_id: int = Form(...),
    file: UploadFile = File(...),
    bridge_secret: str | None = Header(
        default=None,
        alias="X-UASE-Bridge-Secret"
    ),
):

    if not BRIDGE_SECRET:
        raise HTTPException(
            503,
            "Bridge secret is not configured."
        )

    if (
        not bridge_secret
        or not hmac.compare_digest(
            bridge_secret,
            BRIDGE_SECRET
        )
    ):
        raise HTTPException(
            403,
            "Invalid bridge authentication."
        )

    if admin_id not in ADMIN_IDS:
        raise HTTPException(
            403,
            "غير مسموح لهذا المشرف."
        )

    with db() as con:

        session = con.execute(
            "SELECT * FROM telegram_upload_sessions WHERE token=?",
            (token,)
        ).fetchone()

        if not session:
            raise HTTPException(
                404,
                "جلسة الرفع غير موجودة."
            )

        if session["used"]:
            raise HTTPException(
                409,
                "تم استخدام جلسة الرفع مسبقاً."
            )

        if int(session["expires_at"]) < int(time.time()):
            raise HTTPException(
                410,
                "انتهت صلاحية جلسة الرفع."
            )

        if int(session["admin_id"]) != admin_id:
            raise HTTPException(
                403,
                "المشرف لا يطابق صاحب جلسة الرفع."
            )

        item = con.execute(
            "SELECT id FROM items WHERE id=?",
            (session["item_id"],)
        ).fetchone()

        if not item:
            raise HTTPException(
                404,
                "المادة أو المختبر غير موجود."
            )

    original_name = Path(
        file.filename or "telegram_file"
    ).name

    suffix = Path(original_name).suffix.lower()

    allowed_extensions = {
        ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif",
        ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx",
        ".txt", ".zip", ".mp4"
    }

    if suffix not in allowed_extensions:
        raise HTTPException(
            415,
            "نوع الملف غير مدعوم."
        )

    stored_name = f"{uuid.uuid4().hex}{suffix}"

    destination = UPLOAD_DIR / stored_name

    total = 0

    try:

        with destination.open("wb") as out:

            while True:

                chunk = await file.read(
                    1024 * 1024
                )

                if not chunk:
                    break

                total += len(chunk)

                if total > MAX_UPLOAD_SIZE:
                    raise HTTPException(
                        413,
                        "حجم الملف يتجاوز 30 MB."
                    )

                out.write(chunk)

    except Exception:

        destination.unlink(missing_ok=True)
        raise

    finally:
        await file.close()

    if total == 0:

        destination.unlink(missing_ok=True)

        raise HTTPException(
            400,
            "الملف فارغ."
        )

    file_id = uuid.uuid4().hex

    clean_name = Path(
        original_name
    ).stem[:160]

    content_type = (
        file.content_type
        or "application/octet-stream"
    )

    try:

        with db() as con:

            # Serialize simultaneous Telegram album uploads so each file gets
            # the next position in the session's send order.
            con.execute("BEGIN IMMEDIATE")

            # Recheck session before saving.
            session = con.execute(
                "SELECT * FROM telegram_upload_sessions WHERE token=?",
                (token,)
            ).fetchone()

            if (
                not session
                or session["used"]
                or int(session["expires_at"]) < int(time.time())
                or int(session["admin_id"]) != admin_id
            ):
                raise HTTPException(
                    409,
                    "جلسة الرفع غير صالحة أو مستخدمة."
                )

            if session["section_id"]:
                current = con.execute("""
                    SELECT id
                    FROM item_files
                    WHERE section_id=?
                    ORDER BY sort_order ASC, created_at ASC
                """, (session["section_id"],)).fetchall()
            else:
                current = con.execute("""
                    SELECT id
                    FROM item_files
                    WHERE item_id=? AND section_id IS NULL
                    ORDER BY sort_order ASC, created_at ASC
                """, (session["item_id"],)).fetchall()

            insert_at = max(
                1,
                min(
                    int(session["position"]),
                    len(current) + 1
                )
            )

            for index, existing_file in enumerate(
                current,
                start=1
            ):

                new_index = (
                    index + 1
                    if index >= insert_at
                    else index
                )

                con.execute(
                    "UPDATE item_files SET sort_order=? WHERE id=?",
                    (
                        new_index * 10,
                        existing_file["id"]
                    )
                )

            con.execute("""
                INSERT INTO item_files
                (
                    id,item_id,section_id,display_name,stored_name,
                    content_type,file_size,sort_order,created_at
                )
                VALUES (?,?,?,?,?,?,?,?,?)
            """, (
                file_id,
                session["item_id"],
                session["section_id"],
                clean_name,
                stored_name,
                content_type,
                total,
                insert_at * 10,
                int(time.time())
            ))

            # Keep the session open. Advance its insertion point so the next
            # Telegram file is placed immediately after the previous one.
            con.execute("""
                UPDATE telegram_upload_sessions
                SET position=?
                WHERE token=?
            """, (insert_at + 1, token))

    except Exception:

        destination.unlink(missing_ok=True)
        raise

    return {
        "ok": True,
        "file": {
            "id": file_id,
            "name": clean_name,
            "size": total
        }
    }


# =========================================================
# TELEGRAM: FINISH MULTI-FILE UPLOAD SESSION
# =========================================================

@app.post("/api/telegram-upload/finish")
def finish_telegram_upload_session(
    token: str = Form(...),
    admin_id: int = Form(...),
    bridge_secret: str | None = Header(
        default=None,
        alias="X-UASE-Bridge-Secret"
    ),
):
    if not BRIDGE_SECRET:
        raise HTTPException(503, "Bridge secret is not configured.")

    if (
        not bridge_secret
        or not hmac.compare_digest(bridge_secret, BRIDGE_SECRET)
    ):
        raise HTTPException(403, "Invalid bridge authentication.")

    if admin_id not in ADMIN_IDS:
        raise HTTPException(403, "غير مسموح لهذا المشرف.")

    with db() as con:
        session = con.execute(
            "SELECT * FROM telegram_upload_sessions WHERE token=?",
            (token,)
        ).fetchone()

        if not session:
            raise HTTPException(404, "جلسة الرفع غير موجودة.")

        if int(session["admin_id"]) != admin_id:
            raise HTTPException(403, "المشرف لا يطابق صاحب جلسة الرفع.")

        if int(session["expires_at"]) < int(time.time()):
            raise HTTPException(410, "انتهت صلاحية جلسة الرفع.")

        if session["used"]:
            return {"ok": True, "already_finished": True}

        con.execute(
            "UPDATE telegram_upload_sessions SET used=1 WHERE token=?",
            (token,)
        )

    return {"ok": True}


# =========================================================
# REORDER FILE
# =========================================================

@app.patch("/api/files/{file_id}/order")
def reorder_item_file(
    file_id: str,
    payload: dict,
    authorization: str | None = Header(default=None),
):

    user = get_user(authorization)
    require_admin(user)

    try:
        position = int(
            payload.get("position", 0)
        )

    except (TypeError, ValueError):
        raise HTTPException(
            422,
            "رقم الترتيب غير صالح."
        )

    if position < 1:
        raise HTTPException(
            422,
            "يجب أن يبدأ الترتيب من الرقم 1."
        )

    with db() as con:

        selected = con.execute(
            "SELECT id,item_id,section_id FROM item_files WHERE id=?",
            (file_id,)
        ).fetchone()

        if not selected:
            raise HTTPException(
                404,
                "الملف غير موجود."
            )

        rows = con.execute("""
            SELECT id
            FROM item_files
            WHERE item_id=? AND section_id IS ?
            ORDER BY sort_order,created_at
        """, (
            selected["item_id"],
            selected["section_id"],
        )).fetchall()

        ids = [
            row["id"]
            for row in rows
        ]

        ids.remove(file_id)

        target = min(
            position,
            len(ids) + 1
        ) - 1

        ids.insert(
            target,
            file_id
        )

        for index, current_id in enumerate(
            ids,
            start=1
        ):

            con.execute(
                "UPDATE item_files SET sort_order=? WHERE id=?",
                (
                    index * 10,
                    current_id
                )
            )

    return {
        "ok": True,
        "position": min(position, len(ids))
    }


# =========================================================
# RENAME FILE
# =========================================================

@app.patch("/api/files/{file_id}")
def rename_item_file(
    file_id: str,
    payload: dict,
    authorization: str | None = Header(default=None),
):

    user = get_user(authorization)
    require_admin(user)

    name = str(
        payload.get("name", "")
    ).strip()

    if not name or len(name) > 160:
        raise HTTPException(
            422,
            "اكتب اسماً من 1 إلى 160 حرفاً."
        )

    with db() as con:

        cur = con.execute(
            "UPDATE item_files SET display_name=? WHERE id=?",
            (name, file_id)
        )

        if cur.rowcount == 0:
            raise HTTPException(
                404,
                "الملف غير موجود."
            )

    return {"ok": True}


# =========================================================
# DELETE FILE
# =========================================================

@app.delete("/api/files/{file_id}")
def delete_item_file(
    file_id: str,
    authorization: str | None = Header(default=None),
):

    user = get_user(authorization)
    require_admin(user)

    with db() as con:

        row = con.execute(
            "SELECT stored_name,item_id,section_id FROM item_files WHERE id=?",
            (file_id,)
        ).fetchone()

        if not row:
            raise HTTPException(
                404,
                "الملف غير موجود."
            )

        item_id = row["item_id"]

        con.execute(
            "DELETE FROM item_files WHERE id=?",
            (file_id,)
        )

        remaining = con.execute("""
            SELECT id
            FROM item_files
            WHERE item_id=? AND section_id IS ?
            ORDER BY sort_order,created_at
        """, (item_id,row["section_id"])).fetchall()

        for index, current in enumerate(
            remaining,
            start=1
        ):

            con.execute(
                "UPDATE item_files SET sort_order=? WHERE id=?",
                (
                    index * 10,
                    current["id"]
                )
            )

    (
        UPLOAD_DIR / row["stored_name"]
    ).unlink(missing_ok=True)

    return {"ok": True}


# =========================================================
# DOWNLOAD FILE
# =========================================================

@app.get("/api/files/{file_id}/download")
def download_item_file(
    file_id: str,
    authorization: str | None = Header(default=None),
    auth: str | None = Query(default=None),
):

    verify_file_user(
        authorization,
        auth
    )

    with db() as con:

        row = con.execute(
            "SELECT * FROM item_files WHERE id=?",
            (file_id,)
        ).fetchone()

    if not row:
        raise HTTPException(
            404,
            "الملف غير موجود."
        )

    path = UPLOAD_DIR / row["stored_name"]

    if not path.is_file():
        raise HTTPException(
            404,
            "الملف غير متاح على الخادم."
        )

    suffix = path.suffix

    download_name = (
        f"{row['display_name']}{suffix}"
    )

    return FileResponse(
        path,
        media_type=row["content_type"],
        filename=download_name,
        content_disposition_type="attachment",
    )


# =========================================================
# PREVIEW FILE
# =========================================================

@app.get("/api/files/{file_id}/preview")
def preview_item_file(
    file_id: str,
    authorization: str | None = Header(default=None),
    auth: str | None = Query(default=None),
):

    verify_file_user(
        authorization,
        auth
    )

    with db() as con:

        row = con.execute(
            "SELECT * FROM item_files WHERE id=?",
            (file_id,)
        ).fetchone()

    if not row:
        raise HTTPException(
            404,
            "الملف غير موجود."
        )

    path = UPLOAD_DIR / row["stored_name"]

    if not path.is_file():
        raise HTTPException(
            404,
            "الملف غير متاح على الخادم."
        )

    content_type = (
        row["content_type"]
        or "application/octet-stream"
    ).lower()

    inline = (
        content_type.startswith("image/")
        or content_type == "application/pdf"
        or content_type.startswith("video/")
        or content_type.startswith("audio/")
        or content_type.startswith("text/")
    )

    display_name = (
        f"{row['display_name']}{path.suffix}"
    )

    return FileResponse(
        path,
        media_type=content_type,
        filename=display_name,
        content_disposition_type=(
            "inline" if inline else "attachment"
        ),
    )

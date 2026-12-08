
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
import unicodedata
import uuid

from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qsl
from urllib.request import Request, urlopen

from fastapi import (
    FastAPI, Header, HTTPException, UploadFile,
    File, Form, Query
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

DB_PATH = Path(os.getenv("DATABASE_PATH", str(DATA_DIR / "uase.db")))

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
BOT_USERNAME = os.getenv("BOT_USERNAME", "Aliak_bot").strip().lstrip("@")
BRIDGE_SECRET = os.getenv("UASE_BRIDGE_SECRET", "").strip()

ADMIN_IDS = {
    int(x.strip())
    for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}

INIT_DATA_MAX_AGE = int(os.getenv("INIT_DATA_MAX_AGE", "86400"))


# =========================================================
# FASTAPI
# =========================================================

app = FastAPI(
    title="UASE Aviation Command Center",
    version="1.2.0"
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
    ("num-analysis", "التحليلات العددية", "Numerical Analysis",
     "subject", "🔢", "المحاضرات والملفات الخاصة بالتحليلات العددية.", "", 10),

    ("analog-communications", "الاتصالات التماثلية", "Analog Communications",
     "subject", "〰️", "المحاضرات والملفات الخاصة بالاتصالات التماثلية.", "", 20),

    ("control-theory", "نظرية السيطرة", "Control Theory",
     "subject", "🕹️", "المحاضرات والملفات الخاصة بنظرية السيطرة.", "", 30),

    ("aircraft-dynamics", "ديناميك الطائرة", "Aircraft Dynamics",
     "subject", "🌀", "المحاضرات والملفات الخاصة بديناميك الطائرة.", "", 40),

    ("antennas", "الهوائيات وانتشار الموجات", "Antennas & Wave Propagation",
     "subject", "📡", "المحاضرات والملفات الخاصة بالهوائيات وانتشار الموجات.", "", 50),

    ("aircraft-systems", "أنظمة الطائرة", "Aircraft Systems",
     "subject", "🛩️", "المحاضرات والملفات الخاصة بأنظمة الطائرة.", "", 60),

    ("vibration-lab", "مختبر الاهتزازات", "Vibration Laboratory",
     "lab", "📳", "التجارب والقراءات والتقارير المختبرية.", "", 10),

    ("analog-lab", "مختبر الاتصالات التماثلية", "Analog Communications Lab",
     "lab", "📻", "التجارب والقراءات والتقارير المختبرية.", "", 20),

    ("timetable", "جدول المحاضرات", "Class Timetable",
     "schedule", "📅", "جدول المحاضرات الأسبوعي.", "", 10),
]


# =========================================================
# DEFAULT SECTION LABELS
# =========================================================

DEFAULT_LABELS = {
    "subject_ar": "المواد النظرية",
    "subject_en": "THEORETICAL SUBJECTS",
    "lab_ar": "المختبرات",
    "lab_en": "LABORATORIES",
}


# =========================================================
# DATABASE
# =========================================================

@contextmanager
def db():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")

    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def normalize_title(value):
    value = unicodedata.normalize("NFKC", str(value or ""))
    return " ".join(value.split()).strip()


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

        item_columns = {
            row[1] for row in con.execute(
                "PRAGMA table_info(items)"
            ).fetchall()
        }

        if "stage" not in item_columns:
            con.execute("""
                ALTER TABLE items
                ADD COLUMN stage INTEGER NOT NULL DEFAULT 3
            """)

        file_columns = {
            row[1] for row in con.execute(
                "PRAGMA table_info(item_files)"
            ).fetchall()
        }

        if "sort_order" not in file_columns:
            con.execute("""
                ALTER TABLE item_files
                ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0
            """)

            file_rows = con.execute("""
                SELECT id, item_id
                FROM item_files
                ORDER BY item_id, created_at DESC, id DESC
            """).fetchall()

            counters = {}

            for file_row in file_rows:
                item_key = file_row["item_id"]
                counters[item_key] = counters.get(item_key, 0) + 10

                con.execute(
                    "UPDATE item_files SET sort_order=? WHERE id=?",
                    (counters[item_key], file_row["id"])
                )

        # إضافة أسماء الأقسام الافتراضية دون استبدال أي تعديل سابق.
        for key, value in DEFAULT_LABELS.items():
            con.execute("""
                INSERT OR IGNORE INTO settings (key, value)
                VALUES (?, ?)
            """, (key, value))

        count = con.execute(
            "SELECT COUNT(*) FROM items"
        ).fetchone()[0]

        if count == 0:
            now = int(time.time())

            con.executemany("""
                INSERT INTO items
                (id,title_ar,title_en,category,icon,description,url,
                 sort_order,stage,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, [(*item, 3, now) for item in DEFAULT_ITEMS])


# =========================================================
# TARGETED DUPLICATE CLEANUP
# =========================================================

def cleanup_empty_duplicate_labs():
    """
    تنظيف محدود:
    - المرحلة الثالثة فقط.
    - المختبرات فقط.
    - الاسم المحدد فقط.
    - لا يحذف سجلاً يحتوي ملفات أو جلسة رفع معلقة.
    """

    target = normalize_title("مختبر الهوائيات وانتشار الموجات")

    with db() as con:
        con.execute("BEGIN IMMEDIATE")

        rows = con.execute("""
            SELECT *
            FROM items
            WHERE category='lab' AND stage=3
            ORDER BY updated_at ASC, sort_order ASC, id ASC
        """).fetchall()

        matches = [
            row for row in rows
            if normalize_title(row["title_ar"]) == target
        ]

        if len(matches) <= 1:
            return

        protected_ids = set()

        for row in matches:
            file_count = con.execute(
                "SELECT COUNT(*) FROM item_files WHERE item_id=?",
                (row["id"],)
            ).fetchone()[0]

            pending_count = con.execute("""
                SELECT COUNT(*)
                FROM telegram_upload_sessions
                WHERE item_id=? AND used=0 AND expires_at>?
            """, (row["id"], int(time.time()))).fetchone()[0]

            if file_count > 0 or pending_count > 0:
                protected_ids.add(row["id"])

        if protected_ids:
            for row in matches:
                if row["id"] in protected_ids:
                    continue

                con.execute(
                    "DELETE FROM items WHERE id=?",
                    (row["id"],)
                )
        else:
            keep_id = matches[0]["id"]

            for row in matches[1:]:
                if row["id"] != keep_id:
                    con.execute(
                        "DELETE FROM items WHERE id=?",
                        (row["id"],)
                    )


# =========================================================
# ITEM DUPLICATE PROTECTION
# =========================================================

def ensure_unique_item_title(
    con,
    title_ar,
    category,
    stage,
    exclude_id=None
):
    normalized = normalize_title(title_ar)

    rows = con.execute("""
        SELECT id, title_ar
        FROM items
        WHERE category=? AND stage=?
    """, (category, stage)).fetchall()

    for row in rows:
        if exclude_id and row["id"] == exclude_id:
            continue

        if normalize_title(row["title_ar"]) == normalized:
            raise HTTPException(
                409,
                "يوجد عنصر بالاسم نفسه في هذا القسم والمرحلة. غيّر الاسم أو عدّل العنصر الموجود."
            )


# =========================================================
# SECTION LABEL HELPERS
# =========================================================

def get_section_labels(con):
    labels = dict(DEFAULT_LABELS)

    rows = con.execute("""
        SELECT key, value
        FROM settings
        WHERE key IN (?, ?, ?, ?)
    """, tuple(DEFAULT_LABELS.keys())).fetchall()

    for row in rows:
        labels[row["key"]] = row["value"]

    return labels


def save_section_labels(con, labels):
    for key, value in labels.items():
        con.execute("""
            INSERT INTO settings (key, value)
            VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, (key, value))


# =========================================================
# TELEGRAM MENU BUTTON
# =========================================================

def set_menu_button():
    payload = json.dumps({
        "menu_button": {
            "type": "web_app",
            "text": "Open Student Portal",
            "web_app": {"url": WEBAPP_URL}
        }
    }).encode()

    req = Request(
        f"https://api.telegram.org/bot{BOT_TOKEN}/setChatMenuButton",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    with urlopen(req, timeout=15) as response:
        result = json.loads(response.read().decode())

    if not result.get("ok"):
        raise RuntimeError(
            result.get("description", "Telegram API error")
        )

    print("Telegram menu button configured.")


@app.on_event("startup")
def startup():
    init_db()

    try:
        cleanup_empty_duplicate_labs()
    except Exception as exc:
        print(f"Duplicate lab cleanup warning: {exc}")

    if BOT_TOKEN and WEBAPP_URL.startswith("https://"):
        try:
            set_menu_button()
        except Exception as exc:
            print(f"Menu button setup warning: {exc}")
    else:
        print(
            "Menu button not configured. "
            "Set BOT_TOKEN and HTTPS WEBAPP_URL."
        )


# =========================================================
# TELEGRAM AUTHENTICATION
# =========================================================

def validate_init_data(raw: str) -> dict:
    if not BOT_TOKEN:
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

        secret_key = hmac.new(
            b"WebAppData",
            BOT_TOKEN.encode(),
            hashlib.sha256
        ).digest()

        calculated_hash = hmac.new(
            secret_key,
            data_check_string.encode(),
            hashlib.sha256
        ).hexdigest()

        if not hmac.compare_digest(
            calculated_hash,
            received_hash
        ):
            raise ValueError("Invalid signature")

        auth_date = int(pairs.get("auth_date", "0"))

        if (
            auth_date <= 0
            or time.time() - auth_date > INIT_DATA_MAX_AGE
        ):
            raise ValueError("Expired init data")

        user = json.loads(pairs.get("user", "{}"))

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

    return validate_init_data(authorization[4:].strip())


def require_admin(user: dict):
    if int(user.get("id", 0)) not in ADMIN_IDS:
        raise HTTPException(403, "Admin access only.")


def verify_file_user(authorization=None, auth=None):
    raw = (
        authorization[4:].strip()
        if authorization and authorization.startswith("tma ")
        else (auth or "")
    )

    return validate_init_data(raw)


# =========================================================
# MODELS
# =========================================================

class ItemInput(BaseModel):
    id: str = Field(
        min_length=2,
        max_length=80,
        pattern=r"^[a-z0-9-]+$"
    )

    title_ar: str = Field(min_length=1, max_length=100)
    title_en: str = Field(min_length=1, max_length=100)
    category: str = Field(pattern=r"^(subject|lab)$")
    icon: str = Field(default="📘", max_length=12)
    description: str = Field(default="", max_length=500)
    url: str = Field(default="", max_length=2000)
    sort_order: int = Field(default=100, ge=0, le=10000)
    stage: int = Field(default=3, ge=1, le=4)


class TelegramUploadSessionInput(BaseModel):
    item_id: str = Field(min_length=2, max_length=80)
    position: int = Field(ge=1, le=10000)


class SectionLabelsInput(BaseModel):
    subject_ar: str = Field(min_length=1, max_length=100)
    subject_en: str = Field(min_length=1, max_length=100)
    lab_ar: str = Field(min_length=1, max_length=100)
    lab_en: str = Field(min_length=1, max_length=100)


# =========================================================
# MAIN PAGE AND HEALTH
# =========================================================

@app.get("/")
def index():
    index_path = STATIC_DIR / "index.html"

    if not index_path.is_file():
        raise HTTPException(
            500,
            "ملف الواجهة static/index.html غير موجود."
        )

    return FileResponse(index_path)


@app.get("/health")
def health():
    return {
        "ok": True,
        "app": "UASE Aviation Command Center",
        "version": "1.2.0"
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
            ORDER BY stage, category, sort_order, title_ar
        """).fetchall()

        labels = get_section_labels(con)

    return {
        "user": {
            "id": user["id"],
            "first_name": user.get("first_name", ""),
            "username": user.get("username", "")
        },
        "is_admin": int(user["id"]) in ADMIN_IDS,
        "items": [dict(row) for row in rows],
        "labels": labels
    }


# =========================================================
# SECTION LABEL MANAGEMENT
# =========================================================

@app.get("/api/admin/labels")
def get_admin_labels(
    authorization: str | None = Header(default=None)
):
    user = get_user(authorization)
    require_admin(user)

    with db() as con:
        labels = get_section_labels(con)

    return {"ok": True, "labels": labels}


@app.put("/api/admin/labels")
def update_admin_labels(
    payload: SectionLabelsInput,
    authorization: str | None = Header(default=None)
):
    user = get_user(authorization)
    require_admin(user)

    labels = {
        "subject_ar": payload.subject_ar.strip(),
        "subject_en": payload.subject_en.strip(),
        "lab_ar": payload.lab_ar.strip(),
        "lab_en": payload.lab_en.strip()
    }

    if any(not value for value in labels.values()):
        raise HTTPException(
            422,
            "يجب إدخال أسماء جميع الأقسام."
        )

    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        save_section_labels(con, labels)

    return {
        "ok": True,
        "labels": labels
    }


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

    with db() as con:
        con.execute("BEGIN IMMEDIATE")

        exists = con.execute(
            "SELECT id FROM items WHERE id=?",
            (payload.id,)
        ).fetchone()

        if exists:
            raise HTTPException(
                409,
                "معرّف هذا العنصر مستخدم مسبقاً."
            )

        ensure_unique_item_title(
            con,
            payload.title_ar,
            payload.category,
            payload.stage
        )

        con.execute("""
            INSERT INTO items
            (id,title_ar,title_en,category,icon,description,url,
             sort_order,stage,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)
        """, (
            payload.id,
            payload.title_ar.strip(),
            payload.title_en,
            payload.category,
            payload.icon,
            payload.description,
            payload.url,
            payload.sort_order,
            payload.stage,
            int(time.time())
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
        con.execute("BEGIN IMMEDIATE")

        exists = con.execute(
            "SELECT id FROM items WHERE id=?",
            (item_id,)
        ).fetchone()

        if not exists:
            raise HTTPException(404, "العنصر غير موجود.")

        ensure_unique_item_title(
            con,
            payload.title_ar,
            payload.category,
            payload.stage,
            exclude_id=item_id
        )

        con.execute("""
            UPDATE items
            SET title_ar=?,title_en=?,category=?,icon=?,
                description=?,url=?,sort_order=?,stage=?,updated_at=?
            WHERE id=?
        """, (
            payload.title_ar.strip(),
            payload.title_en,
            payload.category,
            payload.icon,
            payload.description,
            payload.url,
            payload.sort_order,
            payload.stage,
            int(time.time()),
            item_id
        ))

    return {"ok": True}


@app.delete("/api/items/{item_id}")
def delete_item(
    item_id: str,
    confirm_files: bool = Query(default=False),
    authorization: str | None = Header(default=None)
):
    user = get_user(authorization)
    require_admin(user)

    with db() as con:
        con.execute("BEGIN IMMEDIATE")

        item = con.execute(
            "SELECT id,title_ar FROM items WHERE id=?",
            (item_id,)
        ).fetchone()

        if not item:
            raise HTTPException(404, "العنصر غير موجود.")

        rows = con.execute(
            "SELECT stored_name FROM item_files WHERE item_id=?",
            (item_id,)
        ).fetchall()

        file_count = len(rows)

        if file_count > 0 and not confirm_files:
            raise HTTPException(
                409,
                f"هذا العنصر يحتوي على {file_count} ملفاً. أكد الحذف من الواجهة لحذف العنصر وملفاته نهائياً."
            )

        con.execute(
            "DELETE FROM item_files WHERE item_id=?",
            (item_id,)
        )

        con.execute(
            "DELETE FROM items WHERE id=?",
            (item_id,)
        )

        con.execute(
            "DELETE FROM telegram_upload_sessions WHERE item_id=?",
            (item_id,)
        )

    for row in rows:
        try:
            (UPLOAD_DIR / row["stored_name"]).unlink(
                missing_ok=True
            )
        except OSError:
            pass

    return {
        "ok": True,
        "deleted_files": file_count
    }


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
        "preview_url": f"/api/files/{row['id']}/preview"
    }


def allowed_file_extension(filename):
    suffix = Path(filename).suffix.lower()

    allowed = {
        ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif",
        ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx",
        ".txt", ".zip", ".mp4"
    }

    if suffix not in allowed:
        raise HTTPException(
            415,
            "نوع الملف غير مدعوم."
        )

    return suffix


async def save_upload(upload: UploadFile, original_name: str):
    suffix = allowed_file_extension(original_name)
    stored_name = f"{uuid.uuid4().hex}{suffix}"
    destination = UPLOAD_DIR / stored_name
    total = 0

    try:
        with destination.open("wb") as out:
            while True:
                chunk = await upload.read(1024 * 1024)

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
        await upload.close()

    if total == 0:
        destination.unlink(missing_ok=True)
        raise HTTPException(400, "الملف فارغ.")

    return stored_name, total, suffix


def insert_file_at_position(
    con,
    item_id,
    file_id,
    display_name,
    stored_name,
    content_type,
    total,
    position
):
    current = con.execute("""
        SELECT id
        FROM item_files
        WHERE item_id=?
        ORDER BY sort_order ASC, created_at ASC, id ASC
    """, (item_id,)).fetchall()

    insert_at = max(
        1,
        min(
            int(position or len(current) + 1),
            len(current) + 1
        )
    )

    for index, existing in enumerate(current, start=1):
        new_index = index + 1 if index >= insert_at else index

        con.execute(
            "UPDATE item_files SET sort_order=? WHERE id=?",
            (new_index * 10, existing["id"])
        )

    con.execute("""
        INSERT INTO item_files
        (id,item_id,display_name,stored_name,content_type,
         file_size,sort_order,created_at)
        VALUES (?,?,?,?,?,?,?,?,?)
    """, (
        file_id,
        item_id,
        display_name,
        stored_name,
        content_type,
        total,
        insert_at * 10,
        int(time.time())
    ))

    return insert_at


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
            WHERE item_id=?
            ORDER BY sort_order ASC, created_at ASC, id ASC
        """, (item_id,)).fetchall()

    return {
        "files": [file_dict(row) for row in rows]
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
    authorization: str | None = Header(default=None)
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

    original_name = Path(file.filename or "file").name

    stored_name, total, suffix = await save_upload(
        file,
        original_name
    )

    file_id = uuid.uuid4().hex

    clean_name = (
        (display_name or "").strip()
        or Path(original_name).stem
    )[:160]

    content_type = file.content_type or "application/octet-stream"

    try:
        with db() as con:
            con.execute("BEGIN IMMEDIATE")

            exists = con.execute(
                "SELECT id FROM items WHERE id=?",
                (item_id,)
            ).fetchone()

            if not exists:
                raise HTTPException(
                    404,
                    "المادة غير موجودة."
                )

            current_count = con.execute(
                "SELECT COUNT(*) FROM item_files WHERE item_id=?",
                (item_id,)
            ).fetchone()[0]

            insert_at = (
                current_count + 1
                if position is None
                else position
            )

            insert_file_at_position(
                con,
                item_id,
                file_id,
                clean_name,
                stored_name,
                content_type,
                total,
                insert_at
            )

    except Exception:
        (UPLOAD_DIR / stored_name).unlink(missing_ok=True)
        raise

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
    authorization: str | None = Header(default=None)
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

        count = con.execute(
            "SELECT COUNT(*) FROM item_files WHERE item_id=?",
            (payload.item_id,)
        ).fetchone()[0]

        position = min(payload.position, count + 1)

        token = secrets.token_urlsafe(32)
        now = int(time.time())
        expires_at = now + 600

        con.execute("""
            INSERT INTO telegram_upload_sessions
            (token,admin_id,item_id,position,expires_at,used,created_at)
            VALUES (?,?,?,?,?,0,?)
        """, (
            token,
            int(user["id"]),
            payload.item_id,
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
    )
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

    stored_name, total, suffix = await save_upload(
        file,
        original_name
    )

    file_id = uuid.uuid4().hex
    clean_name = Path(original_name).stem[:160]
    content_type = file.content_type or "application/octet-stream"

    try:
        with db() as con:
            con.execute("BEGIN IMMEDIATE")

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

            item = con.execute(
                "SELECT id FROM items WHERE id=?",
                (session["item_id"],)
            ).fetchone()

            if not item:
                raise HTTPException(
                    404,
                    "المادة أو المختبر غير موجود."
                )

            insert_file_at_position(
                con,
                session["item_id"],
                file_id,
                clean_name,
                stored_name,
                content_type,
                total,
                session["position"]
            )

            con.execute(
                "UPDATE telegram_upload_sessions SET used=1 WHERE token=?",
                (token,)
            )

    except Exception:
        (UPLOAD_DIR / stored_name).unlink(missing_ok=True)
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
# REORDER FILE
# =========================================================

@app.patch("/api/files/{file_id}/order")
def reorder_item_file(
    file_id: str,
    payload: dict,
    authorization: str | None = Header(default=None)
):
    user = get_user(authorization)
    require_admin(user)

    try:
        position = int(payload.get("position", 0))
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
        con.execute("BEGIN IMMEDIATE")

        selected = con.execute(
            "SELECT id,item_id FROM item_files WHERE id=?",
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
            WHERE item_id=?
            ORDER BY sort_order,created_at,id
        """, (selected["item_id"],)).fetchall()

        ids = [row["id"] for row in rows]
        ids.remove(file_id)

        target = min(position, len(ids) + 1) - 1
        ids.insert(target, file_id)

        for index, current_id in enumerate(ids, start=1):
            con.execute(
                "UPDATE item_files SET sort_order=? WHERE id=?",
                (index * 10, current_id)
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
    authorization: str | None = Header(default=None)
):
    user = get_user(authorization)
    require_admin(user)

    name = str(payload.get("name", "")).strip()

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
    authorization: str | None = Header(default=None)
):
    user = get_user(authorization)
    require_admin(user)

    with db() as con:
        con.execute("BEGIN IMMEDIATE")

        row = con.execute(
            "SELECT stored_name,item_id FROM item_files WHERE id=?",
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
            WHERE item_id=?
            ORDER BY sort_order,created_at,id
        """, (item_id,)).fetchall()

        for index, current in enumerate(remaining, start=1):
            con.execute(
                "UPDATE item_files SET sort_order=? WHERE id=?",
                (index * 10, current["id"])
            )

    try:
        (UPLOAD_DIR / row["stored_name"]).unlink(
            missing_ok=True
        )
    except OSError:
        pass

    return {"ok": True}


# =========================================================
# DOWNLOAD FILE
# =========================================================

@app.get("/api/files/{file_id}/download")
def download_item_file(
    file_id: str,
    authorization: str | None = Header(default=None),
    auth: str | None = Query(default=None)
):
    verify_file_user(authorization, auth)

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

    download_name = f"{row['display_name']}{path.suffix}"

    return FileResponse(
        path,
        media_type=row["content_type"],
        filename=download_name,
        content_disposition_type="attachment"
    )


# =========================================================
# PREVIEW FILE
# =========================================================

@app.get("/api/files/{file_id}/preview")
def preview_item_file(
    file_id: str,
    authorization: str | None = Header(default=None),
    auth: str | None = Query(default=None)
):
    verify_file_user(authorization, auth)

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
        row["content_type"] or "application/octet-stream"
    ).lower()

    inline = (
        content_type.startswith("image/")
        or content_type == "application/pdf"
        or content_type.startswith("video/")
        or content_type.startswith("audio/")
        or content_type.startswith("text/")
    )

    display_name = f"{row['display_name']}{path.suffix}"

    return FileResponse(
        path,
        media_type=content_type,
        filename=display_name,
        content_disposition_type=(
            "inline" if inline else "attachment"
        )
    )

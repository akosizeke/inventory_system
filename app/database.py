import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from hashlib import pbkdf2_hmac
from pathlib import Path

from .config import DEFAULT_USERS


BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "inventory.sqlite3"


class Database:
    def __init__(self, db_path=DB_PATH):
        self.db_path = Path(db_path)

    @contextmanager
    def connect(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self):
        with self.connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sku TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    industry TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    attributes_json TEXT NOT NULL DEFAULT '{}'
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id INTEGER,
                    item_sku TEXT NOT NULL,
                    change INTEGER NOT NULL,
                    timestamp TEXT NOT NULL,
                    user TEXT NOT NULL,
                    action TEXT NOT NULL,
                    old_quantity INTEGER NOT NULL,
                    new_quantity INTEGER NOT NULL,
                    FOREIGN KEY(item_id) REFERENCES items(id) ON DELETE SET NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    role TEXT NOT NULL,
                    password_hash TEXT,
                    password_salt TEXT
                )
                """
            )
            self._ensure_column(conn, "users", "password_hash", "TEXT")
            self._ensure_column(conn, "users", "password_salt", "TEXT")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS stock_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id INTEGER,
                    item_sku TEXT NOT NULL,
                    requested_quantity INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    requested_by TEXT NOT NULL,
                    approved_by TEXT,
                    released_by TEXT,
                    created_at TEXT NOT NULL,
                    approved_at TEXT,
                    released_at TEXT,
                    note TEXT,
                    FOREIGN KEY(item_id) REFERENCES items(id) ON DELETE SET NULL
                )
                """
            )
            self._seed_users(conn)

    def create_item(self, sku, name, industry, quantity, attributes, user):
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO items (sku, name, industry, quantity, attributes_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (sku, name, industry, quantity, json.dumps(attributes or {})),
            )
            item_id = cursor.lastrowid
            self._insert_transaction(
                conn,
                item_id=item_id,
                sku=sku,
                change=quantity,
                user=user,
                action="ADD",
                old_quantity=0,
                new_quantity=quantity,
            )
            row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            return self._row_to_item(row)

    def update_item(self, old_sku, new_sku, name, industry, quantity, attributes, user):
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM items WHERE sku = ?", (old_sku,)).fetchone()
            if not row:
                return None

            if new_sku != old_sku:
                duplicate = conn.execute(
                    "SELECT id FROM items WHERE sku = ? AND id != ?",
                    (new_sku, row["id"]),
                ).fetchone()
                if duplicate:
                    raise ValueError("SKU already exists.")

            old_quantity = row["quantity"]
            try:
                old_attributes = json.loads(row["attributes_json"] or "{}")
            except json.JSONDecodeError:
                old_attributes = {}
            new_attributes = attributes or {}
            details_changed = (
                new_sku != row["sku"]
                or name != row["name"]
                or industry != row["industry"]
                or new_attributes != old_attributes
            )
            conn.execute(
                """
                UPDATE items
                SET sku = ?, name = ?, industry = ?, quantity = ?, attributes_json = ?
                WHERE id = ?
                """,
                (
                    new_sku,
                    name,
                    industry,
                    quantity,
                    json.dumps(new_attributes),
                    row["id"],
                ),
            )

            if quantity != old_quantity or details_changed:
                self._insert_transaction(
                    conn,
                    item_id=row["id"],
                    sku=new_sku,
                    change=quantity - old_quantity,
                    user=user,
                    action="EDIT",
                    old_quantity=old_quantity,
                    new_quantity=quantity,
                )

            updated = conn.execute("SELECT * FROM items WHERE id = ?", (row["id"],)).fetchone()
            return self._row_to_item(updated)

    def delete_item(self, sku, user):
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM items WHERE sku = ?", (sku,)).fetchone()
            if not row:
                return None

            old_quantity = row["quantity"]
            self._insert_transaction(
                conn,
                item_id=row["id"],
                sku=row["sku"],
                change=-old_quantity,
                user=user,
                action="DELETE",
                old_quantity=old_quantity,
                new_quantity=0,
            )
            conn.execute("DELETE FROM items WHERE id = ?", (row["id"],))
            return self._row_to_item(row)

    def update_quantity(self, sku, new_quantity, user, action):
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM items WHERE sku = ?", (sku,)).fetchone()
            if not row:
                return None

            old_quantity = row["quantity"]
            conn.execute(
                "UPDATE items SET quantity = ? WHERE id = ?",
                (new_quantity, row["id"]),
            )
            self._insert_transaction(
                conn,
                item_id=row["id"],
                sku=row["sku"],
                change=new_quantity - old_quantity,
                user=user,
                action=action,
                old_quantity=old_quantity,
                new_quantity=new_quantity,
            )
            updated = conn.execute("SELECT * FROM items WHERE id = ?", (row["id"],)).fetchone()
            return self._row_to_item(updated)

    def get_item_by_sku(self, sku, include_history=True):
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM items WHERE sku = ?", (sku,)).fetchone()
            if not row:
                return None
            item = self._row_to_item(row)

        if include_history:
            item["stock_history"] = self.list_transactions(item_id=item["id"], newest_first=False)
        return item

    def list_items(self):
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM items ORDER BY sku").fetchall()
            return [self._row_to_item(row) for row in rows]

    def list_transactions(self, item_id=None, newest_first=True):
        order = "DESC" if newest_first else "ASC"
        params = []
        where = ""
        if item_id is not None:
            where = "WHERE t.item_id = ?"
            params.append(item_id)

        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    t.id,
                    t.item_id,
                    COALESCE(i.sku, t.item_sku) AS sku,
                    t.change,
                    t.timestamp,
                    t.user,
                    t.action,
                    t.old_quantity,
                    t.new_quantity
                FROM transactions t
                LEFT JOIN items i ON i.id = t.item_id
                {where}
                ORDER BY t.timestamp {order}, t.id {order}
                """,
                params,
            ).fetchall()
            return [dict(row) for row in rows]

    def get_sales_history(self, item_id):
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT change, timestamp
                FROM transactions
                WHERE item_id = ? AND action = 'SALE' AND change < 0
                ORDER BY timestamp ASC, id ASC
                """,
                (item_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def count_transactions(self):
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS count FROM transactions").fetchone()
            return row["count"]

    def list_users(self):
        with self.connect() as conn:
            rows = conn.execute("SELECT username, role FROM users ORDER BY username").fetchall()
            return [dict(row) for row in rows]

    def get_user(self, username):
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
            return dict(row) if row else None

    def authenticate_user(self, username, password):
        user = self.get_user(username)
        if not user or not user.get("password_hash") or not user.get("password_salt"):
            return None
        password_hash = self._hash_password(password, bytes.fromhex(user["password_salt"]))
        if password_hash != user["password_hash"]:
            return None
        return {"username": user["username"], "role": user["role"]}

    def create_stock_request(self, sku, requested_quantity, requested_by, note=""):
        with self.connect() as conn:
            item = conn.execute("SELECT * FROM items WHERE sku = ?", (sku,)).fetchone()
            if not item:
                return None

            cursor = conn.execute(
                """
                INSERT INTO stock_requests
                    (item_id, item_sku, requested_quantity, status, requested_by, created_at, note)
                VALUES (?, ?, ?, 'PENDING', ?, ?, ?)
                """,
                (
                    item["id"],
                    item["sku"],
                    requested_quantity,
                    requested_by,
                    self._now(),
                    note,
                ),
            )
            row = conn.execute(
                "SELECT * FROM stock_requests WHERE id = ?",
                (cursor.lastrowid,),
            ).fetchone()
            return self._row_to_stock_request(row)

    def approve_stock_request(self, request_id, approved_by):
        with self.connect() as conn:
            request = conn.execute(
                "SELECT * FROM stock_requests WHERE id = ?",
                (request_id,),
            ).fetchone()
            if not request:
                return None
            if request["status"] != "PENDING":
                raise ValueError("Only pending requests can be approved.")

            conn.execute(
                """
                UPDATE stock_requests
                SET status = 'APPROVED', approved_by = ?, approved_at = ?
                WHERE id = ?
                """,
                (approved_by, self._now(), request_id),
            )
            row = conn.execute(
                "SELECT * FROM stock_requests WHERE id = ?",
                (request_id,),
            ).fetchone()
            return self._row_to_stock_request(row)

    def release_stock_request(self, request_id, released_by):
        with self.connect() as conn:
            request = conn.execute(
                "SELECT * FROM stock_requests WHERE id = ?",
                (request_id,),
            ).fetchone()
            if not request:
                return None
            if request["status"] != "APPROVED":
                raise ValueError("Only approved requests can be released.")

            item = conn.execute(
                "SELECT * FROM items WHERE id = ?",
                (request["item_id"],),
            ).fetchone()
            if not item:
                raise ValueError("The requested item no longer exists.")

            old_quantity = item["quantity"]
            new_quantity = old_quantity + request["requested_quantity"]
            conn.execute(
                "UPDATE items SET quantity = ? WHERE id = ?",
                (new_quantity, item["id"]),
            )
            self._insert_transaction(
                conn,
                item_id=item["id"],
                sku=item["sku"],
                change=request["requested_quantity"],
                user=released_by,
                action="RELEASE",
                old_quantity=old_quantity,
                new_quantity=new_quantity,
            )
            conn.execute(
                """
                UPDATE stock_requests
                SET status = 'RELEASED', released_by = ?, released_at = ?
                WHERE id = ?
                """,
                (released_by, self._now(), request_id),
            )
            row = conn.execute(
                "SELECT * FROM stock_requests WHERE id = ?",
                (request_id,),
            ).fetchone()
            return self._row_to_stock_request(row)

    def list_stock_requests(self):
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    sr.id,
                    sr.item_id,
                    COALESCE(i.sku, sr.item_sku) AS sku,
                    COALESCE(i.name, '') AS name,
                    sr.requested_quantity,
                    sr.status,
                    sr.requested_by,
                    sr.approved_by,
                    sr.released_by,
                    sr.created_at,
                    sr.approved_at,
                    sr.released_at,
                    sr.note
                FROM stock_requests sr
                LEFT JOIN items i ON i.id = sr.item_id
                ORDER BY sr.created_at DESC, sr.id DESC
                """
            ).fetchall()
            return [dict(row) for row in rows]

    def fast_moving_items(self, days=30, limit=10):
        cutoff = (datetime.now() - timedelta(days=days)).replace(microsecond=0).isoformat(sep=" ")
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    COALESCE(i.sku, t.item_sku) AS sku,
                    COALESCE(i.name, '') AS name,
                    SUM(ABS(t.change)) AS units_sold,
                    COUNT(*) AS sale_count
                FROM transactions t
                LEFT JOIN items i ON i.id = t.item_id
                WHERE t.action = 'SALE'
                    AND t.change < 0
                    AND t.timestamp >= ?
                GROUP BY COALESCE(i.sku, t.item_sku), COALESCE(i.name, '')
                ORDER BY units_sold DESC, sale_count DESC
                LIMIT ?
                """,
                (cutoff, limit),
            ).fetchall()
            return [dict(row) for row in rows]

    def expiry_report(self, days=30):
        today = datetime.now().date()
        end_date = today + timedelta(days=days)
        rows = []
        for item in self.list_items():
            expiry_value = item["attributes"].get("expiry_date")
            if not expiry_value:
                continue
            try:
                expiry_date = datetime.fromisoformat(expiry_value).date()
            except ValueError:
                continue
            if expiry_date <= end_date:
                row = dict(item)
                row["expiry_date"] = expiry_date.isoformat()
                row["days_until_expiry"] = (expiry_date - today).days
                row["expiry_status"] = "EXPIRED" if expiry_date < today else "EXPIRING_SOON"
                rows.append(row)
        return sorted(rows, key=lambda item: item["days_until_expiry"])

    def _insert_transaction(
        self,
        conn,
        item_id,
        sku,
        change,
        user,
        action,
        old_quantity,
        new_quantity,
    ):
        conn.execute(
            """
            INSERT INTO transactions
                (item_id, item_sku, change, timestamp, user, action, old_quantity, new_quantity)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item_id,
                sku,
                change,
                datetime.now().replace(microsecond=0).isoformat(sep=" "),
                user or "system",
                action,
                old_quantity,
                new_quantity,
            ),
        )

    def _seed_users(self, conn):
        for user in DEFAULT_USERS:
            salt = os.urandom(16)
            password_hash = self._hash_password(user["password"], salt)
            conn.execute(
                """
                INSERT OR IGNORE INTO users (username, role, password_hash, password_salt)
                VALUES (?, ?, ?, ?)
                """,
                (user["username"], user["role"], password_hash, salt.hex()),
            )
            existing = conn.execute(
                "SELECT password_hash FROM users WHERE username = ?",
                (user["username"],),
            ).fetchone()
            if existing and not existing["password_hash"]:
                conn.execute(
                    """
                    UPDATE users
                    SET password_hash = ?, password_salt = ?
                    WHERE username = ?
                    """,
                    (password_hash, salt.hex(), user["username"]),
                )

    def _ensure_column(self, conn, table_name, column_name, column_type):
        columns = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        if column_name not in {column["name"] for column in columns}:
            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}")

    def _hash_password(self, password, salt):
        return pbkdf2_hmac(
            "sha256",
            str(password or "").encode("utf-8"),
            salt,
            120000,
        ).hex()

    def _now(self):
        return datetime.now().replace(microsecond=0).isoformat(sep=" ")

    def _row_to_stock_request(self, row):
        if not row:
            return None
        return dict(row)

    def _row_to_item(self, row):
        if not row:
            return None
        try:
            attributes = json.loads(row["attributes_json"] or "{}")
        except json.JSONDecodeError:
            attributes = {}
        return {
            "id": row["id"],
            "sku": row["sku"],
            "name": row["name"],
            "industry": row["industry"],
            "quantity": row["quantity"],
            "attributes": attributes,
            "stock_history": [],
        }

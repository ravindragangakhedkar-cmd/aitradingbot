import json
from pathlib import Path
import aiosqlite
from app.config import get_settings

async def init_db():
    path = Path(get_settings().database_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(path) as db:
        await db.execute("""CREATE TABLE IF NOT EXISTS order_requests (
            idempotency_key TEXT PRIMARY KEY, status TEXT NOT NULL,
            request_payload TEXT NOT NULL, broker_response TEXT,
            created_at TEXT NOT NULL
        )""")
        await db.execute("""CREATE TABLE IF NOT EXISTS evaluations (
            id TEXT PRIMARY KEY, symbol TEXT NOT NULL, strategy TEXT NOT NULL,
            status TEXT NOT NULL, payload TEXT NOT NULL, updated_at TEXT NOT NULL
        )""")
        await db.commit()

async def save_evaluation(item: dict):
    async with aiosqlite.connect(get_settings().database_path) as db:
        await db.execute(
            "INSERT INTO evaluations(id,symbol,strategy,status,payload,updated_at) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET status=excluded.status,payload=excluded.payload,updated_at=excluded.updated_at",
            (item["id"], item["symbol"], item["strategy"], item["status"],
             json.dumps(item), item["updated_at"]))
        await db.commit()

async def load_evaluation(evaluation_id: str):
    async with aiosqlite.connect(get_settings().database_path) as db:
        cur = await db.execute("SELECT payload FROM evaluations WHERE id=?", (evaluation_id,))
        row = await cur.fetchone()
        return json.loads(row[0]) if row else None

async def get_order_request(key: str):
    async with aiosqlite.connect(get_settings().database_path) as db:
        cur = await db.execute("SELECT status, broker_response FROM order_requests WHERE idempotency_key=?", (key,))
        row = await cur.fetchone()
        return {"status": row[0], "broker_response": json.loads(row[1]) if row[1] else None} if row else None

async def reserve_order_request(key: str, payload: dict):
    async with aiosqlite.connect(get_settings().database_path) as db:
        try:
            await db.execute(
                "INSERT INTO order_requests(idempotency_key,status,request_payload,created_at) VALUES(?,?,?,?)",
                (key, "SUBMITTING", json.dumps(payload), __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()))
            await db.commit()
            return True
        except aiosqlite.IntegrityError:
            return False

async def finish_order_request(key: str, status: str, response: dict | None):
    async with aiosqlite.connect(get_settings().database_path) as db:
        await db.execute("UPDATE order_requests SET status=?, broker_response=? WHERE idempotency_key=?",
                         (status, json.dumps(response) if response is not None else None, key))
        await db.commit()

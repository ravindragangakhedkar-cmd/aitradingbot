import json
from pathlib import Path
import aiosqlite
from app.config import get_settings

async def init_db():
    path = Path(get_settings().database_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(path) as db:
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

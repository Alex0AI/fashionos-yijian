import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError


class WardrobeError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_jpeg(raw: bytes) -> bytes:
    try:
        with Image.open(BytesIO(raw)) as image:
            if image.format not in {"JPEG", "PNG", "WEBP"}:
                raise WardrobeError("invalid_image", "请使用 JPG、PNG 或 WebP 照片。")
            if image.width * image.height > 24_000_000:
                raise WardrobeError("invalid_image", "照片像素过高，请缩小后重试。")
            converted = ImageOps.exif_transpose(image).convert("RGB")
            converted.thumbnail((960, 960))
            result = BytesIO()
            converted.save(result, "JPEG", quality=89, optimize=True)
            return result.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise WardrobeError("invalid_image", "读取照片失败，请换一张 JPG、PNG 或 WebP 照片。") from exc


class Wardrobe:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.images_dir = data_dir / "images"
        self.images_dir.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS images(
                    id TEXT PRIMARY KEY, created REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS garments(
                    id TEXT PRIMARY KEY, name TEXT NOT NULL,
                    category TEXT NOT NULL, color TEXT NOT NULL, pattern TEXT NOT NULL,
                    material TEXT NOT NULL DEFAULT '', season TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL, image_id TEXT NOT NULL REFERENCES images(id),
                    tags TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS garments_available ON garments(status, category);
                CREATE TABLE IF NOT EXISTS looks(
                    id TEXT PRIMARY KEY, turn_id TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
                    planned_date TEXT, summary TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS look_items(
                    look_id TEXT NOT NULL REFERENCES looks(id) ON DELETE CASCADE,
                    garment_id TEXT NOT NULL REFERENCES garments(id), position INTEGER NOT NULL,
                    PRIMARY KEY (look_id, garment_id)
                );
            """)
        self.discard_expired_images()

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.data_dir / "wardrobe.sqlite3", timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def new_image(self, raw: bytes) -> dict:
        image = normalize_jpeg(raw)
        image_id = uuid4().hex
        path = self.images_dir / f"{image_id}.jpg"
        try:
            with self.connect() as connection:
                connection.execute("INSERT INTO images VALUES (?, ?)", (image_id, time.time()))
                path.write_bytes(image)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return {"image_id": image_id, "image_url": self.image_url(image_id)}

    @staticmethod
    def image_url(image_id: str) -> str:
        return f"/api/images/{image_id}"

    def image_path(self, image_id: str) -> Path:
        with self.connect() as connection:
            exists = connection.execute("SELECT 1 FROM images WHERE id=?", (image_id,)).fetchone()
        path = self.images_dir / f"{image_id}.jpg"
        if not exists or not path.is_file():
            raise WardrobeError("image_missing", "这张照片已失效，请重新拍照或上传。")
        return path

    def discard_expired_images(self) -> None:
        with self.connect() as connection:
            rows = connection.execute("""
                DELETE FROM images WHERE created < ? AND id NOT IN (SELECT image_id FROM garments)
                RETURNING id
            """, (time.time() - 86400,)).fetchall()
        for row in rows:
            (self.images_dir / f"{row['id']}.jpg").unlink(missing_ok=True)

    def _garment(self, row: sqlite3.Row) -> dict:
        garment = dict(row)
        garment["tags"] = json.loads(garment["tags"])
        garment["image_url"] = self.image_url(garment["image_id"])
        return garment

    def garment(self, garment_id: str) -> dict:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM garments WHERE id=?", (garment_id,)).fetchone()
        if row is None:
            raise WardrobeError("garment_missing", "衣橱里找不到这件衣物。")
        return self._garment(row)

    def garments(self, available_only: bool = False) -> list[dict]:
        with self.connect() as connection:
            rows = connection.execute("""
                SELECT * FROM garments WHERE (?=0 OR status='available') ORDER BY created_at DESC, id
            """, (available_only,)).fetchall()
        return [self._garment(row) for row in rows]

    def save_garment(self, values: dict, garment_id: str | None = None) -> dict:
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if garment_id:
                existing = connection.execute("SELECT * FROM garments WHERE id=?", (garment_id,)).fetchone()
                if existing is None:
                    raise WardrobeError("garment_missing", "衣橱里找不到这件衣物。")
                record = self._garment(existing)
            else:
                record = {"id": uuid4().hex, "created_at": utc_now()}
            record.update(values)
            image_id = record.get("image_id")
            if not image_id:
                raise WardrobeError("photo_required", "先拍摄或上传这件衣物的照片。")
            known_image = connection.execute("SELECT 1 FROM images WHERE id=?", (image_id,)).fetchone()
            if not known_image or not (self.images_dir / f"{image_id}.jpg").is_file():
                raise WardrobeError("image_missing", "这张照片已失效，请重新拍照或上传。")
            record["tags"] = json.dumps(record["tags"], ensure_ascii=False)
            row = connection.execute("""
                INSERT INTO garments(id, name, category, color, pattern, material, season, status,
                                     image_id, tags, created_at)
                VALUES(:id, :name, :category, :color, :pattern, :material, :season, :status,
                       :image_id, :tags, :created_at)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name, category=excluded.category,
                  color=excluded.color, pattern=excluded.pattern, material=excluded.material,
                  season=excluded.season, status=excluded.status, image_id=excluded.image_id,
                  tags=excluded.tags
                RETURNING *
            """, record).fetchone()
            return self._garment(row)

    def _look(self, connection, row) -> dict:
        look = dict(row)
        look["items"] = [self._garment(item) for item in connection.execute("""
            SELECT garments.* FROM look_items JOIN garments ON garments.id=look_items.garment_id
            WHERE look_id=? ORDER BY position
        """, (row["id"],))]
        return look

    def looks(self) -> list[dict]:
        with self.connect() as connection:
            return [self._look(connection, row) for row in connection.execute("""
                SELECT * FROM looks ORDER BY planned_date IS NULL, planned_date, created_at DESC
            """)]

    def save_look(self, turn_id: str, title: str, planned_date: str | None,
                  summary: str, garment_ids: list[str]) -> dict:
        with self.connect() as connection:
            row = connection.execute("""
                INSERT INTO looks VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(turn_id) DO UPDATE SET title=excluded.title,
                    planned_date=excluded.planned_date
                RETURNING *
            """, (uuid4().hex, turn_id, title, planned_date, summary, utc_now())).fetchone()
            connection.executemany("INSERT OR IGNORE INTO look_items VALUES (?, ?, ?)", [
                (row["id"], garment_id, index) for index, garment_id in enumerate(dict.fromkeys(garment_ids))
            ])
            return self._look(connection, row)

    def remove_look(self, look_id: str) -> None:
        with self.connect() as connection:
            if connection.execute("DELETE FROM looks WHERE id=?", (look_id,)).rowcount == 0:
                raise WardrobeError("look_missing", "这套搭配已移除。")

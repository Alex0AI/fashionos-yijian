import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, File, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints

from .device import Device, DeviceError
from .turns import Turns
from .wardrobe import Wardrobe, WardrobeError


ROOT = Path(__file__).resolve().parent.parent
MAX_UPLOAD = 12 * 1024 * 1024
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Category = Literal["outerwear", "top", "bottom", "dress", "shoes", "accessory", "other"]
ItemStatus = Literal["available", "laundry", "archived"]


class GarmentInput(BaseModel):
    name: ShortText
    category: Category
    color: ShortText
    pattern: ShortText = "未知"
    material: str = Field(default="", max_length=60)
    season: str = Field(default="", max_length=40)
    status: ItemStatus = "available"
    image_id: str | None = Field(default=None, max_length=40)
    tags: list[ShortText] = Field(default_factory=list, max_length=12)


class GarmentPatch(BaseModel):
    name: ShortText | None = None
    category: Category | None = None
    color: ShortText | None = None
    pattern: ShortText | None = None
    material: str | None = Field(default=None, max_length=60)
    season: str | None = Field(default=None, max_length=40)
    status: ItemStatus | None = None
    image_id: str | None = Field(default=None, max_length=40)
    tags: list[ShortText] | None = Field(default=None, max_length=12)


class TurnInput(BaseModel):
    source: Literal["board", "text"]
    text: str = Field(default="", max_length=500)
    use_camera: bool = True
    garment_id: str | None = Field(default=None, max_length=40)
    image_id: str | None = Field(default=None, max_length=40)
    context_turn_id: str | None = Field(default=None, max_length=40)


class LookInput(BaseModel):
    turn_id: str = Field(max_length=40)
    title: ShortText | None = None
    planned_date: date | None = None


def create_app(*, data_dir: Path | None = None, dist_dir: Path | None = None, device=None, dialogue=None) -> FastAPI:
    data_dir = data_dir or Path(os.environ.get("YIJIAN_DATA_DIR", ROOT / "data"))
    dist_dir = (dist_dir or Path(os.environ.get("YIJIAN_WEB_DIST", ROOT / "web" / "dist"))).resolve()
    wardrobe = Wardrobe(data_dir)
    device = device if device is not None else Device()
    turns = Turns(device, wardrobe, dialogue,
                  board_playback=os.environ.get("YIJIAN_AUDIO_OUTPUT", "board").lower() != "browser")

    @asynccontextmanager
    async def lifespan(_):
        try:
            device.configure_wake(turns.on_wake)
        except DeviceError:
            logging.getLogger(__name__).exception("Could not configure wake detector")
        try:
            yield
        finally:
            await asyncio.to_thread(turns.close)

    service = FastAPI(title="衣见", version="0.1.0", lifespan=lifespan)

    @service.exception_handler(WardrobeError)
    @service.exception_handler(DeviceError)
    async def resource_error(request, exc):
        if exc.code.endswith("_missing"):
            status = 404
        elif exc.code.endswith("_busy"):
            status = 409
        elif isinstance(exc, DeviceError):
            status = 503
        else:
            status = 422
        return JSONResponse({"detail": {"code": exc.code, "message": exc.message}}, status_code=status)

    @service.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse({"detail": {"code": "invalid_request", "message": "请检查提交内容后再试。"}}, status_code=422)

    @service.get("/api/status")
    def status():
        state = turns.state()
        return {"board": {**device.status(), "dialogue": turns.dialogue.status()},
                "active_turn_id": state["active_turn"]["id"] if state["active_turn"] else None}

    @service.get("/api/events")
    async def events(request: Request):
        async def stream():
            listener = turns.subscribe()
            try:
                while not await request.is_disconnected():
                    try:
                        payload = await asyncio.wait_for(listener[1].get(), 15)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                    else:
                        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            finally:
                turns.unsubscribe(listener)
        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @service.get("/api/camera/preview")
    def preview():
        return Response(device.snapshot(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @service.post("/api/captures", status_code=201)
    def capture():
        return wardrobe.new_image(device.snapshot())

    @service.post("/api/images", status_code=201)
    def upload(file: Annotated[UploadFile, File()]):
        raw = file.file.read(MAX_UPLOAD + 1)
        if len(raw) > MAX_UPLOAD:
            return JSONResponse({"detail": {"code": "image_too_large", "message": "照片要小于 12 MB。"}}, status_code=413)
        return wardrobe.new_image(raw)

    @service.get("/api/images/{image_id}")
    def image(image_id: str):
        return FileResponse(wardrobe.image_path(image_id), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

    @service.post("/api/images/{image_id}/analyze")
    def analyze(image_id: str):
        attributes, metrics = turns.analyze(wardrobe.image_path(image_id).read_bytes())
        return {"attributes": attributes, "metrics": metrics}

    @service.get("/api/garments")
    def garments():
        return {"items": wardrobe.garments()}

    @service.post("/api/garments", status_code=201)
    def create_garment(item: GarmentInput):
        return wardrobe.save_garment(item.model_dump())

    @service.patch("/api/garments/{garment_id}")
    def edit_garment(garment_id: str, item: GarmentPatch):
        return wardrobe.save_garment(item.model_dump(exclude_unset=True, exclude_none=True), garment_id)

    @service.post("/api/turns", status_code=202)
    def start_turn(item: TurnInput):
        text = item.text.strip()
        if item.source == "text" and not text:
            raise WardrobeError("question_required", "先输入一个问题。")
        return turns.begin(source=item.source, text=text, use_camera=item.use_camera,
                           garment_id=item.garment_id, image_id=item.image_id,
                           context_turn_id=item.context_turn_id)

    @service.get("/api/turns/{turn_id}")
    def turn(turn_id: str):
        return turns.get(turn_id)

    @service.get("/api/turns/{turn_id}/audio")
    def turn_audio(turn_id: str):
        return Response(turns.get_audio(turn_id), media_type="audio/wav", headers={"Cache-Control": "no-store"})

    @service.post("/api/turns/{turn_id}/finish")
    def finish_turn(turn_id: str):
        return turns.finish(turn_id)

    @service.post("/api/turns/{turn_id}/cancel")
    def cancel_turn(turn_id: str):
        return turns.cancel(turn_id)

    @service.post("/api/turns/{turn_id}/replay")
    def replay_turn(turn_id: str):
        return turns.replay(turn_id)

    @service.get("/api/looks")
    def looks():
        return {"items": wardrobe.looks()}

    @service.post("/api/looks", status_code=201)
    def save_look(item: LookInput):
        record = turns.get(item.turn_id)
        result = record["recommendation"]
        if record["stage"] != "done" or not result or not result["can_save"]:
            raise WardrobeError("look_unavailable", "请先完成本轮并确认真实衣物，再保存搭配。")
        return wardrobe.save_look(item.turn_id, item.title or result["occasion"],
                                  item.planned_date.isoformat() if item.planned_date else None,
                                  result["summary"], [garment["id"] for garment in result["items"]])

    @service.delete("/api/looks/{look_id}", status_code=204)
    def remove_look(look_id: str):
        wardrobe.remove_look(look_id)
        return Response(status_code=204)

    if (dist_dir / "assets").is_dir():
        service.mount("/assets", StaticFiles(directory=dist_dir / "assets"), name="assets")

    @service.get("/")
    @service.get("/wardrobe")
    @service.get("/looks")
    def frontend():
        index = dist_dir / "index.html"
        if not index.is_file():
            return JSONResponse({"detail": {"code": "web_not_built", "message": "衣见网页尚未构建。"}}, status_code=503)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return service


app = create_app()

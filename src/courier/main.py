from fastapi import FastAPI
from courier.ids import uuid7

from courier.api.events import router as events_router

app = FastAPI(title="Courier", version="0.1.0")
app.include_router(events_router)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    req_id = str(uuid7())
    return {"status": "ok", "request_id": req_id}

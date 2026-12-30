import asyncio
import json
import logging
import os
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

# ---------- 로그 설정 ----------
os.umask(0o077)  # 앞으로 만드는 파일은 서비스 실행 사용자만 읽고 쓸 수 있음
LOG_DIR = Path("/var/log/fastapi")
KST = timezone(timedelta(hours=9))

file_handler = RotatingFileHandler(
    LOG_DIR / "app.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
)
file_handler.setLevel(logging.WARNING)  # 파일에는 에러(400 이상)만 남긴다
journal_handler = logging.StreamHandler()  # 성공한 요청까지 모두 journalctl에서 보임

logger = logging.getLogger("jaecheol")
logger.setLevel(logging.INFO)
logger.propagate = False
logger.addHandler(file_handler)
logger.addHandler(journal_handler)

# uvicorn 기본 요청 로그는 주소의 ? 뒤(토큰이 들어갈 수 있음)까지 남기므로 끈다
logging.getLogger("uvicorn.access").disabled = True


def log_path(request: Request) -> str:
    """/items/999 대신 /items/{item_id}처럼 등록된 주소 모양을 돌려준다"""
    route = request.scope.get("route")
    if route is not None:
        return route.path
    return quote(request.scope["path"])[:200]


def write_log(request: Request, status: int, elapsed_ms: float):
    """요청 1건을 JSON 한 줄로 남긴다. ? 뒤의 값, 헤더, 요청 본문은 남기지 않는다"""
    if status >= 500:
        level = logging.ERROR
    elif status >= 400:
        level = logging.WARNING
    else:
        level = logging.INFO
    entry = {
        "time": datetime.now(KST).isoformat(timespec="milliseconds"),
        "level": logging.getLevelName(level),
        "trace_id": request.state.trace_id,
        "method": request.method,
        "path": log_path(request),
        "status": status,
        "code": None,
        "error_type": None,
        "detail": None,
        "duration_ms": round(elapsed_ms, 1),
    }
    entry.update(getattr(request.state, "error", {}))  # 에러면 code, detail 등을 채운다
    logger.log(level, json.dumps(entry, ensure_ascii=False))


# ---------- 에러 처리 ----------
class AppError(Exception):
    """우리가 미리 예상한 에러. message에는 사용자가 입력한 값을 넣지 않는다"""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


HTTP_ERRORS = {
    404: ("NOT_FOUND", "주소를 찾을 수 없습니다"),
    405: ("METHOD_NOT_ALLOWED", "허용되지 않은 메서드입니다"),
    500: ("INTERNAL", "일시적인 오류입니다"),
    504: ("UPSTREAM_TIMEOUT", "응답 시간이 초과되었습니다"),
}


def fail(request, exc, status, code, message, detail=None, headers=None):
    """로그에 남길 내용을 적어 두고, 통일된 에러 응답을 만든다"""
    error = {
        "code": code,
        "error_type": type(exc).__name__,
        "detail": message if detail is None else detail,
    }
    if status == 500:
        error["traceback"] = "".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        )
    request.state.error = error
    return JSONResponse(
        status_code=status,
        content={"code": code, "message": message, "trace_id": request.state.trace_id},
        headers=headers,
    )


app = FastAPI(title="jaecheol-server")


@app.exception_handler(AppError)
async def handle_app_error(request: Request, exc: AppError):
    return fail(request, exc, exc.status_code, exc.code, exc.message)


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, exc: RequestValidationError):
    # 입력값(input)은 빼고 항목 이름과 오류 종류만 남긴다
    detail = []
    for e in exc.errors():
        loc = list(e["loc"])
        if e["type"] == "extra_forbidden":
            loc[-1] = "(알 수 없는 필드)"  # 사용자가 쓴 이름이므로 로그에 남기지 않는다
        detail.append({"field": ".".join(str(part) for part in loc), "type": e["type"]})
    return fail(
        request, exc, 422, "VALIDATION_ERROR", "입력값이 올바르지 않습니다", detail
    )


@app.exception_handler(HTTPException)
async def handle_http_error(request: Request, exc: HTTPException):
    code, message = HTTP_ERRORS.get(
        exc.status_code, ("HTTP_ERROR", "요청을 처리할 수 없습니다")
    )
    return fail(request, exc, exc.status_code, code, message, headers=exc.headers)


@app.exception_handler(asyncio.TimeoutError)
@app.exception_handler(TimeoutError)
async def handle_timeout(request: Request, exc: Exception):
    return fail(request, exc, 504, *HTTP_ERRORS[504])


def handle_unexpected_error(request: Request, exc: Exception):
    # 진짜 원인(str(exc))은 로그에만 남기고 응답에는 넣지 않는다
    return fail(request, exc, 500, *HTTP_ERRORS[500], detail=str(exc))


@app.middleware("http")
async def trace_and_log(request: Request, call_next):
    request.state.trace_id = uuid.uuid4().hex
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:  # 위의 핸들러들이 처리하지 못한 에러
        response = handle_unexpected_error(request, exc)
    response.headers["X-Trace-Id"] = request.state.trace_id
    write_log(request, response.status_code, (time.perf_counter() - start) * 1000)
    return response


# ---------- API ----------
ITEMS = [
    {"id": 1, "name": "감귤"},
    {"id": 2, "name": "당근"},
    {"id": 3, "name": "양배추"},
]


@app.get("/")
def root():
    return {"message": "Hello from hook"}


@app.get("/items")
def list_items(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
):
    start = (page - 1) * size
    return {
        "items": ITEMS[start:start + size],
        "page": page,
        "size": size,
        "total": len(ITEMS),
    }


@app.get("/items/{item_id}")
def get_item(item_id: int):
    for item in ITEMS:
        if item["id"] == item_id:
            return item
    raise AppError(404, "ITEM_NOT_FOUND", "품목을 찾을 수 없습니다")


class AlertCreate(BaseModel):
    """알림 등록 요청. 여기에 없는 필드를 보내면 거절한다"""

    model_config = ConfigDict(extra="forbid")

    item_id: int = Field(strict=True)  # strict: "1" 같은 문자열은 거절
    target_price: int = Field(strict=True, ge=1, le=10_000_000)  # 1kg당 가격(원)
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AlertOut(BaseModel):
    """알림 등록 응답. 이메일은 개인정보라서 넣지 않는다"""

    id: int
    item_id: int
    item_name: str
    target_price: int
    created_at: str


ALERTS = []  # 메모리에만 저장하므로 서버를 다시 시작하면 사라진다
alerts_lock = threading.Lock()  # 동시에 온 같은 요청이 둘 다 저장되는 것을 막는다


@app.post("/alerts", status_code=201, response_model=AlertOut)
def create_alert(body: AlertCreate):
    item = get_item(body.item_id)  # 없는 품목이면 404 ITEM_NOT_FOUND
    key = (body.email.lower(), body.item_id, body.target_price)
    with alerts_lock:
        if any(saved["key"] == key for saved in ALERTS):
            raise AppError(409, "ALERT_ALREADY_EXISTS", "이미 등록된 알림입니다")
        alert = AlertOut(
            id=len(ALERTS) + 1,
            item_id=item["id"],
            item_name=item["name"],
            target_price=body.target_price,
            created_at=datetime.now(KST).isoformat(timespec="milliseconds"),
        )
        ALERTS.append({"key": key, "email": body.email, "alert": alert})
    return alert


@app.get("/debug/error")
def debug_error():
    return 1 / 0


@app.get("/debug/key")
def debug_key():
    return {"name": "감귤"}["price"]


@app.get("/debug/type")
def debug_type():
    return "1" + 1


@app.get("/debug/timeout")
def debug_timeout():
    raise TimeoutError("연습용 시간 초과")

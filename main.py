import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import time
import traceback
import uuid
from datetime import date, datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Annotated, List, Literal, Optional
from urllib.parse import quote

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator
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


# ---------- 제주 전력시장 신호판 API (스펙: docs/power_api_spec.md) ----------
class PowerAlertCreate(BaseModel):
    """전력 부족 경보 등록 요청"""

    model_config = ConfigDict(extra="forbid")

    reserve_rate: int = Field(strict=True, ge=1, le=50)  # 예비율(%)
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=64, repr=False)  # 해지할 때 본인 확인용


class PowerAlertOut(BaseModel):
    """전력 부족 경보 등록 응답. 이메일과 비밀번호는 넣지 않는다"""

    id: int
    reserve_rate: int
    created_at: str


POWER_ALERTS = []  # 메모리에만 저장하므로 서버를 다시 시작하면 사라진다
power_alerts_lock = threading.Lock()
PBKDF2_ITERATIONS = 600_000


@app.post("/power/alerts", status_code=201, response_model=PowerAlertOut)
def create_power_alert(body: PowerAlertCreate):
    # 비밀번호 원문은 저장하지 않는다. 오래 걸리는 해시 계산은 lock 밖에서 한다
    salt = os.urandom(16)
    password_hash = hashlib.pbkdf2_hmac(
        "sha256", body.password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )
    key = (body.email.lower(), body.reserve_rate)
    with power_alerts_lock:
        if any(saved["key"] == key for saved in POWER_ALERTS):
            raise AppError(409, "POWER_ALERT_ALREADY_EXISTS", "이미 등록된 경보입니다")
        alert = PowerAlertOut(
            id=len(POWER_ALERTS) + 1,
            reserve_rate=body.reserve_rate,
            created_at=datetime.now(KST).isoformat(timespec="milliseconds"),
        )
        POWER_ALERTS.append(
            {
                "key": key,
                "email": body.email,
                "salt": salt,
                "password_hash": password_hash,
                "alert": alert,
            }
        )
    return alert


# 아래 충전소는 모두 가상으로 만든 더미 데이터이다. power_kw는 출력(kW), price_per_kwh는 1kWh당 가격(원)
STATIONS = [
    {"id": 1, "name": "가상 충전소 1", "region": "north", "speed": "fast", "power_kw": 100, "price_per_kwh": 347},
    {"id": 2, "name": "가상 충전소 2", "region": "north", "speed": "slow", "power_kw": 7, "price_per_kwh": 290},
    {"id": 3, "name": "가상 충전소 3", "region": "east", "speed": "fast", "power_kw": 50, "price_per_kwh": 324},
    {"id": 4, "name": "가상 충전소 4", "region": "east", "speed": "slow", "power_kw": 7, "price_per_kwh": 290},
    {"id": 5, "name": "가상 충전소 5", "region": "west", "speed": "fast", "power_kw": 200, "price_per_kwh": 360},
    {"id": 6, "name": "가상 충전소 6", "region": "west", "speed": "fast", "power_kw": 100, "price_per_kwh": 347},
    {"id": 7, "name": "가상 충전소 7", "region": "south", "speed": "fast", "power_kw": 50, "price_per_kwh": 324},
    {"id": 8, "name": "가상 충전소 8", "region": "south", "speed": "slow", "power_kw": 11, "price_per_kwh": 300},
]

Region = Literal["north", "east", "west", "south"]
Speed = Literal["fast", "slow"]


class StationQuery(BaseModel):
    """충전소 찾기 요청. 주소의 ? 뒤에 적는 값"""

    model_config = ConfigDict(extra="forbid")

    region: Optional[Region] = None
    speed: Optional[Speed] = None
    sort: Literal["name_asc", "price_asc", "power_desc"] = "name_asc"
    limit: int = Field(default=20, ge=1, le=20)  # 주소에서는 문자열로 오므로 strict를 쓰지 않는다


class StationItem(BaseModel):
    id: int
    name: str
    region: Region
    speed: Speed
    power_kw: int
    price_per_kwh: int


class StationListOut(BaseModel):
    """충전소 찾기 응답"""

    items: List[StationItem]


# 정렬 기준 값이 같으면 id가 작은 충전소가 먼저 온다
STATION_SORT_KEYS = {
    "name_asc": lambda station: (station["name"], station["id"]),
    "price_asc": lambda station: (station["price_per_kwh"], station["id"]),
    "power_desc": lambda station: (-station["power_kw"], station["id"]),
}


@app.get("/charging/stations", response_model=StationListOut)
def list_stations(query: Annotated[StationQuery, Query()]):
    items = [
        station
        for station in STATIONS
        if (query.region is None or station["region"] == query.region)
        and (query.speed is None or station["speed"] == query.speed)
    ]
    items.sort(key=STATION_SORT_KEYS[query.sort])
    return {"items": items[:query.limit]}


def check_date_format(value):
    """YYYY-MM-DD 문자열만 통과시킨다 (기본 설정은 숫자도 날짜로 바꾼다)"""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("날짜 형식이 올바르지 않습니다")
    return value


class ReservationCreate(BaseModel):
    """충전 시간 예약 요청"""

    model_config = ConfigDict(extra="forbid")

    station_id: int = Field(strict=True, ge=1)
    reserve_date: Annotated[date, BeforeValidator(check_date_format)]
    start_hour: int = Field(strict=True, ge=0, le=23)
    hours: int = Field(strict=True, ge=1, le=4)
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

    @model_validator(mode="after")
    def check_time(self):
        now = datetime.now(KST)
        if self.reserve_date < now.date():
            raise ValueError("지난 날짜는 예약할 수 없습니다")
        # 오늘은 지금보다 늦은 시각만 된다. 예: 16시 10분이면 17시부터
        if self.reserve_date == now.date() and self.start_hour <= now.hour:
            raise ValueError("이미 지난 시각은 예약할 수 없습니다")
        if self.start_hour + self.hours > 24:
            raise ValueError("끝나는 시각이 24시를 넘을 수 없습니다")
        return self


class ReservationOut(BaseModel):
    """충전 시간 예약 응답. 이메일은 개인정보라서 넣지 않는다"""

    id: int
    station_id: int
    station_name: str
    reserve_date: date
    start_hour: int
    end_hour: int
    created_at: str


RESERVATIONS = []  # 메모리에만 저장하므로 서버를 다시 시작하면 사라진다
reservations_lock = threading.Lock()


def get_station(station_id: int) -> dict:
    for station in STATIONS:
        if station["id"] == station_id:
            return station
    raise AppError(404, "STATION_NOT_FOUND", "충전소를 찾을 수 없습니다")


@app.post("/charging/reservations", status_code=201, response_model=ReservationOut)
def create_reservation(body: ReservationCreate):
    station = get_station(body.station_id)
    end_hour = body.start_hour + body.hours
    with reservations_lock:
        for saved in RESERVATIONS:
            other = saved["reservation"]
            # 충전소마다 충전기는 1대. 앞 예약이 끝나는 시각에 바로 시작하는 것은 된다
            if (
                other.station_id == body.station_id
                and other.reserve_date == body.reserve_date
                and body.start_hour < other.end_hour
                and other.start_hour < end_hour
            ):
                raise AppError(409, "RESERVATION_CONFLICT", "이미 예약된 시간입니다")
        reservation = ReservationOut(
            id=len(RESERVATIONS) + 1,
            station_id=station["id"],
            station_name=station["name"],
            reserve_date=body.reserve_date,
            start_hour=body.start_hour,
            end_hour=end_hour,
            created_at=datetime.now(KST).isoformat(timespec="milliseconds"),
        )
        RESERVATIONS.append({"email": body.email, "reservation": reservation})
    return reservation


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

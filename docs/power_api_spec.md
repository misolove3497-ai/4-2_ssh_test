# 제주 전력시장 신호판 API 스펙

> **충전소 데이터는 모두 가상으로 만든 더미 데이터이다.** 실제 충전소, 요금과 관계없다.

> **3줄 요약**
> 1. 전력 부족 경보를 등록하고, 전기차 충전소를 찾고, 충전 시간을 예약하는 API 3개이다.
> 2. 값이 잘못되면 `422`, 없는 충전소면 `404`, 이미 등록한 경보거나 예약 시간이 겹치면 `409`가 같은 모양의 에러로 돌아온다.
> 3. 로그인 전에는 `test@example.com`, `fake-pass-1234` 같은 가짜 이메일과 비밀번호만 쓴다.

수요 조회(`GET /power/demand`)와 수요 예측(`POST /power/forecasts`)은 실제 1차 프로젝트에 이미 있어서 이 스펙에서 뺐다.

## 1. API 목록

| 메서드·URI | 요청 규칙 | 인증 | 권한 | 성공 응답 | 에러 |
|---|---|---|---|---|---|
| `POST /power/alerts`<br>전력 부족 경보 등록 | `reserve_rate` 필수: 정수 1\~50(%)<br>`email` 필수: 이메일 모양, 최대 254자<br>`password` 필수: 8\~64자 | 불필요 | 누구나 | `201` `id`, `reserve_rate`, `created_at` | `409` `POWER_ALERT_ALREADY_EXISTS`<br>`422` `VALIDATION_ERROR` |
| `GET /charging/stations`<br>전기차 충전소 찾기 | `region` 선택: `north`, `east`, `west`, `south`<br>`speed` 선택: `fast`, `slow`<br>`sort`: `name_asc`(기본), `price_asc`, `power_desc`<br>`limit`: 정수 1\~20, 기본 20 | 불필요 | 누구나 | `200` 충전소 목록 | `422` `VALIDATION_ERROR` |
| `POST /charging/reservations`<br>충전 시간 예약 | `station_id` 필수: 1 이상 정수<br>`reserve_date` 필수: `YYYY-MM-DD`, 오늘 이후(오늘 포함)<br>`start_hour` 필수: 정수 0\~23, 오늘이면 지금보다 늦은 시각<br>`hours` 필수: 정수 1\~4<br>`email` 필수: 이메일 모양, 최대 254자 | 불필요 | 누구나 | `201` 예약 번호, 충전소, 날짜, 시간 | `404` `STATION_NOT_FOUND`<br>`409` `RESERVATION_CONFLICT`<br>`422` `VALIDATION_ERROR` |

### 공통 규칙

- 스펙에 없는 항목을 보내면 `422`로 거절한다.
- `POST` 본문의 정수는 따옴표 없이 보낸다. `"18"` 같은 문자열은 `422`이다. `GET`의 `limit`은 주소에 적으므로 이 규칙을 적용하지 않는다.
- 경보와 예약은 서버 메모리에 저장하므로 서버를 다시 시작하면 사라진다. 서버 프로세스(worker)는 1개로 실행한다.

## 2. API별 상세

### 2-1. `POST /power/alerts`

예비율(전력 여유분의 비율)이 `reserve_rate`보다 낮아지면 받을 경보를 등록한다.

```json
{"reserve_rate": 10, "email": "test@example.com", "password": "fake-pass-1234"}
```

```json
{"id": 1, "reserve_rate": 10, "created_at": "2026-12-30T16:00:00.000+09:00"}
```

- **이번 범위는 등록뿐이다.** 예비율 데이터, 경보 발송, 해지 API는 이번 범위가 아니다. `password`는 나중에 해지할 때 본인 확인에 쓰려고 받는다.
- 이메일과 예비율이 모두 같으면 중복으로 보고 `409`를 돌려준다. 이메일은 소문자로 바꿔 비교하며, 비밀번호가 달라도 `409`이다.
- 비밀번호는 원문을 저장하지 않는다. 경보마다 무작위 salt를 만들고 `hashlib.pbkdf2_hmac`으로 해시한 값만 저장한다.
- 응답에 `email`, `password`, `password_hash`를 넣지 않는다.

### 2-2. `GET /charging/stations`

요청 예: `/charging/stations?region=north&sort=price_asc`

```json
{
  "items": [
    {"id": 2, "name": "가상 충전소 2", "region": "north", "speed": "slow", "power_kw": 7, "price_per_kwh": 290},
    {"id": 1, "name": "가상 충전소 1", "region": "north", "speed": "fast", "power_kw": 100, "price_per_kwh": 347}
  ]
}
```

| `sort` | 순서 |
|---|---|
| `name_asc` | 이름순 |
| `price_asc` | 1kWh당 가격(원)이 싼 순 |
| `power_desc` | 충전 출력(kW)이 높은 순 |

- 정렬 기준 값이 같으면 `id`가 작은 충전소가 먼저 온다.
- 지역·속도로 거르기 → 정렬 → 개수 자르기 순서로 처리한다.
- 조건에 맞는 곳이 없으면 `200`과 빈 목록(`"items": []`)을 돌려준다.

### 2-3. `POST /charging/reservations`

```json
{"station_id": 1, "reserve_date": "2099-01-15", "start_hour": 10, "hours": 2, "email": "test@example.com"}
```

```json
{
  "id": 1,
  "station_id": 1,
  "station_name": "가상 충전소 1",
  "reserve_date": "2099-01-15",
  "start_hour": 10,
  "end_hour": 12,
  "created_at": "2026-12-30T16:00:00.000+09:00"
}
```

- 충전소마다 충전기는 1대로 가정한다.
- `end_hour`는 `start_hour + hours`이고 24까지 된다. 24시를 넘으면 `422`이다. 예: 23시부터 1시간은 되고, 2시간은 안 된다.
- 한국 시간으로 오늘보다 지난 날짜는 `422`이다.
- 오늘 예약은 한국 시간으로 지금보다 늦은 `start_hour`만 된다. 예: 지금이 16시 10분이면 16시는 `422`이고 17시부터 된다. 정각 16시에도 17시부터 된다.
- 같은 충전소, 같은 날짜에 시간이 겹치면 `409`이다. 앞 예약이 끝나는 시각에 바로 시작하는 것은 된다. 예: 10~12시 예약이 있으면 11시 시작은 안 되고 12시 시작은 된다.
- `email`은 개인정보라서 응답에 넣지 않는다.
- 이번 범위는 예약 등록뿐이다. 예약 조회와 취소 API는 없다.

## 3. 에러 응답

모든 에러는 기존 API와 같은 모양이다.

```json
{"code": "STATION_NOT_FOUND", "message": "충전소를 찾을 수 없습니다", "trace_id": "4f1c2a9e8b7d4c6fa0e35b1d92c87f60"}
```

| 상태 코드 | `code` | `message` | 언제 나는지 | 구분 |
|---|---|---|---|---|
| 404 | `STATION_NOT_FOUND` | 충전소를 찾을 수 없습니다 | `station_id`가 1 이상 정수지만 없는 충전소일 때 | **새로 추가** |
| 409 | `POWER_ALERT_ALREADY_EXISTS` | 이미 등록된 경보입니다 | 이메일과 예비율이 모두 같은 경보가 있을 때 | **새로 추가** |
| 409 | `RESERVATION_CONFLICT` | 이미 예약된 시간입니다 | 같은 충전소, 같은 날짜에 예약 시간이 겹칠 때 | **새로 추가** |
| 422 | `VALIDATION_ERROR` | 입력값이 올바르지 않습니다 | 필수 항목이 없거나, 스펙에 없는 항목을 보냈거나, 값이 규칙에 맞지 않을 때. 지난 날짜, 오늘의 지난 시각, 24시를 넘는 예약도 포함 | 기존 |

이 밖에 `400 HTTP_ERROR`(글자 인코딩이 깨진 본문), `405 METHOD_NOT_ALLOWED`, `500 INTERNAL`은 기존 API와 똑같이 처리한다. 여러 문제가 겹치면 **422 → 404 → 409** 순서로 확인한다.

## 4. 로그와 보안

- 이메일, 비밀번호, 입력한 값, 요청 본문, 주소의 `?` 뒤 값은 로그에 남기지 않는다.
- 스펙에 없는 항목은 이름도 사용자가 쓴 값이므로 로그에 `(알 수 없는 필드)`로 남긴다.
- **실제 이메일과 비밀번호는 쓰지 않는다.** 해시는 저장할 때만 보호한다. HTTP로 접속하면 전송 중에 원문이 보일 수 있다.
- 지금은 남의 이메일로도 경보를 등록하거나 예약할 수 있고, 경보의 `409`로 남의 등록 여부를 알 수 있다. 그래서 가짜 값만 쓴다.
- 지금은 누구나 예약 시간을 여러 개 차지할 수 있고 취소 API도 없다. 예약을 비우려면 서버를 다시 시작해야 한다.

## 5. 로그인 수업 후에 바뀔 내용

아래 에러는 **지금은 나지 않는다.**

| API | 인증 | 권한 | 추가될 에러 |
|---|---|---|---|
| `POST /power/alerts` | 필요 | 본인만 (자기 계정 이메일로만 등록) | 로그인하지 않으면 `401`, 남의 이메일이면 `403` |
| `GET /charging/stations` | 로그인 수업 때 결정 | 로그인 수업 때 결정 | 로그인 수업 때 결정 |
| `POST /charging/reservations` | 필요 | 본인 예약만 볼 수 있음 | 로그인하지 않으면 `401`. 나머지는 로그인 수업 때 결정 |

- 예약을 보는 API는 아직 없다. '본인 예약만 보기'를 하려면 로그인 수업 때 예약 조회 API를 함께 만들어야 한다.
- `POST /power/alerts`는 `401`과 `403`을 `409`보다 먼저 확인해야 남의 등록 여부가 드러나지 않는다.
- 로그인으로 본인 확인이 되면 경보의 `password`가 계속 필요한지 다시 정한다.

## 6. 가상 충전소 데이터

| `id` | `name` | `region` | `speed` | `power_kw` | `price_per_kwh`(원) |
|---|---|---|---|---|---|
| 1 | 가상 충전소 1 | north | fast | 100 | 347 |
| 2 | 가상 충전소 2 | north | slow | 7 | 290 |
| 3 | 가상 충전소 3 | east | fast | 50 | 324 |
| 4 | 가상 충전소 4 | east | slow | 7 | 290 |
| 5 | 가상 충전소 5 | west | fast | 200 | 360 |
| 6 | 가상 충전소 6 | west | fast | 100 | 347 |
| 7 | 가상 충전소 7 | south | fast | 50 | 324 |
| 8 | 가상 충전소 8 | south | slow | 11 | 300 |

`region=west&speed=slow`로 찾으면 맞는 곳이 없어 빈 목록이 나온다.

## 7. 테스트 표

서버를 새로 시작한 뒤 번호 순서대로 실행한다. 2번은 1번을, 9번은 7번을 먼저 실행해야 `409`가 나온다. 예약 날짜는 나중에 실행해도 지난 날짜가 되지 않도록 먼 미래인 2099년으로 했다.

| 번호 | API | 경우 | 보낼 값 | 기대 결과 |
|---|---|---|---|---|
| 1 | `POST /power/alerts` | 정상 | `{"reserve_rate": 10, "email": "test@example.com", "password": "fake-pass-1234"}` | `201`, `id`는 1, 이메일과 비밀번호 없음 |
| 2 | `POST /power/alerts` | 중복 등록 | 1번과 같은 값 | `409`, `POWER_ALERT_ALREADY_EXISTS` |
| 3 | `POST /power/alerts` | 예비율 범위 초과 | `{"reserve_rate": 51, "email": "test@example.com", "password": "fake-pass-1234"}` | `422`, `VALIDATION_ERROR` |
| 4 | `GET /charging/stations` | 정상 | `region=north&sort=price_asc` | `200`, 충전소 2(290원), 1(347원) 순서 |
| 5 | `GET /charging/stations` | 없는 지역 | `region=center` | `422`, `VALIDATION_ERROR` |
| 6 | `GET /charging/stations` | 개수 범위 초과 | `limit=21` | `422`, `VALIDATION_ERROR` |
| 7 | `POST /charging/reservations` | 정상 | `{"station_id": 1, "reserve_date": "2099-01-15", "start_hour": 10, "hours": 2, "email": "test@example.com"}` | `201`, `id`는 1, `end_hour`는 12, 이메일 없음 |
| 8 | `POST /charging/reservations` | 없는 충전소 | `{"station_id": 999, "reserve_date": "2099-01-15", "start_hour": 10, "hours": 2, "email": "test@example.com"}` | `404`, `STATION_NOT_FOUND` |
| 9 | `POST /charging/reservations` | 시간 겹침 | `{"station_id": 1, "reserve_date": "2099-01-15", "start_hour": 11, "hours": 1, "email": "test@example.com"}` | `409`, `RESERVATION_CONFLICT` |

아래 명령은 서버 터미널이나 Git Bash에 붙여 넣는다. PowerShell에서는 따옴표 처리가 달라 그대로 쓸 수 없다.

```bash
URL=http://127.0.0.1:8000
send() { curl -s -w ' [%{http_code}]\n' -H 'Content-Type: application/json' "$@"; }

# 1~3. 경보 등록
send "$URL/power/alerts" -d '{"reserve_rate": 10, "email": "test@example.com", "password": "fake-pass-1234"}'
send "$URL/power/alerts" -d '{"reserve_rate": 10, "email": "test@example.com", "password": "fake-pass-1234"}'
send "$URL/power/alerts" -d '{"reserve_rate": 51, "email": "test@example.com", "password": "fake-pass-1234"}'

# 4~6. 충전소 찾기
send "$URL/charging/stations?region=north&sort=price_asc"
send "$URL/charging/stations?region=center"
send "$URL/charging/stations?limit=21"

# 7~9. 충전 예약
send "$URL/charging/reservations" -d '{"station_id": 1, "reserve_date": "2099-01-15", "start_hour": 10, "hours": 2, "email": "test@example.com"}'
send "$URL/charging/reservations" -d '{"station_id": 999, "reserve_date": "2099-01-15", "start_hour": 10, "hours": 2, "email": "test@example.com"}'
send "$URL/charging/reservations" -d '{"station_id": 1, "reserve_date": "2099-01-15", "start_hour": 11, "hours": 1, "email": "test@example.com"}'
```

## 8. 확정

처음 요청에 없어서 임시로 정했다가 담당자가 확정한 내용이다.

| 정한 내용 | 이유 |
|---|---|
| 해시는 SHA-256, 60만 번 반복, salt 16바이트 | `pbkdf2_hmac`에 꼭 필요한 값이라서. 반복이 많을수록 비밀번호를 알아내기 어렵지만 등록이 느려짐 |
| 새 에러 3개의 `message` 문구 | `code`만 정해져 있어서 기존 문구와 비슷하게 맞춤 |
| 오늘 예약은 지금보다 늦은 `start_hour`만 됨 | 이미 지난 시각을 예약하는 것을 막기 위해서 |
| 예약할 수 있는 가장 먼 날짜 제한 없음 | 처음 요청에 제한이 없었고, 그대로 두기로 해서 |

## 9. 나중에 실제 데이터로 바꾼다면

이번 범위에는 넣지 않는다. 나중에 참고할 내용만 적어 둔다.

| 기능 | 지금 | 나중에 |
|---|---|---|
| 충전소 찾기 | 가상 데이터 8개를 사용 | 공공데이터포털의 '전국전기차충전소표준데이터'(한국환경공단)로 바꿀 수 있음 |
| 전력 부족 경보 | 등록만 함 | 한국전력거래소 '오늘전력수급현황조회'의 공급예비율과 `reserve_rate`를 비교할 수 있음. **확인 필요:** 제주만의 값인지 |
| 충전 예약 | 서버 메모리에만 저장하고, 실제 충전소에는 예약되지 않음 | 연결할 공공 API를 찾지 못함. 충전 사업자와의 협의가 필요할 수 있음 |

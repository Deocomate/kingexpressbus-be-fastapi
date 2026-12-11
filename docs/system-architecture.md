# System Architecture & Technical Flow

## 1. Clean Architecture Layer Dependency Diagram

Sơ đồ mô tả quy tắc phụ thuộc 1 chiều (Dependency Rule) giữa các tầng trong ứng dụng Backend:

```mermaid
graph TD
    subgraph Presentation Layer - app/presentation
        API[FastAPI Routers /api/v1]
        SCHEMAS[Pydantic v2 Schemas]
    end

    subgraph Application Layer - app/application
        UC_BOOKING[Booking Use Cases]
        UC_CATALOG[Catalog & Ops Use Cases]
        UC_HOTEL[Hotel & Tour Use Cases]
    end

    subgraph Domain Layer - app/domain
        ERRORS[Domain Exceptions & Rules]
    end

    subgraph Infrastructure Layer - app/infrastructure
        ORM[SQLAlchemy ORM Models]
        DB_SESS[Database Session Manager]
        SEPAY[SePay Webhook Client]
        MAIL_SMTP[Gmail SMTP Engine]
        STORAGE[Staging Storage Handler]
    end

    API -->|Calls| UC_BOOKING
    API -->|Calls| UC_CATALOG
    API -->|Calls| UC_HOTEL
    API -->|Uses| SCHEMAS

    UC_BOOKING -->|Enforces| ERRORS
    UC_CATALOG -->|Enforces| ERRORS
    UC_HOTEL -->|Enforces| ERRORS

    ORM -.->|Implements| ERRORS
    DB_SESS -->|Persists| ORM
    UC_BOOKING -->|Uses| ORM
    UC_BOOKING -->|Calls| SEPAY
    UC_BOOKING -->|Enqueues| MAIL_SMTP
```

---

## 2. Entity Relationship Diagram (Core Database Schema)

```mermaid
erDiagram
    PROVINCES ||--o{ PICKUP_DROPOFF_POINTS : "has many"
    PROVINCES ||--o{ ROUTES : "origin / destination"
    ROUTES ||--o{ TRIPS : "scheduled as"
    BUSES ||--o{ TRIPS : "assigned to"
    SEAT_LAYOUTS ||--o{ BUSES : "configured with"
    
    TRIPS ||--o{ BOOKINGS : "contains"
    BOOKINGS ||--o{ BOOKING_SEATS : "reserves"
    
    USERS ||--o{ BOOKINGS : "places (optional)"
    
    HOTELS ||--o{ HOTEL_ROOM_TYPES : "offers"
    HOTEL_ROOM_TYPES ||--o{ HOTEL_BOOKINGS : "booked in"
    
    TOURS ||--o{ TOUR_BOOKINGS : "booked for"

    BOOKINGS ||--o{ MAIL_JOBS : "triggers email"
```

---

## 3. Asynchronous Mail Processing Architecture

Hệ thống hỗ trợ cơ chế gửi mail bất đồng bộ (Durable Mail Queue) ngăn ngừa nghẽn request:

```mermaid
sequenceDiagram
    autonumber
    actor Customer as Khách hàng
    participant API as FastAPI Router
    participant DB as Mail Queue (mail_jobs table)
    participant Worker as Mail Worker Process (scripts/mail_worker.py)
    participant SMTP as Gmail SMTP Server

    Customer->>API: POST /api/v1/bookings (Tạo đơn vé thành công)
    API->>DB: INSERT INTO mail_jobs (status='PENDING', template='booking_confirmation', payload=...)
    API-->>Customer: Trả về HTTP 201 Created (Kèm Mã đơn vé)
    
    Note over Worker,DB: Worker chạy độc lập ở background quét DB mỗi 5-10s
    Worker->>DB: SELECT * FROM mail_jobs WHERE status='PENDING' FOR UPDATE
    Worker->>SMTP: Render Jinja2 Template & Gửi Email qua SMTP
    alt Gửi thành công
        SMTP-->>Worker: 250 OK (Email Delivered)
        Worker->>DB: UPDATE mail_jobs SET status='SENT', sent_at=NOW()
    else Gửi thất bại (Lỗi mạng / SMTP Timeout)
        SMTP-->>Worker: Error / Connection Refused
        Worker->>DB: UPDATE mail_jobs SET status='RETRY', attempts=attempts+1
        Note over Worker,DB: Nếu attempts > MAIL_MAX_ATTEMPTS -> Chuyển sang failed_mail_jobs
    end
```

---

## 4. SePay Payment Webhook Reconciliation

Bank transfer through my.sepay.vn (no payment gateway): the money goes straight
to the operator's bank account and SePay reports every incoming transaction.

1. Admin confirms a pending `online_banking` booking → `payment_request` mail with
   VietQR, bank details and the link `/dat-ve/chuyen-huong-sepay/<booking_code>`.
2. The page loads `GET /api/v1/payments/sepay/checkout/<code>` (QR, account, amount,
   memo `KEB<booking_code>`; VietinBank adds `SEVQR`) and polls
   `GET /api/v1/payments/status/<code>`.
3. SePay calls `POST /api/v1/payments/sepay/webhook` with
   `Authorization: Apikey <SEPAY_WEBHOOK_API_KEY>`; the handler always answers
   `{"success": true}` to authenticated calls so SePay stops retrying.
4. The handler ignores money-out and other accounts, finds `KEB` + 16-char code in
   `code`/`content`/`description`, locks the booking and checks amount ≥ total.
5. Paid → `payment_status = paid`, `payment_transaction_id = <SePay id>`,
   `payment_success` mail. Replays of the same id are no-ops. Underpayment, a
   non-confirmed booking or a second transfer adds a `[SEPAY_PAYMENT]` note for admin.
6. Deadline: an unpaid confirmed transfer booking is cancelled
   `sepay_payment_timeout_minutes` (15) after `confirmed_at`, with a
   `[PAYMENT_EXPIRED]` note and a `payment_expired` mail. The mail worker sweeps
   every 30 s, and the checkout/status endpoints apply it on access (checkout then
   answers 410 `Payment expired`). Checkout returns `expires_at` for the page's
   countdown; admin booking output carries `payment_expires_at` / `payment_expired`.
   A transfer arriving after cancellation only adds a refund-check note.

The online option is hidden (`online_payment_enabled = false` publicly) until
`SEPAY_BANK_NAME`, `SEPAY_BANK_ACCOUNT` and `SEPAY_WEBHOOK_API_KEY` are set.

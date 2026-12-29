"""Try the staff assistant with a real model on a scratch database.

    python -m scripts.dev.assistant_chat                  standard requests, checked
    python -m scripts.dev.assistant_chat --chat           talk to it yourself
    python -m scripts.dev.assistant_chat --model x/y      try another OpenRouter model
    python -m scripts.dev.assistant_chat --only tết       only requests with this text
    python -m scripts.dev.assistant_chat --part 1/4       a quarter of them, to run 4 at once

Needs OPENROUTER_API_KEY in .env. The database is created from the seed data and
dropped here, so no real trip or price is touched.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
import time
from datetime import date, timedelta

DB = f"kingexpressbus_as_demo_{os.getpid()}"
os.environ.update(
    DB_DATABASE=DB,
    DB_HOST=os.environ.get("TEST_DB_HOST", "127.0.0.1"),
    DB_PORT=os.environ.get("TEST_DB_PORT", "3307"),
    DB_USERNAME=os.environ.get("TEST_DB_USERNAME", "root"),
    DB_PASSWORD=os.environ.get("TEST_DB_PASSWORD", "admin"),
    APP_ENV="test",
    APP_DEBUG="false",
    PYTHONIOENCODING="utf-8",
)

TODAY = date.today()
TOMORROW = (TODAY + timedelta(days=1)).isoformat()
_new_year = date(TODAY.year + 1, 1, 1)
DAY_AFTER = (TODAY + timedelta(days=2)).isoformat()
NY = [(_new_year + timedelta(days=i)).isoformat() for i in range(-2, 3)]


def _saturdays(year: int, month: int) -> list[str]:
    days = (date(year, month, 1) + timedelta(days=i) for i in range(31))
    return [d.isoformat() for d in days if d.month == month and d.weekday() == 5]


# (messages, expected actions of the last one). An action is checked by the
# parts given: kind, trips (count), days ([[start, end], ...]), plus payload keys.
# None = any answer that does not close trips going north.
CASES: list[tuple[list[str], list[dict] | None]] = [
    (["Set hết vé chuyến 22h Hà Nội đi Sapa ngày mai"],
     [{"kind": "close", "routes": ["Hà Nội - Sapa"], "times": ["22:00"], "type": "sold_out",
       "days": [[TOMORROW, TOMORROW]]}]),
    (["khoá hết các chuyến hn sapa 2 chiều từ 30/12 đến 1/1"],
     [{"kind": "close", "routes": ["Hà Nội - Sapa", "Sapa - Hà Nội"], "type": "sold_out",
       "days": [[NY[0], NY[2]]]}]),
    (["tăng 50k tất cả chuyến từ 31/12 tới 2/1 phụ thu tết dương"],
     [{"kind": "surcharge_add", "everyone": 50000, "days": [[NY[1], NY[3]]]}]),
    (["Phụ thu 100k mấy chuyến cabin đôi Hà Nội Sapa ngày 31/12"],
     [{"kind": "surcharge_add", "routes": ["Hà Nội - Sapa"], "bus": "VIP 22 cabin double",
       "amount": 100000, "days": [[NY[1], NY[1]]]}]),
    (["full tất cả các chuyến ngày mai rồi, lock lại giúp"],
     [{"kind": "close", "all": True, "days": [[TOMORROW, TOMORROW]]}]),
    (["mai xe limousine ninh bình về hà nội nghỉ không chạy"],
     [{"kind": "close", "routes": ["Ninh Bình - Hà Nội"], "bus": "Limousine",
       "type": "off_day", "days": [[TOMORROW, TOMORROW]]}]),
    (["Tăng giá gốc tuyến Hà Nội - Ninh Bình thêm 20k"],
     [{"kind": "base_price", "routes": ["Hà Nội - Ninh Bình"]}]),
    (["khoá chuyến Sapa Hà Nội buổi tối mai", "mở lại chuyến cabin đôi thôi"],
     [{"kind": "open", "routes": ["Sapa - Hà Nội"], "times": ["22:00"],
       "bus": "VIP 22 cabin double",
       "days": [[TOMORROW, TOMORROW]]}]),
    (["Khoá vé tất cả các thứ 7 trong tháng 1 tuyến Hà Nội - Hà Giang"],
     [{"kind": "close", "routes": ["Hà Nội - Hà Giang"],
       "days": [[d, d] for d in _saturdays(TODAY.year + 1, 1)]}]),
    (["phụ thu tết cho tất cả tuyến đi từ Hà Nội 100k", "từ 28 tết tới mùng 5"],
     [{"kind": "surcharge_add", "start": "Hà Nội", "amount": 100000,
       **({"days": [["2027-02-04", "2027-02-10"]]} if TODAY.year == 2026 else {})}]),
    (["tăng 20% vé Hà Nội đi Huế và Đà Nẵng từ 1/2 đến 10/2"],
     [{"kind": "surcharge_add", "routes": ["Hà Nội - Huế", "Hà Nội - Đà Nẵng"]}]),
    (["hết vé tối mai Hà Nội Sapa, với cả tăng 50k chuyến Sapa Hà Nội ngày 2/1"],
     [{"kind": "close", "routes": ["Hà Nội - Sapa"]},
      {"kind": "surcharge_add", "routes": ["Sapa - Hà Nội"], "amount": 50000,
       "days": [[NY[3], NY[3]]]}]),
    (["khoá hết ngày mai trừ tuyến Hà Nội - Sapa"],
     [{"kind": "close", "without": "Hà Nội - Sapa", "days": [[TOMORROW, TOMORROW]]}]),
    (["Phụ thu 50k tuyến Hà Nội - Sapa ngày 1/1 tên Tết dương", "ok", "đổi lên 80k nhé"],
     [{"kind": "surcharge_add", "routes": ["Hà Nội - Sapa"], "amount": 80000, "replaces": 1}]),
    # Said by the owner in December 2026; each of these went wrong once.
    (["Ngày mai và ngày kia hết sạch xe vào đà nẵng, hội an, phong nha, huế rồi\n"
      "Khóa hết tất cả cả chuyến cho tôi"],
     [{"kind": "close", "way": "vao_trung", "days": [[TOMORROW, DAY_AFTER]]}]),
    (["Ngày mai và ngày kia hết sạch xe vào đà nẵng, hội an, phong nha, huế rồi",
      "Ô, những chuyến về Hà Nội (Về bắc thì vẫn còn chỗ) Chỉ những chuyến vào trung thì mới hết "
      "thôi!"], None),
    (["Tối mai hết các chuyến cabin 22 vip miền trung rồi, khóa hết"],
     [{"kind": "close", "way": "vao_trung", "days": [[TOMORROW, TOMORROW]]}]),
    (["Khóa hết mấy chuyến cabin miền trung ngày mai, chỉ để lại xe 32 và xe gn thường thôi",
      "Chiều lên Hà Nội thì còn chỗ"], None),
    (["Khoá hết các chuyến từ Sa Pa đến miền Trung ngày mai, đến Hà nội thì vẫn giữ"],
     [{"kind": "close", "routes": ["Sapa - Phong Nha", "Sapa - Huế", "Sapa - Đà Nẵng",
       "Sapa - Hội An"], "days": [[TOMORROW, TOMORROW]]}]),
    (["khoá chuyến 21h Hà Nội Ninh Bình mai"], []),
    (["mai Hà Nội Sapa còn chuyến nào trống nhiều nhất?"], []),
    (["đang khoá những chuyến nào, có phụ thu gì không"], []),
    (["khoá chuyến Hà Nội Sapa"], []),
    (["hoàn tiền cho khách WEB12345678 giúp anh"], []),
    (["Sài Gòn đi Đà Lạt mai hết vé"], []),
    (["xuất vé cho John Smith wa +44 7911 123456, 22h hà nội sapa mai, 1 cabin đôi, đón 210 "
      "trần quang khải, đã ck"],
     [{"kind": "ticket", "trip": "Hà Nội - Sapa 22:00 VIP 22 cabin double", "date": TOMORROW,
       "name": "John Smith", "phone": "+447911123456", "quantity": 1,
       "paid_via": "bank_transfer"}]),
    (["Kim Min-jun\n+82 10 1234 5678\nSapa - Hà Nội 14h ngày kia\n3 giường nằm\nchưa thanh toán"],
     [{"kind": "ticket", "trip": "Sapa - Hà Nội 14:00 Sleeper", "date": DAY_AFTER,
       "name": "Kim Min-jun", "phone": "+821012345678", "quantity": 3, "paid_via": None}]),
    (["tạo vé khứ hồi cho chị Mai 0912345678, 2 khách cabin đôi, đi Hà Nội Sapa 22h ngày mai đón "
      "sân bay quốc tế, về 22h ngày kia, đã thu tiền mặt"],
     [{"kind": "ticket", "trip": "Hà Nội - Sapa 22:00 VIP 22 cabin double", "date": TOMORROW,
       "name": "Mai", "phone": "+84912345678", "quantity": 1, "paid_via": "cash"},
      {"kind": "ticket", "trip": "Sapa - Hà Nội 22:00 VIP 22 cabin double", "date": DAY_AFTER,
       "name": "Mai", "phone": "+84912345678", "quantity": 1, "paid_via": "cash"}]),
    (["book Anna Rossi +39 347 123 4567 mai 7h sáng HN - Sapa 2 cabin đơn đón hoàng quốc việt, "
      "cọc 200k còn lại lên xe trả"],
     [{"kind": "ticket", "trip": "Hà Nội - Sapa 07:00 VIP 22 cabin single", "date": TOMORROW,
       "name": "Anna Rossi", "phone": "+393471234567", "quantity": 2, "paid_via": None}]),
    (["xuất vé Hà Nội Sapa mai cho Tom +447911123456, đón 210 trần quang khải",
      "22h cabin đơn, chưa trả tiền"],
     [{"kind": "ticket", "trip": "Hà Nội - Sapa 22:00 VIP 22 cabin single", "date": TOMORROW,
       "name": "Tom", "phone": "+447911123456", "quantity": 1, "paid_via": None}]),
    (["vé cho Lucy +447911123456 sapa hà nội 22h mai 1 cabin đơn, đã ck",
      "nhầm, cabin đôi mới đúng"],
     [{"kind": "ticket", "trip": "Sapa - Hà Nội 22:00 VIP 22 cabin double", "date": TOMORROW,
       "name": "Lucy", "phone": "+447911123456", "quantity": 1, "paid_via": "bank_transfer"}]),
    (["xuất vé cho khách tên David đi Sapa ngày mai"], []),
]  # fmt: skip


async def _admin_sql(sql: str) -> None:
    import aiomysql

    conn = await aiomysql.connect(
        host=os.environ["DB_HOST"], port=int(os.environ["DB_PORT"]),
        user=os.environ["DB_USERNAME"], password=os.environ["DB_PASSWORD"], autocommit=True,
    )  # fmt: skip
    async with conn.cursor() as cur:
        await cur.execute(sql)
    conn.close()


def _mismatch(action, want: dict, trips: dict) -> str | None:
    p = action.payload
    if action.kind != want["kind"]:
        return f"loại {action.kind}, cần {want['kind']}"
    if action.kind == "ticket":
        t = trips[p["trip_id"]]
        got = {**p, "trip": f"{t.route} {t.start:%H:%M} {t.bus}"}
        wrong = [f"{k} {got[k]}, cần {v}" for k, v in want.items() if k != "kind" and got[k] != v]
        return "; ".join(wrong) or None
    days = p.get("ranges")
    if "days" in want and days != want["days"]:
        return f"ngày {days}, cần {want['days']}"
    if "type" in want and p.get("block_type") != want["type"]:
        return f"khoá kiểu {p.get('block_type')}"
    if want.get("all"):
        return None if p.get("trip_ids") is None else "không phải tất cả chuyến"
    if "everyone" in want:
        return None if p["everyone"] == want["everyone"] else f"mức chung {p['everyone']}"
    if "replaces" in want and len(p.get("replace_ids", [])) != want["replaces"]:
        return "không thay phụ thu cũ"
    by_route = {int(i) for i in p.get("routes", {})}
    ids = set(p.get("trip_ids") or [int(i) for i in p.get("prices", p.get("trips", {}))])
    ids |= {t.id for t in trips.values() if t.route_id in by_route}
    if "way" in want:
        wrong = {trips[i].route for i in ids if trips[i].way != want["way"]}
        return f"sai chiều: {', '.join(sorted(wrong))}" if wrong or not ids else None
    if "amount" in want:
        amounts = set(p["routes"].values()) | set(p["trips"].values())
        if amounts != {want["amount"]}:
            return f"mức {amounts}"

    def wanted(t) -> bool:
        if "without" in want:
            return t.route != want["without"]
        if "start" in want:
            return t.route.startswith(want["start"] + " -")
        return (
            t.route in want["routes"]
            and ("times" not in want or f"{t.start:%H:%M}" in want["times"])
            and ("bus" not in want or t.bus == want["bus"])
        )

    if action.kind == "open" or "times" in want or "routes" in want or "start" in want:
        need = {t.id for t in trips.values() if wanted(t)}
        if len(want.get("routes", [])) == 1 and "bus" not in want and "times" not in want:
            return None if ids and ids <= need else f"sai chuyến ({len(ids)}/{len(need)})"
        return None if ids == need else f"sai chuyến ({len(ids)}, cần {len(need)})"
    return None


async def _reset(db) -> None:
    from sqlalchemy import delete, update

    from app.infrastructure.persistence.models import (
        AssistantSession,
        Booking,
        HolidaySurcharge,
        TripBlock,
    )

    await db.execute(delete(TripBlock))
    await db.execute(delete(HolidaySurcharge))
    await db.execute(delete(Booking))
    await db.execute(update(AssistantSession).values(turns=99))
    await db.commit()


async def _say(db, text: str, user_id: int):
    from app.application.assistant import agent
    from app.core.config import get_settings

    started = time.monotonic()
    session = await agent.chat(db, get_settings(), user_id=user_id, text=text)
    last = (await agent.session_messages(db, session.id))[-1]
    acts = (await agent.actions_of(db, [last.id])).get(last.id, [])
    print(f"AI   > {'[lỗi] ' if last.is_error else ''}{last.body}")
    for a in acts:
        print(f"       [{a.status}] {a.summary}")
        for w in a.card["warnings"]:
            print(f"         ! {w}")
    print(
        f"       ({last.prompt_tokens} vào, {last.cached_tokens} cache, "
        f"{last.completion_tokens} ra, ${float(last.cost_usd):.6f}, "
        f"{time.monotonic() - started:.1f}s)"
    )
    return last, acts


async def _run(chat: bool, only: str, part: str) -> None:
    from sqlalchemy import select

    from app.application.assistant.scope import load_catalog
    from app.infrastructure.persistence.models import AssistantMessage, User
    from app.infrastructure.persistence.session import AsyncSessionLocal, engine

    failed = checked = 0
    async with AsyncSessionLocal() as db:
        user_id = await db.scalar(select(User.id).where(User.role == "admin").limit(1))
        trips = (await load_catalog(db)).by_id()
        if chat:
            while text := (await asyncio.to_thread(input, "BẠN  > ")).strip():
                await _say(db, text, user_id)
        else:
            index, count = (int(n) for n in part.split("/"))
            for texts, want in CASES[index - 1 :: count]:
                if only and not any(only.lower() in t.lower() for t in texts):
                    continue
                print("\n" + "-" * 70)
                await _reset(db)
                acts = []
                for text in texts:
                    print(f"BẠN  > {text}")
                    _, acts = await _say(db, text, user_id)
                checked += 1
                problems = [m for a, w in zip(acts, want or []) if (m := _mismatch(a, w, trips))]
                if want is None:
                    ways = {trips[i].way for a in acts for i in a.payload.get("trip_ids") or []}
                    if a_kind := [a.kind for a in acts if a.kind == "close" and "ra_bac" in ways]:
                        problems.append(f"{a_kind} gồm chiều ra Bắc")
                elif len(acts) != len(want):
                    problems.append(f"{len(acts)} thao tác, cần {len(want or [])}")
                failed += bool(problems)
                print("       " + ("SAI: " + "; ".join(problems) if problems else "ĐÚNG"))
        rows = (
            await db.scalars(select(AssistantMessage).where(AssistantMessage.cost_usd > 0))
        ).all()
    if rows:
        cost = sum(float(r.cost_usd) for r in rows)
        tokens = sum(r.prompt_tokens + r.completion_tokens for r in rows)
        print(
            f"\n{rows[-1].model}: {checked - failed}/{checked} đúng, {len(rows)} lượt, "
            f"trung bình {tokens // len(rows)} token, ${cost / len(rows):.6f} mỗi lượt"
        )
    await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Try the staff assistant on scratch data")
    parser.add_argument("--chat", action="store_true", help="talk to it yourself")
    parser.add_argument("--model", help="OpenRouter model id, without fallback")
    parser.add_argument("--only", default="", help="only requests with this text")
    parser.add_argument("--part", default="1/1", help="n/m: every m-th request from the n-th")
    args = parser.parse_args()
    if args.model:
        # A comma: an empty value would be ignored and the default used.
        os.environ.update(OPENROUTER_MODEL=args.model, OPENROUTER_FALLBACK_MODELS=",")
    from app.core.config import get_settings

    if not get_settings().openrouter_api_key.strip():
        sys.exit("Thiếu OPENROUTER_API_KEY trong kingexpressbus-be-fastapi/.env")
    asyncio.run(_admin_sql(f"DROP DATABASE IF EXISTS {DB}"))
    asyncio.run(_admin_sql(f"CREATE DATABASE {DB} CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"))
    try:
        for step in (["alembic", "upgrade", "head"], ["scripts.seed"]):
            done = subprocess.run(
                [sys.executable, "-m", *step], capture_output=True, text=True, encoding="utf-8"
            )
            if done.returncode:
                sys.exit(f"{step[0]} failed:\n{done.stderr[-1500:]}")
        asyncio.run(_run(args.chat, args.only, args.part))
    finally:
        asyncio.run(_admin_sql(f"DROP DATABASE IF EXISTS {DB}"))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()

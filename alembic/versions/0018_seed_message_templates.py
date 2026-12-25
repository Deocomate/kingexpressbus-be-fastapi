"""Ready-made English WhatsApp messages for unpaid and paid bookings.

Revision ID: 0018_seed_message_templates
Revises: 0017_trip_blocks_all_trips

Staff copy a message and fill in the [bracketed] parts. A template whose title
already exists is left alone, so admin edits survive a re-run.
"""

import sqlalchemy as sa
from alembic import op

revision = "0018_seed_message_templates"
down_revision = "0017_trip_blocks_all_trips"
branch_labels = None
depends_on = None

# In display order. *text* is bold in WhatsApp.
TEMPLATES = (
    (
        "[EN] 1. Chưa thanh toán - Chọn cách thanh toán",
        """Hello [Customer name],

Thank you for booking with *King Express Bus*! We have received your booking:

🎫 Booking code: *[Booking code]*
🚌 Route: [From] - [To]
📅 Departure: [Time], [Date]
👥 Passengers: [Number]
💰 Total: *[Amount] VND*

Your booking is *not paid yet*. To secure your seats, please choose one of these options:

*1. Pay by QR code (recommended, the fastest way)*
We will send you our bank transfer QR code. You can:
• Scan it with a travel payment app such as Moreta Pay, or
• Ask your hotel receptionist to transfer for you, then pay them back.
Send us the payment receipt and we will secure your seats right away.

*2. Pay at our office*
📍 19 Hang Thiec Street, Hoan Kiem, Hanoi
Please come as early as you can, as we cannot guarantee your seats until payment is made.

Which option works best for you?""",
    ),
    (
        "[EN] 2. Chưa thanh toán - Gửi mã QR",
        """Hello [Customer name],

Here is the QR code for your booking *[Booking code]*.

💰 Amount: *[Amount] VND* (please send the exact amount)
📝 Transfer note: *[Booking code]*

How to pay:
• Scan the code with Moreta Pay: https://moretapay.com/supported-countries/vietnam
• Or show it to your hotel receptionist and ask them to transfer for you.

After paying, please send us a photo of the receipt here. We will check it and confirm your seats.

Please note that Apple Pay and Google Pay cannot scan this code directly.""",
    ),
    (
        "[EN] 3. Chưa thanh toán - Nhắc lại",
        """Hello [Customer name],

This is a friendly reminder that your booking *[Booking code]* ([From] - [To], [Time], [Date]) has not been paid yet.

Seats are limited, so please pay *[Amount] VND* as soon as possible:
• By QR code, using Moreta Pay or with help from your hotel receptionist, or
• At our office: 19 Hang Thiec Street, Hoan Kiem, Hanoi

If you have already paid, please send us the receipt. If your plans have changed, just let us know.

Thank you!
King Express Bus""",
    ),
    (
        "[EN] 4. Đã thanh toán - Cảm ơn và xác nhận vé",
        """Hello [Customer name],

Thank you! We have received your payment and your booking is *confirmed* ✅

🎫 Booking code: *[Booking code]*
🚌 Route: [From] - [To]
📅 Departure: [Time], [Date]
👥 Passengers: [Number]
💺 Bus type: [Bus type]
📍 Pickup: [Pickup point]
🏁 Drop-off: [Drop-off point]
💰 Paid: [Amount] VND

Please check these details and tell us if anything is wrong.

*What happens next?*
Our staff will call you on WhatsApp to tell you your pickup point, pickup time and how to check in. Please keep your phone on and WhatsApp connected.

Thank you for choosing King Express Bus. Have a great trip!""",
    ),
    (
        "[EN] 5. Đã thanh toán - Điểm đón và check-in",
        """Hello [Customer name],

Here is the pickup information for your trip [From] - [To] on [Date]:

🎫 Booking code: *[Booking code]*
📍 Pickup point: *[Pickup point]*
🗺️ Map: [Google Maps link]
⏰ Please be ready at: *[Pickup time]*
🚌 Departure: [Time]
🔢 Bus plate number: [Plate number]
📞 Staff contact: [Name, phone number]

*Check-in:* please show your booking code to our staff before boarding.

If you cannot find the pickup point or are running late, please call or message us right away.

See you soon!
King Express Bus""",
    ),
)


def upgrade() -> None:
    bind = op.get_bind()
    top = bind.execute(sa.text("SELECT MAX(priority) FROM message_templates")).scalar() or 0
    # The admin list shows the highest priority first.
    for offset, (title, content) in enumerate(reversed(TEMPLATES), start=1):
        if bind.execute(
            sa.text("SELECT id FROM message_templates WHERE title = :t LIMIT 1"), {"t": title}
        ).scalar():
            continue
        bind.execute(
            sa.text(
                "INSERT INTO message_templates (title, content, priority, created_at, updated_at) "
                "VALUES (:t, :c, :p, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ),
            {"t": title, "c": content, "p": top + offset},
        )


def downgrade() -> None:
    # Keep the rows: admins may have edited them.
    pass

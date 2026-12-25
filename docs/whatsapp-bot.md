# WhatsApp bot

Bot tự trả lời khách trên WhatsApp bằng dữ liệu thật của hệ thống, và chuyển cho nhân
viên khi cần. Trang quản trị: `/quan-tri/whatsapp`.

## Cách nối với WhatsApp

Nối thẳng với **WhatsApp Cloud API của Meta**, không qua đối tác, bằng **một số riêng cho bot**.

- Số đăng ký vào Cloud API không được đang dùng trên ứng dụng WhatsApp.
- Vừa giữ ứng dụng vừa nối API trên cùng một số ("coexistence") thì Meta chỉ cho làm qua
  Solution Partner hoặc Tech Provider. Code đã hiểu sự kiện `smb_message_echoes` của chế độ
  này, nên đổi sang sau không phải viết lại phần xử lý hội thoại.
- Số đang nhắn với khách giữ nguyên trên điện thoại; website dẫn khách mới sang số của bot.

Tài liệu Meta đã đối chiếu ngày 25/12/2026:
[số điện thoại](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-phone-numbers/phone-numbers),
[coexistence](https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/onboarding-business-app-users),
[giá](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing),
[chính sách](https://whatsappbusiness.com/policy/),
[điều khoản](https://www.facebook.com/legal/Meta-Terms-for-WhatsApp-Business-Platform).

- Tin trả lời: miễn phí 1.000 tin mỗi tháng cho mỗi số, sau đó tính tiền từng tin. Chưa có thẻ
  thanh toán trong Billing Hub thì hết 1.000 tin là Meta ngừng gửi.
- Chỉ nhắn tự do được trong 24 giờ sau tin cuối của khách. Ngoài khung đó phải dùng mẫu đã
  duyệt; bot này không gửi mẫu, chỉ trả lời.
- Meta cho phép bot chăm sóc khách hàng, cấm trợ lý AI đa năng, và yêu cầu luôn có đường gặp
  nhân viên. Không được để dữ liệu chat dùng huấn luyện AI: mọi lệnh gọi OpenRouter đều đặt
  `data_collection: deny`.

## Luồng xử lý

1. Meta gọi `POST /api/v1/whatsapp/webhook`. API kiểm tra chữ ký `X-Hub-Signature-256`, lưu
   tin (mã tin là duy nhất nên gửi lại không bị xử lý hai lần), đặt `reply_due_at`, trả 200.
2. `scripts.mail_worker` (container `mail_worker`) lấy hội thoại đến hạn, gọi mô hình cùng các
   công cụ trong `app/application/whatsapp/tools.py`.
3. `guard.py` kiểm tra câu trả lời: giá, giờ, mã vé phải có trong dữ liệu; không được nói đã
   nhận tiền khi vé chưa `paid`, không được nói đã hủy hay hoàn tiền. Sai thì bắt viết lại tối
   đa 2 lần, vẫn sai thì chuyển nhân viên. Phần kiểm tra lời nói về tiền chỉ nhận ra tiếng Anh
   và tiếng Việt; ngôn ngữ khác dựa vào lời dặn trong prompt.
4. Gửi tin. Lỗi khi gửi, lỗi mô hình (sau 3 lần) hay lỗi code đều chuyển cho nhân viên.

Vé được tìm theo số WhatsApp của người nhắn, không theo số hay mã mà khách gõ. Khách ẩn số
điện thoại (dùng username) thì bot không tra được vé.

Ảnh, ghi âm, tệp (thường là biên lai) luôn chuyển cho nhân viên. Khi chuyển, hệ thống gửi email
tới `ADMIN_NOTIFY_EMAIL` (trống thì dùng email trong Cấu hình website), nhắc lại tối đa mỗi 30
phút nếu khách nhắn thêm. Bot chỉ quay lại khi bấm **Giao lại cho bot**.

## Biến môi trường (Coolify, backend)

| Biến | Lấy ở đâu |
| --- | --- |
| `WHATSAPP_ACCESS_TOKEN` | Meta Business Settings → System users, token vĩnh viễn, quyền `whatsapp_business_messaging` và `whatsapp_business_management` |
| `WHATSAPP_PHONE_NUMBER_ID` | App → WhatsApp → API Setup (là ID, không phải số điện thoại) |
| `WHATSAPP_APP_SECRET` | App → App settings → Basic |
| `WHATSAPP_VERIFY_TOKEN` | Tự đặt một chuỗi ngẫu nhiên, nhập y hệt vào form webhook |
| `OPENROUTER_API_KEY` | openrouter.ai → Keys; nên đặt giới hạn tiền cho key |
| `OPENROUTER_MODEL` | Mặc định `deepseek/deepseek-v4.1-flash-1214`; mô hình phải hỗ trợ tools. OpenRouter chặn Claude, GPT và Gemini với yêu cầu từ Việt Nam (máy chủ cũng ở Việt Nam). Thử mô hình khác: `python -m scripts.dev.whatsapp_chat --model <id>` |
| `OPENROUTER_FALLBACK_MODELS` | Dự phòng, cách nhau bằng dấu phẩy |
| `WHATSAPP_BOT_DAILY_BUDGET_USD` | Mặc định 2. Vượt thì chuyển nhân viên |
| `WHATSAPP_BOT_MAX_REPLIES_PER_DAY` | Mặc định 40 cho mỗi hội thoại |

Webhook: `https://api-kingexpressbus.minhlong03.site/api/v1/whatsapp/webhook`, đăng ký trường
`messages` (thêm `smb_message_echoes` nếu dùng coexistence).

## Thử trên máy

```
python -m scripts.dev.whatsapp_chat          # các tình huống mẫu
python -m scripts.dev.whatsapp_chat --chat   # tự nhắn với bot
```

Cần MySQL cổng 3307 và `OPENROUTER_API_KEY` trong `.env`. Script dùng database tạm riêng và
không gửi gì tới WhatsApp.

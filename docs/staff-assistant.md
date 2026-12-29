# Trợ lý vận hành (staff assistant)

Nhân viên chat trong trang quản trị để xuất vé, khoá / mở chuyến, đổi giá, thêm phụ thu.
Chat ở `/quan-tri/tro-ly-van-hanh` hoặc nút Trợ lý trên thanh đầu của mọi trang (cùng một
hội thoại). Model chạy qua OpenRouter, cài ở `/quan-tri/cai-dat-tro-ly`.

## Cách hoạt động

1. Model chỉ dịch câu chat thành lệnh (`app/application/assistant/tools.py`). Nó không
   thấy danh sách chuyến, chỉ gọi tên thành phố, giờ, loại xe.
2. Server tìm đúng chuyến và ngày (`scope.py`), lập kế hoạch với id, ngày và giá cụ thể
   (`actions.plan_*`). Không khớp thì trả lỗi kèm các lựa chọn có thật.
3. Thay đổi nhỏ được làm ngay. Đổi giá, khoá tất cả chuyến, trên 30 chuyến hoặc trên
   7 ngày thì chờ nhân viên bấm Xác nhận. Model không có công cụ xác nhận.
4. Mọi thay đổi nằm trong `assistant_actions`, kèm dữ liệu để hoàn tác. Hoàn tác bị từ
   chối nếu dữ liệu đã bị sửa sau đó.

Server tự đọc "ngày mai", "30/12"… trong câu chat và so với ngày model chọn
(`mentioned_days`). Lệch thì model phải làm lại; vẫn lệch thì luôn phải có người xác nhận.

## Chiều vào miền Trung / ra Bắc

Mỗi chuyến có một chiều (`scope.way_of`) theo thứ tự Phong Nha, Huế, Đà Nẵng, Hội An. Hội An - Huế
là chặng của xe ra Bắc nên không bị khoá cùng "xe vào Huế". Model chọn bằng `direction`, còn server
tự đọc chiều trong câu chat (`mentioned_ways`): lệnh có chuyến chiều ngược lại bị trả về, model vẫn
giữ thì phải có người xác nhận.

Hoàn tác, thẻ khoá và `trip_status` đều nói rõ khoá nào có từ trước và do đâu (`closures_text`).
Câu trả lời bị cắt vì hết token không bao giờ được thực hiện.

## Xuất vé

"Xuất vé cho John +44 7911 123456, 22h Hà Nội - Sapa mai, 1 cabin đôi, đã ck" → `issue_ticket`
(`app/application/assistant/tickets.py`) tạo vé giống nút Vé nhanh: đã xác nhận, không gửi email.
Trang chat hiện ngay ảnh vé và lời cảm ơn để gửi khách. Khứ hồi là hai lệnh, ghép chung một ảnh.

- Số điện thoại phải có đúng trong tin nhắn của nhân viên, model chép sai số là bị từ chối.
- Nhiều chuyến hoặc nhiều điểm cùng khớp thì báo lỗi kèm lựa chọn, không tự đoán.
- Không nói điểm đón / trả: lấy điểm được đặt nhiều nhất trên tuyến trong 180 ngày và ghi rõ trên
  thẻ. Chưa có dữ liệu thì hỏi.
- Chờ bấm Xác nhận khi chuyến đang khoá, số đó đã có vé cùng tuyến cùng ngày, hoặc chuyến hôm
  nay đã chạy. Chuyến khoá vẫn phải còn đủ ghế thật.
- Đặt cọc và giá thoả thuận chưa thu nằm ở ghi chú nội bộ; giá vé luôn theo hệ thống.
- Hoàn tác đưa vé vào thùng rác, bị từ chối nếu vé đã đổi trạng thái hoặc đã thu tiền sau đó.

Tên và số điện thoại trong tin nhắn được gửi tới OpenRouter như phần còn lại của câu chat.

## Nhật ký từng bước

`POST /admin/assistant/chat/stream` trả server-sent events: `start`, `step` (gửi lại mỗi khi
bước đó đổi), `thinking` và `text` (từng mẩu chữ của model), cuối cùng là `done` hoặc `error`.
Các bước đo thật trong `trace.py`, không giả lập, và lưu ở `assistant_messages.steps`.

Mỗi yêu cầu chạy trong một task riêng: đóng tab không làm dở việc. Mở lại trang thì giao diện
hỏi `GET /chat` mỗi giây cho tới khi `running` là false.

## Tiết kiệm token

- Sau khi thay đổi, server tự hiện kết quả nên một yêu cầu thường chỉ gọi model một lần.
- "ok", "huỷ", "hoàn tác" không gọi model.
- Model chỉ nhận 6 tin gần nhất. Phiên tự đóng sau 30 phút không dùng hoặc 20 lượt.
- Prompt giữ nguyên cả ngày và mỗi phiên có `session_id` riêng để nhà cung cấp dùng cache.
- Hết ngân sách ngày thì trợ lý dừng.

## Khóa OpenRouter

Khóa lưu ở trang cài đặt được mã hóa bằng khóa sinh từ `JWT_SECRET`; đổi `JWT_SECRET`
thì phải nhập lại. Để trống thì dùng `OPENROUTER_API_KEY`. WhatsApp bot vẫn dùng riêng
các biến môi trường.

## Thử model

```
python -m scripts.dev.assistant_chat                 # bộ câu mẫu, tự chấm đúng / sai
python -m scripts.dev.assistant_chat --model x/y     # thử model khác trước khi đổi
```

Chạy trên database tạm, không đụng dữ liệu thật. Lịch Tết nằm trong `prompt.py`
(`_LUNAR`), có sẵn đến 2035.

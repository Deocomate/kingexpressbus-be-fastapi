# Trợ lý vận hành (staff assistant)

Nhân viên chat trong trang quản trị để khoá / mở chuyến, đổi giá, thêm phụ thu.
Model chạy qua OpenRouter, cài ở `/quan-tri/cai-dat-tro-ly`.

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

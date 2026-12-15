# FarmWeather | Vận hành

Bản trình diễn **Smart Agriculture Mini Weather Station** chạy trong dashboard ThingsBoard. Bơm, van, quạt và toàn bộ số liệu là mô phỏng. Bộ điều khiển chạy trong Python, dùng thời gian mô phỏng; không cần Wokwi, cổng serial, token Wokwi hay phần cứng.

## Chạy và đăng nhập

Trên Linux/WSL2, cần Python 3.10+, Docker với Compose v2, nginx và OpenSSL. Từ thư mục gốc của repository:

```sh
python3 farm-demo/simulation/start.py
```

Lần đầu launcher cài ThingsBoard 4.4.1 và PostgreSQL trong một Compose project riêng, tạo tenant trình diễn và in đường dẫn dashboard khi sẵn sàng. Cài đặt lần đầu có thể mất vài phút và cần tải các image nếu máy chưa có. Trong terminal thứ hai, lấy tài khoản trình diễn:

```sh
python3 farm-demo/simulation/start.py credentials
```

Mở đường dẫn `FarmWeather:` đã in và đăng nhập. Nếu ThingsBoard đưa về trang Home sau khi đăng nhập, mở lại đường dẫn đó hoặc chọn **FarmWeather | Vận hành** trong **Dashboards**. Để trình duyệt tin cậy HTTPS, thêm `~/.farmweather-web-demo/tls/ca.crt` vào kho chứng chỉ tin cậy của hệ điều hành/trình duyệt dùng để trình diễn. Đây là CA riêng cho địa chỉ loopback.

- **Ctrl+C** dừng API và proxy. Chạy `python3 farm-demo/simulation/start.py stop` để dừng cả ThingsBoard và PostgreSQL, giữ nguyên dữ liệu.
- Nếu cổng `8460`–`8463` đang dùng, truyền `--port 18560` (hoặc một cổng cơ sở khác). Mặc định dữ liệu nằm trong `~/.farmweather-web-demo`; dùng `--state-dir` cho một bộ dữ liệu riêng. Dùng cùng tùy chọn khi truy xuất tài khoản hoặc dừng.
- **Kịch bản → Phiên mới** đưa trạm về trạng thái ban đầu và có thể dùng ngay trong buổi trình diễn. Trong **Lịch sử**, có thể chuyển về phiên trước; bản ghi chờ của phiên cũ tiếp tục đồng bộ khi đường truyền mở lại.

## Kịch bản trình bày

| Thao tác trong Kịch bản vận hành | Quan sát |
| --- | --- |
| Bắt đầu **Phiên mới**, chọn **60×** và **Bình thường** | Đất khô được xác nhận sau 60 giây mô phỏng. Bơm và van tự mở, lưu lượng và lượng nước tăng. |
| **Chèn một mẫu gió nhiễu** | Nhật ký ghi nhận mẫu bị loại. Bơm đang chạy không đổi trạng thái. |
| Chọn **Gió + mưa + nóng** | Gió và mưa có thể cùng chặn tưới. Quạt vẫn tăng cấp vì nhà màng nóng. Xem quyết định ở **Tự động hóa** và **Cảnh báo**. |
| Chọn **Phục hồi** | Bơm chỉ chạy lại nếu đất còn cần nước, gió/mưa/nước an toàn và hết thời gian chống đóng cắt. Ở 60×, chờ khoảng 2–12 giây thực tùy lượng mưa còn trong cửa sổ 10 phút. Đặt độ ẩm đất ≥60% và đợi xác nhận để thấy trường hợp không tự tưới lại. |
| Chọn lỗi **Máy bơm**, rồi **Không lỗi** | Bơm vẫn khóa sau khi hết lỗi. Khi đủ 60 giây an toàn, bấm **Xác nhận kiểm tra an toàn**. Bơm tiếp tục chờ đủ điều kiện phục hồi. |
| Tắt **LoRaWAN** và **4G**. Bật lại LoRaWAN, rồi 4G | Bản ghi lần lượt chờ tại Trạm, chuyển sang Edge, rồi được xác minh trong ThingsBoard. Trạng thái tại trạm vẫn cập nhật trong mô phỏng mất mạng. |

Có thể để **Tổng quan** và **Kịch bản** ở hai tab trình duyệt. Cả hai đọc trạng thái của cùng một bộ điều khiển; không cần tải lại trang.

## Dữ liệu và kiểm tra

Dashboard dùng widget và trạng thái trang (dashboard states) gốc của ThingsBoard. Các lệnh đi qua API cùng origin, yêu cầu quyền tenant admin của tenant trình diễn. Bơm, van và quạt là các đầu ra ảo của `FARM_WEB_SIM_STATION`. Bản ghi chỉ hiện **Đã xác minh** sau khi mã bản ghi và timestamp xuất hiện trong lịch sử ThingsBoard. Thiết bị trong ThingsBoard lưu timestamp gửi từ trạm ảo; `simulation_seconds` là thời gian logic. Giao diện hiển thị tối đa 160 bản ghi của phiên được chọn và nhật ký hoạt động của phiên đang chạy. Khởi động lại dịch vụ mở phiên mới, giữ lịch sử và hàng đợi. Các liên kết LoRaWAN/4G, mô hình nước và ngưỡng vận hành chỉ phục vụ trình diễn.

```sh
PYTHONPATH=farm-demo/cloud python3 -m unittest discover -s farm-demo/simulation -v
```

Để kiểm thử trên phiên ThingsBoard chạy thật, cài `playwright` và `python -m playwright install chromium` trong môi trường kiểm thử. Bộ kiểm thử sẽ reset và điều khiển phiên đang chạy; dùng riêng một instance kiểm thử.

```sh
python farm-demo/simulation/verify_live.py --evidence /path/to/evidence
```

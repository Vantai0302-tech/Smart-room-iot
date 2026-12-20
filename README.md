# Smart Room IoT

Hệ thống phòng thông minh dùng hai bo mạch để đo môi trường và điều khiển quạt, đèn. Node A gửi dữ liệu trực tiếp cho Node B qua ESP-NOW. Người dùng có thể theo dõi phòng và gửi lệnh qua Dashboard trong mạng nội bộ hoặc qua CoreIOT khi Gateway đang chạy.

[Kiến trúc](#kiến-trúc) · [Cài đặt](#cài-đặt) · [Kiểm tra](#kiểm-tra) · [Xử lý sự cố](#xử-lý-sự-cố)

## Kiến trúc

```mermaid
flowchart LR
    A["Node A · Cảm biến"] -->|ESP-NOW| B["Node B · Điều khiển"]
    B --> D["Quạt và đèn"]
    A -->|Dữ liệu đo| M["Mosquitto · MQTT"]
    B -->|Trạng thái và ACK| M
    M -->|Lệnh| B
    M <--> UI["Dashboard · Streamlit"]
    M <--> G["Gateway · Python"]
    G <-->|Telemetry và RPC| C["CoreIOT"]
    G --> DB[("SQLite · Sự kiện N06")]
    DB --> UI
```

### Node A — Thu thập dữ liệu

[Node A](nodeA/) chạy trên Yolo UNO. Mỗi lần gửi mẫu, firmware chuyển dữ liệu đến Node B qua ESP-NOW và công bố dữ liệu lên MQTT để Dashboard và Gateway sử dụng.

| Thiết bị | Kết nối mặc định | Dữ liệu |
| --- | --- | --- |
| SHT20 qua Modbus RS485 | TX 43, RX 44, DE 8, 9600 baud | Nhiệt độ và độ ẩm |
| BH1750 qua I²C | SDA 11, SCL 12 | Độ rọi (lux) |
| Công tắc từ | GPIO 5 | Cửa đóng hoặc mở |
| Nút nhấn | GPIO 0 | Trạng thái nhấn |

Xem [pins.h](nodeA/include/pins.h) để đổi chân. Mặc định firmware đọc cảm biến thật. Đặt `USE_DHT20` thành `1` nếu dùng DHT20 qua I²C thay cho SHT20.

### Node B — Điều khiển quạt và đèn

[Node B](nodeB/) chạy trên ESP32-S3. Quạt dùng GPIO 4 với mức thấp để bật, đèn dùng GPIO 5 với mức cao để bật. [Bộ xử lý lệnh](nodeB/src/priority_engine.cpp) chọn lệnh có ưu tiên cao nhất cho từng thiết bị theo thứ tự **SAFETY → MANUAL → SCHEDULE → AUTO**.

Khi nhiệt độ còn cập nhật và đạt từ 40 °C, chế độ SAFETY yêu cầu bật quạt. Khi không có lệnh ưu tiên cao hơn, AUTO áp dụng các quy tắc sau.

| Chế độ phòng | Quạt | Đèn |
| --- | --- | --- |
| STUDY | Bật khi trên 30 °C | Bật khi dưới 300 lux |
| SLEEP | Bật khi trên 29 °C | Tắt |
| AWAY | Tắt | Tắt |

Node B vẫn có thể xử lý AUTO khi mất kết nối đám mây nếu còn nhận được dữ liệu cảm biến hợp lệ. Khi dữ liệu quá cũ, AUTO yêu cầu tắt cả hai thiết bị và quy tắc quá nhiệt không còn hiệu lực.

### Gateway và Dashboard

- [Gateway](gateway/src/main.py) kiểm tra dữ liệu đo, gửi lên CoreIOT, chuyển yêu cầu điều khiển từ xa (RPC) xuống MQTT và theo dõi phản hồi của Node B. Gateway ghi sự kiện vào `gateway/src/n06_events.db`.
- [Dashboard N06](gateway/src/n06_dashboard.py) kết nối trực tiếp với MQTT. Giao diện Streamlit hiển thị phòng 3D, số đo và trạng thái thiết bị. Bạn có thể bật, tắt, trả thiết bị về AUTO, xem lịch sử và xuất CSV.

| Chủ đề MQTT | Nội dung |
| --- | --- |
| `smartroom/nodeA/telemetry` | Số đo do Node A gửi |
| `smartroom/nodeB/cmd` | Lệnh gửi đến Node B |
| `smartroom/nodeB/ack` | Phản hồi xử lý lệnh |
| `smartroom/nodeB/state` | Trạng thái thiết bị do Node B báo cáo |
| `smartroom/nodeB/status` | Tình trạng kết nối của Node B |
| `smartroom/nodeB/trace` | Lý do chấp nhận, từ chối hoặc kết thúc lệnh |

## Cài đặt

Các lệnh dưới đây dùng PowerShell trên Windows. Chuẩn bị Git, Python 3.11 hoặc 3.12, PlatformIO CLI (`pio`) và Docker Desktop nếu dùng Mosquitto đi kèm. Kết nối hai bo vào cùng mạng Wi-Fi 2,4 GHz và bảo đảm chúng truy cập được máy chạy broker.

### 1. Tải mã nguồn và cài thư viện

```powershell
git clone https://github.com/Vantai0302-tech/Smart-room-iot.git
Set-Location Smart-room-iot
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r gateway/requirements.txt streamlit plotly pandas tzdata
```

Nếu đã có mã nguồn, bắt đầu ở thư mục chứa `nodeA`, `nodeB` và `gateway`. Mở các terminal tiếp theo tại cùng thư mục này.

### 2. Khởi động MQTT nội bộ

Nếu chưa có broker, chạy Mosquitto bằng cấu hình demo đi kèm.

```powershell
docker compose -f nodeA/gateway/mosquitto/docker-compose.yml up -d
Test-NetConnection 127.0.0.1 -Port 1883
ipconfig
```

Chờ `TcpTestSucceeded` trả về `True`. Ghi lại IPv4 của máy tính trên mạng mà hai bo đang dùng để điền vào `MQTT_HOST`. Địa chỉ `127.0.0.1` trên bo sẽ trỏ về chính bo đó.

> [!IMPORTANT]
> [Cấu hình demo](nodeA/gateway/mosquitto/mosquitto.conf) cho phép truy cập ẩn danh. Chỉ dùng trong mạng thử nghiệm riêng và không mở cổng 1883 ra Internet. Dashboard vẫn yêu cầu nhập đủ hai trường đăng nhập. Nếu dùng broker có xác thực, tạo tài khoản `smartroom` vì Gateway dùng cố định tên này.

### 3. Cấu hình hai bo

Tạo hai tệp riêng trên máy, `nodeA/include/secrets.h` và `nodeB/include/secrets.h`. Dùng mẫu dưới đây cho cả hai, thay các giá trị mẫu theo mạng của bạn. Nếu đã có tệp, chỉ cập nhật các trường cần thiết.

```cpp
#pragma once
#define WIFI_SSID     "TEN_WIFI"
#define WIFI_PASSWORD "MAT_KHAU_WIFI"
#define MQTT_HOST     "192.168.1.10"
#define MQTT_PORT     1883
#define MQTT_USER     "smartroom"
#define MQTT_PASSWORD "MAT_KHAU_MQTT"
```

**Riêng Node A**, thêm dòng sau vào cuối `nodeA/include/secrets.h` để tên chủ đề khớp với Gateway.

```cpp
#define DEVICE_ID "nodeA"
```

Nếu sao chép từ [secrets.example.h](nodeA/include/secrets.example.h), nhớ bổ sung `MQTT_USER` và `MQTT_PASSWORD`. Git đã bỏ qua cả hai tệp `secrets.h`. Không đưa mật khẩu hoặc token thật vào mã nguồn.

### 4. Nạp Node B trước, sau đó nạp Node A

Kết nối Node B với máy tính và chạy trong terminal có lệnh `pio`.

```powershell
pio run -d nodeB -t upload
pio device monitor -b 115200
```

Tìm dòng `Node B STA MAC=...` và ghi lại địa chỉ MAC cùng kênh Wi-Fi. Nhấn Ctrl+C để đóng màn hình Serial. Thay giá trị `NODE_B_STA_MAC` trong [espnow_tx.cpp](nodeA/src/espnow_tx.cpp) bằng địa chỉ vừa đọc. ESP-NOW cần hai bo hoạt động cùng kênh.

Kết nối Node A và chạy các lệnh sau. Nếu máy nhận nhiều cổng, dùng `pio device list` để xác định cổng, thêm `--upload-port COM5` khi nạp và `-p COM5` khi xem Serial, thay `COM5` bằng cổng thực tế.

```powershell
pio run -d nodeA -t upload
pio device monitor -b 115200
```

### 5. Mở Dashboard trong mạng nội bộ

```powershell
.\.venv\Scripts\python.exe -m streamlit run gateway/src/n06_dashboard.py --server.port 8505
```

Mở [http://localhost:8505](http://localhost:8505), nhập tài khoản MQTT và chọn **Đăng nhập**. Với broker demo, dùng `smartroom` và một mật khẩu thử nghiệm khác rỗng. Bạn có thể kiểm tra chức năng nội bộ ngay cả khi chưa cấu hình CoreIOT.

Dashboard mặc định dùng `127.0.0.1:1883` và tệp SQLite cạnh mã nguồn. Có thể đổi bằng biến môi trường `N06_MQTT_HOST`, `N06_MQTT_PORT` và `N06_DB_PATH`. Các biến này chỉ áp dụng cho Dashboard.

### 6. Kết nối CoreIOT qua Gateway (tùy chọn)

Tạo thiết bị trên CoreIOT và lấy access token của thiết bị. Mở một PowerShell khác tại thư mục gốc. Lệnh sau đọc token mà không ghi giá trị vào lịch sử lệnh.

```powershell
$token = Read-Host "CoreIOT access token" -AsSecureString
$env:COREIOT_ACCESS_TOKEN = [System.Net.NetworkCredential]::new("", $token).Password
try {
    .\.venv\Scripts\python.exe gateway/src/main.py
} finally {
    Remove-Item Env:COREIOT_ACCESS_TOKEN
}
```

Khi Gateway hỏi mật khẩu MQTT nội bộ, nhập mật khẩu của tài khoản `smartroom`. Chờ dòng `[COREIOT] Ready` và kiểm tra dữ liệu trên CoreIOT. Gateway dùng `127.0.0.1:1883` cho MQTT nội bộ và `app.coreiot.io:1883` cho CoreIOT. Nếu broker nội bộ nằm trên máy khác, sửa `LOCAL_BROKER` trong [main.py](gateway/src/main.py).

## Kiểm tra

1. Thay đổi ánh sáng trước BH1750 và kiểm tra giá trị lux trên Dashboard.
2. Khi Node B trực tuyến, chọn **Bật** cho đèn. Kiểm tra phản hồi trên `ack`, trạng thái trên `state` và đèn thực tế. MQTT PUBACK chỉ xác nhận broker đã nhận bản tin.
3. Chọn **AUTO** để nhả lệnh thủ công. Trong chế độ STUDY, che cảm biến để độ rọi xuống dưới 300 lux và kiểm tra đèn khi không có lệnh ưu tiên cao hơn.
4. Nếu đang chạy Gateway, mở **Xem lịch sử N06** và thử **Xuất CSV**.

Chạy hai nhóm kiểm thử logic Gateway mà không cần bo mạch.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s gateway/tests -p test_bridge_core.py
.\.venv\Scripts\python.exe -m unittest discover -s gateway/tests -p test_telemetry_validator.py
```

## Xử lý sự cố

| Hiện tượng | Cách kiểm tra |
| --- | --- |
| Bo không kết nối được MQTT | Kiểm tra IP LAN của máy chạy broker, cổng 1883 và quyền truy cập từ mạng nội bộ qua tường lửa. |
| Node B không nhận ESP-NOW | So sánh MAC STA của Node B với cấu hình Node A, kiểm tra kênh Wi-Fi rồi nạp lại Node A nếu đã đổi MAC. |
| Dashboard không có số đo | Kiểm tra `DEVICE_ID` và bản tin `smartroom/nodeA/telemetry`. Dashboard chỉ hiển thị mẫu có `sensor_valid: true`. |
| Quạt không tắt theo lệnh | Kiểm tra nhiệt độ, nguồn lệnh đang ưu tiên và lý do trên `smartroom/nodeB/trace`. |
| Gateway báo `Missing COREIOT_ACCESS_TOKEN` | Đặt biến môi trường trong cùng cửa sổ PowerShell chạy Gateway. |

Để dừng Dashboard và Gateway, nhấn Ctrl+C trong từng terminal. Nếu dùng broker demo, dừng bằng lệnh sau.

```powershell
docker compose -f nodeA/gateway/mosquitto/docker-compose.yml down
```

# AI YouTube Recap — Full-stack local app

Ứng dụng gồm giao diện web và backend FastAPI. Sau khi dán URL YouTube, backend sẽ tải video, lấy phụ đề hoặc nhận dạng giọng nói, tạo kịch bản tóm tắt, tạo giọng đọc, chọn cảnh, render MP4 và cung cấp transcript/SRT.

## Chạy trên Windows

1. Cài **Python 3.11+** và chọn `Add Python to PATH`.
2. Cài FFmpeg:

```powershell
winget install Gyan.FFmpeg
```

3. Nhấp đúp `install.bat` một lần.
4. Nhấp đúp `start.bat`.
5. Trình duyệt mở tại `http://127.0.0.1:8000`.

> Không mở `index.html` trực tiếp. Website cần backend nên phải chạy bằng `start.bat`.

## Chạy trên macOS/Linux

```bash
chmod +x install.sh start.sh
./install.sh
./start.sh
```

Cần cài `ffmpeg` trước, ví dụ `brew install ffmpeg` hoặc `sudo apt install ffmpeg`.

## OpenAI và đa ngôn ngữ

Ứng dụng vẫn chạy khi không có API key: nó dùng thuật toán trích xuất cục bộ để tạo recap. Để tóm tắt tự nhiên và dịch chuẩn sang Việt/Anh/Nhật/Hàn:

1. Sao chép `.env.example` thành `.env` nếu chưa có.
2. Điền:

```env
OPENAI_API_KEY=sk-...
OPENAI_MODEL=gpt-4o-mini
```

Khởi động lại `start.bat`.

## Video không có phụ đề YouTube

Bản mặc định ưu tiên phụ đề có sẵn để cài nhanh. Với video không có phụ đề, cài Whisper local:

```powershell
.venv\Scripts\pip install -r requirements-whisper.txt
```

Lần chạy đầu sẽ tải model Whisper. Có thể đổi model trong `.env`:

```env
WHISPER_MODEL=small
```

## Các chức năng đã kết nối thật

- Tải video YouTube bằng `yt-dlp`.
- Lấy phụ đề YouTube hoặc transcript bằng `faster-whisper`.
- Tóm tắt bằng OpenAI; fallback cục bộ không cần API.
- Tạo giọng đọc bằng Microsoft Edge TTS; nếu dịch vụ TTS không truy cập được, video giữ âm thanh gốc.
- Chọn nhiều cảnh xuyên suốt video và render recap bằng FFmpeg.
- Xuất MP4, TXT và SRT.
- Theo dõi tiến độ từ frontend.
- Lưu lịch sử bằng SQLite và xóa cả bản ghi lẫn file.
- Giao diện responsive theo mẫu dark-purple.

## Cấu trúc

```text
server.py                  FastAPI + pipeline xử lý
index.html/styles.css      Frontend
app.js                     API client, polling, lịch sử, tải file
data/jobs/                 File video và artifact đã tạo
data/recaps.db             SQLite
requirements.txt           Phụ thuộc mặc định
requirements-whisper.txt   Phụ thuộc nhận dạng giọng nói local
```

## Lưu ý vận hành và bản quyền

Chỉ xử lý video mà bạn sở hữu hoặc được phép tải và tái sử dụng. YouTube có thể giới hạn tải xuống, yêu cầu cookie hoặc thay đổi cơ chế truy cập. `yt-dlp` nên được cập nhật thường xuyên:

```powershell
.venv\Scripts\python -m pip install -U yt-dlp
```

Ứng dụng này phù hợp để chạy local/MVP. Khi triển khai công khai cần thêm đăng nhập, hàng đợi Redis/Celery, giới hạn dung lượng, chống SSRF, quét file, object storage và cơ chế cấp quyền.


.venv\Scripts\activate
python server.py
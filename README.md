# Multi Roblox Launcher

Một app nhỏ, tách ra từ RobloxVNCookieTool, dùng để mở nhiều cửa sổ Roblox Player cùng lúc.
Chỉ dùng thư viện chuẩn của Python 3.10+ nên không cần `pip install`.

## Chạy
```
python multi_roblox.py
```
Hoặc nhấp đúp vào `run.bat` để chạy mà không hiện cửa sổ console.

## Dùng
- **Danh sách tài khoản** (bảng bên trái): giữ Ctrl hoặc Shift khi click để chọn 1 hay nhiều tài khoản.
  Ngoài ra có các nút **Chọn hết** và **Bỏ chọn**, phím Esc để bỏ chọn, phím Delete để xóa.
  - Khi có tài khoản được chọn: mỗi tài khoản mở 1 cửa sổ đã đăng nhập. Ô Số cửa sổ bị tắt.
  - Khi không chọn tài khoản nào: mở N cửa sổ không đăng nhập, N lấy theo ô Số cửa sổ.
  - Cột **Trạng thái** hiện kết quả của từng tài khoản, ví dụ `Đã mở 14:32:10` hoặc `Lỗi: ...`.
- **+ Thêm cookie**: dán cookie, mỗi dòng 1 cookie, hoặc nhấn **Từ file...**. Nhận các dạng
  `cookie`, `user:cookie`, `user:pass:cookie`. App kiểm tra từng cookie, lấy username,
  rồi lưu vào `cookies.txt`. Nếu thêm trùng tài khoản thì cookie mới sẽ thay cookie cũ.
- **Xóa**: xóa các tài khoản đang được chọn.
- **Auto check v2**: bật cờ này, chọn tài khoản và nhập Place ID, rồi bấm Mở Roblox. App sẽ:
  1. Mở từng tài khoản vào thẳng game có Place ID đó.
  2. Tìm cửa sổ game của từng tài khoản rồi theo dõi cửa sổ đó khoảng 90 giây (đổi bằng `AUTO_WATCH`).
  3. Nếu hiện bảng check human có nút **"Press and hold"** hoặc **"Nhấn và giữ"**, app tự đưa
     cửa sổ lên trước và nhấn giữ chuột thật 10 giây, thử tối đa 8 lần. Phần này lấy từ hàm
     `wait_human_check` trong `D:\Project\Roblox\ocr_click.py`, được viết lại trong `human_check.py`.
  4. Khi đã vào game, app chờ 3 giây (`IN_GAME_WAIT`), tắt game rồi làm tiếp với tài khoản sau.
     Các tài khoản được chạy lần lượt, nên không cần bật Multi.
     App coi là đã vào game khi chụp 3 lần liền mà không thấy bảng check, màn hình đang tải,
     màn hình chính của app hay hộp lỗi.
  5. Kết quả hiện ở cột Trạng thái, ví dụ `Đã qua check, vào game ✓`, `Vào game, không có check ✓`,
     `Check chưa qua ✗` hoặc `Lỗi vào game: Disconnected ✗`. Nếu một tài khoản bị lỗi hoặc quá 90 giây
     chưa vào được game, app vẫn tắt game rồi chuyển sang tài khoản tiếp theo.
  - Đang chạy thì nút Mở đổi thành **⏹ Dừng**. Bấm vào đó để dừng.
  - Tính năng này cần cài thêm: `pip install -r requirements.txt` (pillow, winocr).
    Các tính năng khác vẫn chạy được khi chưa cài.
  - Vì nhấn giữ bằng chuột thật, nếu nhiều cửa sổ cùng bị check thì app xử lý lần lượt từng cửa sổ.
    Trong lúc đó không động vào chuột.
- **AU_REG**: chọn Số cửa sổ rồi bấm **Play**. App mở thêm cửa sổ không đăng nhập cho đủ số đó,
  sau đó tự chạy chuột. Nếu đã đủ cửa sổ thì chạy chuột luôn. Mỗi cửa sổ Roblox có chữ cần bấm và nhịp bấm riêng. App dùng OCR tìm chữ đó rồi bấm chuột thật vào.
  - **F8**: rê chuột lên một nút trong Roblox rồi bấm F8 để lưu chữ của nút đó cho cửa sổ đó.
    Cũng có thể nhập tay, hoặc bấm **Quét chữ** rồi chọn trong danh sách.
  - Lần đầu chưa có chữ cần bấm thì Play chỉ mở cửa sổ. Lưu chữ xong bấm Play lại, các lần sau chỉ cần Play.
  - **F10**: giống nút Play / Dừng. Mỗi cửa sổ tự chờ chữ hiện ra và chạy theo nhịp riêng, chỉ lúc bấm mới lần lượt.
  - Cửa sổ có chữ cần bấm mà bị thu nhỏ thì tới lượt bấm app tự hiện lại. Muốn ẩn hẳn thì bấm F10 dừng trước.
  - Cấu hình lưu theo số cửa sổ (#1, #2...). Cần cài `pip install -r requirements.txt`.
- **Place ID**: để trống thì mở màn hình chính của app. Có số thì vào thẳng game đó. Chỉ có tác dụng khi đăng nhập bằng cookie.
- **Multi Roblox**: khi bật, app giữ `ROBLOX_singletonMutex` để nhiều client chạy được cùng lúc.
  Cần bật trước khi mở cửa sổ Roblox đầu tiên. Nếu Roblox đang chạy, app sẽ hỏi có đóng nó trước không.
- **Số cửa sổ**: số cửa sổ Roblox Player sẽ mở. Khi tắt Multi thì chỉ mở 1 cửa sổ.
- **Delay**: số giây chờ giữa hai lần mở cửa sổ.
- Để app chạy suốt thời gian dùng multi, vì đóng app là tắt multi.
- Các thiết lập được lưu trong `settings.ini`, đặt cạnh file script.

## Build exe (tùy chọn)
```
pip install pyinstaller
pyinstaller --onefile --noconsole --name MultiRoblox multi_roblox.py
```

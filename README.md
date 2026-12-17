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

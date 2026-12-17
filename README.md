# Multi Roblox Launcher

Một app nhỏ, tách ra từ RobloxVNCookieTool, dùng để mở nhiều cửa sổ Roblox Player cùng lúc.
Chỉ dùng thư viện chuẩn của Python 3.10+ nên không cần `pip install`.

## Chạy
```
python multi_roblox.py
```
Hoặc nhấp đúp vào `run.bat` để chạy mà không hiện cửa sổ console.

## Dùng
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

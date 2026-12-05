# GuildBid: web quản lý bid vật phẩm theo ngày

Bản web (ưu tiên điện thoại) của file Google Sheet "Quản lý bid".

- **Người chơi**: mở `https://bid.xaibk.org`, xem danh sách bid hôm nay (và ngày mai nếu admin đã mở trước), thêm bid của mình, sửa hoặc xoá bid **do chính mình tạo**. Không cần đăng nhập.
- **Admin**: mở `https://bid.xaibk.org/admin` để mở hoặc khoá ngày, sửa thông báo, thêm/sửa/xoá bid bất kỳ, xem thống kê theo nick và theo vật phẩm, xuất CSV, quản lý danh sách guild và vật phẩm.
- **Tự động** mở ngày mới theo giờ cài đặt, có tuỳ chọn mở trước ngày mai.
- **Đồng bộ Google Sheet** (tuỳ chọn): bật khi `config/config.json` có mục `google` và có file service account.

## Cấu trúc

```
app.py                     Flask app (API + scheduler + sync Google Sheet)
templates/                 index.html (người chơi), admin.html, base.html
static/                    app.css, common.js, index.js, admin.js
config/config.example.json cấu hình mẫu → copy thành config/config.json
data/bid.db                SQLite, tự tạo khi chạy lần đầu
```

## Cài và chạy

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp config/config.example.json config/config.json   # rồi sửa admin_password, ...
python app.py                                       # chạy ở 0.0.0.0:5123
```

Cloudflare Tunnel trỏ `bid.xaibk.org → http://localhost:5123` là xong. App phục vụ ở đường dẫn gốc `/`.

> Chỉ chạy **1 process**. Scheduler và sync chạy bằng thread nền, nên nếu chạy nhiều worker thì chúng sẽ bị nhân đôi. Nếu dùng gunicorn: `gunicorn -w 1 --threads 8 -b 0.0.0.0:5123 app:app`.

## Các mục trong `config/config.json`

| Khoá | Ý nghĩa |
|---|---|
| `admin_password` | Mật khẩu trang `/admin`. **Bắt buộc đổi.** Có thể đặt bằng biến môi trường `ADMIN_PASSWORD` thay vì ghi vào file. |
| `secret_key` | Để trống thì app tự sinh và lưu vào `data/secret.key`. |
| `cookie_secure` | `true` khi chạy qua https (Cloudflare). Nếu thử ở `http://localhost` thì đặt `false`, không thì không đăng nhập admin được. |
| `auto_create`, `auto_create_hour` | Tự mở ngày mới từ giờ này trở đi (giờ Việt Nam). |
| `precreate_tomorrow` | Mở trước luôn ngày mai. |
| `default_notice` | Thông báo mặc định cho ngày mới. |
| `max_bids_per_nick` | Số bid tối đa mỗi nick mỗi ngày (`0` = không giới hạn). Admin không bị giới hạn. |
| `cutoff_hour` | Hạn chót bid trong ngày (mặc định `21`). Từ 21:00 của ngày D, người chơi không thêm / sửa bid ngày D được nữa, nhưng vẫn xoá (rút) được bid của mình. Admin không bị giới hạn. `0` = tắt. |
| `google` | Xem phần Google Sheet bên dưới. Xoá mục này nếu không cần đồng bộ. |

Các giá trị auto, giờ, thông báo, giới hạn chỉ là **mặc định ban đầu**. Sau đó admin sửa trên tab **Cài đặt**, giá trị được lưu trong database.

## Không đăng nhập mà vẫn "chỉ người tạo mới xoá được"

Lần đầu mở web, mỗi trình duyệt được cấp một **mã thiết bị** ngẫu nhiên, lưu trong cookie httpOnly và có hạn 5 năm. Mỗi bid lưu kèm mã băm của mã đó.

- Trình duyệt có đúng mã thì được sửa và xoá bid đó. Trình duyệt khác chỉ xem được, không có nút Sửa/Xoá, và server cũng từ chối nếu gọi API trực tiếp.
- Admin sửa và xoá được tất cả.
- **Lưu ý**: mở link trong **Zalo** (trình duyệt nhúng) và trong **Chrome/Safari** là 2 trình duyệt khác nhau, có 2 mã khác nhau. Người chơi vào nút **Thiết bị** ở góc trên để sao chép mã từ trình duyệt này và dán sang trình duyệt kia.
- Nếu xoá dữ liệu trình duyệt hoặc đổi máy, người chơi sẽ mất quyền sửa bid cũ. Lúc đó admin sửa hoặc xoá giúp.

Cách này đủ cho một guild, nhưng không phải bảo mật tuyệt đối: ai có được mã thiết bị của người khác thì sửa được bid của người đó.

## Lịch sử bid bị xoá

Mỗi lần có bid bị xoá, dù người tạo tự xoá hay admin xoá, app lưu lại một bản ghi gồm: nick, Zalo, vật phẩm, ngày bid, giờ tạo, giờ xoá, ai xoá (Người tạo / Admin), và có xoá sau hạn chót hay không. Admin xem ở tab **Đã xoá**, lọc được theo ngày bid hoặc tìm theo nick / vật phẩm, và bấm **Khôi phục** nếu bị xoá nhầm. Bid khôi phục vẫn thuộc về người tạo cũ.

## Danh sách guild và vật phẩm (autocomplete bắt buộc)

- Ô **Nick Ingame** và **Tên vật phẩm** chỉ nhận giá trị có trong danh sách. Gõ có dấu hay không dấu đều tìm được.
- **Zalo Name** tự điền theo nick.
- Một nick không bid trùng một vật phẩm trong cùng ngày (cả web lẫn database đều chặn).
- **Trùng vật phẩm với người khác**: ngay khi chọn món, form đã cảnh báo ai đang bid món đó và Zalo của họ. Khi bấm Thêm, mặc định sẽ **bị chặn**, kèm lời nhắc liên hệ Zalo @người-đang-bid để thương lượng. Chỉ khi người chơi tick "Tôi xác nhận vật phẩm này có N món" thì mới bid tiếp được. Bid đó được gắn nhãn **nhiều món** trong danh sách.
- Danh sách luôn sửa ở tab **Danh sách** trên trang admin: mỗi người một dòng `Nick | Zalo`, mỗi vật phẩm một dòng. Nếu bật Google Sheet, app ghi đè danh sách này xuống sheet **GuildInfo** / **ItemInfo**.

## Đồng bộ Google Sheet

1. Làm theo phần Service Account ở trên: tạo service account, bật **Google Sheets API**, tải file JSON key về.
2. Lưu file key thành `config/service_account.json`.
3. Mở Google Sheet, bấm **Share**, thêm email `client_email` của service account với quyền **Editor**.
4. Lấy ID của sheet (phần giữa `/d/` và `/edit` trong URL), dán vào `google.spreadsheet_id`.
5. Khởi động lại app. Vào **/admin → Cài đặt → Google Sheet** để xem trạng thái.

Cách đồng bộ hoạt động (**một chiều: web → Sheet**, app không bao giờ đọc dữ liệu từ Sheet về):

- **Web là dữ liệu chính.** Mỗi khi có bid mới hoặc có sửa/xoá, sau khoảng 10 giây app ghi lại toàn bộ vùng `A5:C` của sheet ngày tương ứng. Sheet ngày đặt tên `dd-MM-yyyy`, cùng bố cục với bản Apps Script.
- Sheet ngày chưa có thì app tự tạo, có header màu và thông báo.
- Những gì sửa tay trong vùng bid trên Sheet **sẽ bị ghi đè**. Coi Sheet là bản để xem và xuất.
- Mất mạng hoặc hết quota thì app tự thử lại, không mất dữ liệu (dữ liệu nằm trong SQLite).

### Dùng chung với bản Apps Script cũ

- Nên **tắt** "Tự động tạo sheet" của Apps Script (menu Quản lý bid → Tắt tự động), vì web đã tự mở ngày. Nếu Apps Script lỡ tạo sheet ngày trước thì web vẫn dùng lại sheet đó, chỉ không sửa được dòng thông báo vì header bị khoá.
- Dropdown, tô đỏ dòng trùng và thống kê bên Apps Script vẫn chạy bình thường trên dữ liệu web ghi vào.
- Không cho thành viên sửa Sheet nữa: chuyển quyền share của họ sang **Viewer** và gửi link web thay thế.

## Ghi chú

- Dữ liệu nằm trong `data/bid.db`. Muốn sao lưu thì copy file này (nên copy khi app đang tắt, hoặc dùng `sqlite3 data/bid.db ".backup backup.db"`).
- Biến môi trường: `PORT`, `ADMIN_PASSWORD`, `SECRET_KEY`, `BID_CONFIG` (đường dẫn config khác), `BID_DATA` (thư mục data khác), `APP_DEBUG=0` (tắt log request).

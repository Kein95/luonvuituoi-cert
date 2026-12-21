# Hướng dẫn người dùng cuối

Cách sử dụng ba giao diện mà một cổng đã triển khai hiển thị. Tài liệu không kèm ảnh chụp màn hình; các trang đều là HTML đơn giản, dễ tiếp cận, không có yếu tố thương hiệu nào ngoài các biến CSS bạn cấu hình.

## Ai nên đọc trang này

- **Người nhận** (học viên, thí sinh, người được khen thưởng): xem phần [Cổng học viên](#cong-hoc-vien).
- **Người vận hành** (ban tổ chức, admin khóa học): xem phần [Trang quản trị](#trang-quan-tri).
- **Bên thứ ba** (nhà tuyển dụng, trường học, bất kỳ ai cần xác thực chứng chỉ): xem phần [Trang xác thực](#trang-xac-thuc).

Nếu bạn là lập trình viên đang triển khai cổng, hãy bắt đầu tại [quickstart.md](quickstart.md).

## Cổng học viên

URL: `https://<cong-cua-ban>/`

### Tra cứu chứng chỉ

1. Form được cố định theo giá trị `student_search.mode` của bản triển khai (không có danh sách thả xuống để đổi chế độ):
   - **`name_dob_captcha`** (mặc định): số báo danh (SBD) + họ tên + ngày sinh, sau đó giải CAPTCHA dạng toán.
   - **`name_sbd_captcha`**: số báo danh (SBD) + họ tên, sau đó giải CAPTCHA dạng toán.
   - **`sbd_phone`**: số báo danh (SBD) + 4 chữ số cuối số điện thoại trong hồ sơ; không có CAPTCHA nhưng vẫn bị giới hạn tần suất.
2. Điền các trường hiển thị. Việc so khớp tên không phân biệt dấu (`Nguyễn` khớp với `nguyen`). Khi có trường ngày sinh, làm theo định dạng trong placeholder (`DD-MM-YYYY` theo mặc định).
3. Nếu có CAPTCHA dạng toán, hãy giải. Bấm **Làm mới** nếu các con số bị mờ.
4. Bấm **Tìm kiếm**. Nếu tìm thấy kết quả khớp, trang sẽ hiển thị nút **Tải chứng chỉ**.

### Tải về

Bấm **Tải chứng chỉ**. Trình duyệt lưu file PDF với tên `<project-slug>-<round>-<subject>-<sbd>.pdf`. Dấu tiếng Việt trong tên file tải xuống được gửi kèm `filename*` UTF-8 theo RFC 5987 và một bản dự phòng ASCII, nên trình duyệt hiện đại giữ nguyên dấu. Nếu cổng này bật xác thực QR, file PDF sẽ nhúng mã QR đã ký liên kết tới trang Xác thực; bất kỳ ai quét mã đều được chuyển thẳng đến kết quả xác thực.

### Khắc phục sự cố

| Triệu chứng | Nên thử cách gì |
| --- | --- |
| "Không tìm thấy" dù bạn đã đăng ký | Kiểm tra lại chính tả của tên (không bắt buộc dấu, nhưng lỗi đánh máy thì có ảnh hưởng). Xác nhận đúng định dạng ngày sinh. Thử chế độ tra cứu khác nếu có. |
| "Quá nhiều lần thử" | Đợi hết khoảng thời gian chờ hiển thị trên màn hình (thường 60 giây). Giới hạn tần suất tính theo IP và session; việc tải lại trang không đặt lại bộ đếm. |
| CAPTCHA cứ báo sai | Làm mới CAPTCHA. Mỗi CAPTCHA chỉ dùng được một lần; gửi hai lần mà không làm mới thì lần thứ hai sẽ thất bại. |
| Bắt đầu tải nhưng file 0 byte | Server gặp lỗi khi render. Hãy liên hệ ban tổ chức; đây là lỗi template hoặc font ở phía họ, không phải lỗi của bạn. |

## Trang quản trị

URL: `https://<cong-cua-ban>/admin`

Truy cập yêu cầu tài khoản admin. Có ba chế độ đăng nhập; cấu hình `admin.auth_mode` của bản triển khai quyết định bạn thấy chế độ nào:

- **password**: đăng nhập bằng email và mật khẩu của tài khoản admin lưu trong cơ sở dữ liệu cổng (`admin_users`). Không bao giờ triển khai với placeholder `ADMIN_DEFAULT_PASSWORD=change-me`; chế độ production sẽ từ chối khởi động khi giá trị này còn đó.
- **otp**: nhập email, nhận mã 6 số rồi dán lại. Mã hết hạn sau 5 phút.
- **magic_link**: nhập email, nhận một liên kết bấm một lần là vào. Liên kết hết hạn sau 15 phút và chỉ dùng được một lần.

Session lưu trong `sessionStorage` và hết hạn theo TTL của JWT (mặc định 8 giờ). Đóng tab trình duyệt đồng nghĩa với đăng xuất.

### Tra cứu học viên (chế độ admin)

Chỉ tìm theo **SBD**; tra cứu admin bỏ qua cơ chế so khớp tên không phân biệt dấu của học viên. Kết quả hiển thị các trường học viên đã khai báo trong `data_mapping` (từ dòng SQLite) cùng danh sách chứng chỉ khả dụng. Mỗi lần tra cứu admin đều được ghi vào activity log.

### Cập nhật hồ sơ

Trang admin có sẵn chỉ đọc đối với hồ sơ học viên: giao diện gồm đăng nhập, tra cứu theo SBD và (với `super-admin`) hai công tắc bật/tắt tra cứu/tải công khai. Muốn cập nhật hồ sơ học viên, hãy chạy lại `lvt-cert ingest` (upsert idempotent theo SBD) thay vì sửa trực tiếp trên trình duyệt.

### Theo dõi vận chuyển

Nếu `features.shipment.enabled` là true, người vận hành quản lý vận chuyển qua CLI `lvt-cert shipment` / `lvt-cert import-shipments` hoặc các endpoint `/api/admin/shipments/*` đã xác thực (nhập hàng loạt từ carrier, thêm/liệt kê/hủy bản nháp, xuất file). Trang admin có sẵn không có form shipment.

Người nhận tra cứu trạng thái vận chuyển trên cổng học viên qua thẻ vận chuyển được CAPTCHA bảo vệ, xác nhận danh tính bằng họ tên hoặc 4 chữ số cuối số điện thoại. Chỉ `features.shipment.public_fields` (cùng trạng thái và thời điểm cập nhật) được trả về.

### Đăng xuất

Bấm **Đăng xuất** trên thanh tiêu đề. JWT bị xóa khỏi `sessionStorage` và một bản ghi thu hồi phía server được lưu vào KV denylist (`POST /api/admin/logout`). Ngay cả khi ai đó sao chép được token, các request sau đó vẫn thất bại.

## Trang xác thực

URL: `https://<cong-cua-ban>/certificate-checker`

### Xác thực một QR blob

Ba cách đến trang này:

1. **Quét QR** trên chứng chỉ in: URL mở ra với `?blob=<...>` được điền sẵn, trang tự gửi và kết quả hiện ngay.
2. **Bấm liên kết QR** trong PDF số: theo cùng luồng tự gửi như trên.
3. **Dán blob thủ công**: hữu ích khi người nhận chỉ gửi chuỗi blob (ví dụ qua email). Dán vào ô văn bản rồi bấm **Xác thực**.

### Đọc kết quả

- **Hợp lệ** (badge xanh): chữ ký khớp với khóa công khai của cổng, payload đúng cấu trúc, và nếu có cấu hình TTL (`features.qr_verify.max_age_seconds`) thì chứng chỉ chưa hết hạn. Bên dưới badge là tên người nhận, round, kết quả và ngày cấp.
- **Bị can thiệp** (badge đỏ): chữ ký không hợp lệ. Có thể QR đã bị sửa, blob bị hỏng khi truyền, hoặc chứng chỉ được ký bởi một cổng khác. Không nên công nhận chứng chỉ này là thật.
- **Hết hạn** (badge vàng): chữ ký hợp lệ nhưng TTL đã qua. Chứng chỉ từng là thật nhưng ban tổ chức đặt thời hạn ngắn (ví dụ thư mời học bổng). Hãy yêu cầu người nhận một bản mới.

### Trang xác thực KHÔNG làm gì

- Không truy vấn cơ sở dữ liệu học viên của cổng. Việc xác thực hoàn toàn dựa trên mật mã: khóa công khai được nhúng sẵn trong trang để kiểm tra chữ ký. Bạn có thể xác thực blob ngoại tuyến một khi trang đã tải xong.
- Không xác nhận trạng thái hiện tại của người nhận (đang học, đã tốt nghiệp, bị thu hồi). QR chỉ là một bản chụp tại thời điểm cấp.
- Không tiết lộ dữ liệu nào ngoài những gì đã ký vào payload, thường chỉ gồm tên, round, kết quả và ngày cấp. Các trường riêng tư (ngày sinh, điện thoại, email) không bao giờ nằm trong QR.

## Lưu ý riêng tư cho người nhận

- CAPTCHA, OTP và magic link token đều chỉ dùng một lần. Nếu bạn gửi form hai lần, lần thứ hai sẽ thất bại; đây là điều cố ý.
- Mỗi truy vấn tra cứu của bạn bị giới hạn tần suất theo IP. Cổng có ghi lại các lần tra cứu (không ghi nội dung) để phát hiện lạm dụng.
- QR trên chứng chỉ chỉ chứa những trường mà ban tổ chức chọn để ký. Mã này được ký chứ không được mã hóa, nên bất kỳ ai cũng có thể đọc các trường bằng cách giải mã blob. Nếu không muốn trường nào bị công khai qua QR, hãy yêu cầu ban tổ chức loại nó khỏi `features.qr_verify.payload_fields`.

## Báo lỗi

Phát hiện lỗi trong hành vi của cổng? Hãy liên hệ ban tổ chức. Nếu bạn là ban tổ chức và nghi ngờ có lỗi trong toolkit, xem file `SECURITY.md` ở gốc repo để biết đầu mối liên hệ về threat model, hoặc mở issue tại repo.

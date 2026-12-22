# Kế hoạch triển khai portal mùa mới

Checklist vận hành cho một mùa giải mới của LUONVUITUOI-CERT. Mỗi bước đều có
lệnh kiểm chứng; làm tuần tự từ trên xuống, không bỏ qua bước dry-run hay đối
soát số liệu.

## 0. Nguyên tắc cố định

- **Năm/mùa nằm trong config và dữ liệu**, không hardcode năm, label mùa hay
  danh sách học viên vào code/seed. Đổi mùa = đổi `cert.config.json`, roster và
  label round; không sửa code.
- **Zero-leak**: không commit `.env`, khóa riêng, DB thật, roster thật hoặc ảnh
  chụp chứa thông tin thật. Demo/test chỉ dùng dữ liệu tổng hợp
  (`lvt-cert seed`, `examples/demo-academy`).
- **Không ghi đè DB khi chưa backup**: luôn chạy `lvt-cert ingest --dry-run`,
  rồi backup, rồi mới ghi; `--replace` chỉ chạy khi file có 0 dòng lỗi.
- **Không deploy cây bẩn**: commit + push trước; không deploy zip cũ hoặc working
  tree chưa commit.

## 1. Scaffold và cấu hình

```bash
lvt-cert init ./portal-mua-2027 --name "TÊN MÙA 2027" --slug ten-mua-2027 --locale vi --non-interactive
cd portal-mua-2027
mkdir -p templates assets/fonts data
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -e /duong-dan/LUONVUITUOI-CERT/packages/core -e /duong-dan/LUONVUITUOI-CERT/packages/cli
```

Sửa `cert.config.json` theo đúng các khóa của `CertConfig`:

- `project`: tên, slug, locale (`en`/`vi`), branding.
- `rounds`: mỗi round có `id` duy nhất, `label`, `table`, `pdf`; số page PDF phải
  khớp `subjects[].db_col` + `results`.
- `subjects` + `results`: mã môn, tên, cột DB và bảng `result -> page_number`.
- `data_mapping`: `sbd_col`, `name_col`, `dob_col`, `school_col`, `grade_col`,
  `phone_col`, `extra_cols` phải khớp đúng header của roster.
- `layout` + `fonts`: tọa độ, font key và đường dẫn TTF tương đối.
- `student_search.mode` (`name_dob_captcha` | `name_sbd_captcha` | `sbd_phone`),
  `admin.auth_mode` (`password` | `otp_email` | `magic_link`), `admin.roles`.
- `features`: `qr_verify`, `shipment`, `otp_email`, `gsheet_log`, `kv_backend`.

Kiểm tra config ngay (lỗi schema sẽ chặn tại đây):

```bash
python -c "from luonvuitoi_cert.config import load_config; load_config('cert.config.json')"
```

Nếu sửa Pydantic models của toolkit, chạy lại `python scripts/export_schema.py`
và test `packages/core/tests/test_schema_export.py` để `cert.schema.json` không lệch.

## 2. Template, font và khóa QR

1. Đặt PDF template vào `templates/` đúng đường dẫn `rounds[].pdf`; kiểm tra thứ
   tự page khớp bảng `results`.
2. Đặt TTF vào `assets/fonts/`; font phải có glyph tiếng Việt. Boot từ chối chạy
   khi font được khai báo thiếu glyph của bảng chữ cái locale; lúc render, ký tự
   font không hỗ trợ sẽ báo lỗi thay vì in ô trống. Font ship sẵn có giấy phép
   SIL OFL, phủ đầy đủ tiếng Việt; nguồn gốc ghi trong `README.md` của thư mục
   `assets/fonts/`.
3. Bật QR thì chạy `lvt-cert gen-keys` (khóa riêng tạo mode `0600`) và khai báo
   `features.qr_verify.public_key_path` / `private_key_path`; **không commit
   `private_key.pem`**, chỉ ship public key.
4. Nếu dùng logo/branding, dùng URL `https://` hoặc asset tương đối an toàn.

## 3. Roster và ingest

Trước tiên chạy khói bằng dữ liệu tổng hợp:

```bash
lvt-cert seed --count 20 --seed 42 --output data/students.xlsx
lvt-cert ingest data/students.xlsx --dry-run --max-reasons 50
lvt-cert ingest data/students.xlsx
lvt-cert ingest data/students.xlsx    # lần 2 phải added=0 updated=0 unchanged=20
```

Sau đó mới dùng roster thật (không đưa file thật vào repo/test):

```bash
# Backup DB trước khi ghi dữ liệu thật
cp data/<project-slug>.db data/<project-slug>.db.$(date +%Y%m%d-%H%M%S).bak

lvt-cert ingest /duong-dan/roster.xlsx --dry-run --max-reasons 50
# Đọc kỹ: to add / to update / unchanged / invalid; invalid > 0 thì sửa file trước.

lvt-cert ingest /duong-dan/roster.xlsx
lvt-cert ingest /duong-dan/roster.xlsx    # xác nhận idempotent: added=0
```

Quy tắc đối soát:

- **Upsert mặc định**: `after = before + added`; chạy lại cùng file phải
  `added=0 updated=0`. Dòng đã đổi chỉ cập nhật cột thay đổi.
- **`--replace`**: chỉ khi `invalid=0`. Lệnh in backup note và
  `before=<n> deleted=<n> inserted=<n> after=<n>`; bắt buộc `deleted == before`
  và `after == inserted`. Không tự backup nên phải backup trước.
- **Dòng lỗi**: lệnh trả exit code khác 0 và in lý do từng dòng; ở chế độ
  upsert, các dòng hợp lệ vẫn được ghi. Sửa roster rồi chạy lại (idempotent).
- **Đa tiến trình**: SBD có unique index nên hai lần ghi đồng thời không tạo
  bản ghi trùng; vẫn không chạy hai lệnh `--replace` song song.
- Muốn khôi phục: dừng dịch vụ, chép file `.bak` về `data/<project-slug>.db`,
  khởi động lại và chạy lại `ingest --dry-run` để xác nhận 0 khác biệt.

## 4. Môi trường, secret và tài khoản admin

```bash
cp .env.example .env     # .env phải nằm trong .gitignore
python -c "import secrets; print('JWT_SECRET=' + secrets.token_urlsafe(48))"
python -c "import secrets; print('ADMIN_DEFAULT_PASSWORD=' + secrets.token_urlsafe(24))"
```

Thiết lập tối thiểu cho production:

- `CERT_ENV=production` (hoặc `VERCEL_ENV=production` trên Vercel).
- `JWT_SECRET` ≥ 32 byte, không phải placeholder `change-me...`.
- `ADMIN_DEFAULT_PASSWORD` là mật khẩu thật, không phải `change-me`.
- `PUBLIC_BASE_URL` = origin thật (chặn Host-header injection cho magic-link/QR);
  `ALLOWED_ORIGINS` = danh sách origin cụ thể.
- `TRUST_PROXY_HEADERS=1` **chỉ khi** sau reverse proxy (ghi đè hoặc nối thêm
  `X-Forwarded-For`; app chỉ tin hop ngoài cùng bên phải) và app không truy cập
  trực tiếp; `FORCE_HSTS=1` **chỉ khi** TLS được terminate ở proxy.
- `KV_BACKEND=upstash` hoặc `vercel-kv` nếu `WEB_CONCURRENCY > 1`; với `local`
  giữ `WEB_CONCURRENCY=1`.
- `otp_email` / `magic_link`: đặt `RESEND_API_KEY` + `CERT_EMAIL_FROM` (hoặc
  `RESEND_FROM_ADDRESS`). `gsheet_log`: `GSHEET_WEBHOOK_URL` phải `https://...`.
- Debug (`CERT_DEBUG`, `FLASK_DEBUG`, `DEBUG`) phải tắt trong production.

Tạo tài khoản admin đầu tiên trong DB của portal (không commit mật khẩu):

```bash
python -c "from luonvuitoi_cert.auth import Role, create_admin_user; create_admin_user('data/<project-slug>.db', email='admin@example.org', role=Role.SUPER_ADMIN, password='<mat-khau-manh>')"
```

Kiểm tra boot guard thất bại đúng cách (phải in danh sách cấu hình vi phạm và
thoát khác 0):

```bash
CERT_ENV=production JWT_SECRET=change-me ADMIN_DEFAULT_PASSWORD=change-me \
  python -c "from pathlib import Path; from luonvuitoi_cert_cli.server import build_app; build_app(Path('cert.config.json'), Path('.'))"
```

Sau đó chạy lại với `.env` thật (không placeholder, không debug) — app phải khởi
động được.

## 5. Build, deploy và rollback

1. Trong repo toolkit, chạy gate đầy đủ trước khi push:
   `pytest -ra --tb=short`, `ruff check packages scripts`,
   `ruff format --check packages scripts`,
   `mypy packages/core/luonvuitoi_cert packages/cli/luonvuitoi_cert_cli`,
   `mkdocs build --strict`.
2. Commit + push, deploy từ commit sạch (không deploy cây bẩn hoặc zip cũ).
3. Docker: `docker compose build && docker compose up -d`; mount project
   (`cert.config.json`, `templates/`, `assets/fonts/`, `data/`), kiểm tra
   `curl -f http://127.0.0.1:8000/health`. Chạy `lvt-cert ingest` trên volume DB
   thật sau khi deploy nếu chưa nhập.
4. Vercel: làm theo `docs/deploy-vercel.md`; nhớ SQLite `/tmp` là ephemeral, phải
   nhập lại roster hoặc dùng storage bền vững theo tài liệu trước khi mở công
   khai.
5. Rollback: giữ image/commit trước đó. Khi cần khôi phục dữ liệu, dừng dịch vụ,
   thay DB bằng bản `.bak` gần nhất, rồi deploy lại image cũ.

## 6. Xác minh sau deploy

Chụp screenshot bằng trình duyệt thật (Playwright), không chỉ unit test:

- **Desktop 1440px + mobile 390px**, cả locale `vi` và `en`: `/`, `/admin`,
  `/certificate-checker`.
- Tra cứu bằng dữ liệu kiểm thử (không dùng học viên thật) → tải PDF → kiểm tra
  header `Content-Disposition` có `filename*=UTF-8''...` và bản ASCII fallback;
  tên file tiếng Việt (gồm `Đ`/`đ`) không vỡ encoding.
- Quét QR trên PDF → trang xác thực hiển thị đúng kết quả; thử blob bị sửa để
  chắc chắn báo invalid.
- Đăng nhập admin (`super-admin`), tra cứu SBD, bật/tắt feature gate công khai;
  kiểm tra `POST /api/admin/logout` thu hồi token.
- Nếu bật shipment: nhập carrier bằng `lvt-cert import-shipments <file>` (mặc
  định là dry-run, không ghi DB; chỉ thêm `--commit` mới ghi); kiểm tra thẻ vận
  chuyển trên cổng học viên (CAPTCHA + tên/4 số cuối điện thoại).
- Mở DevTools: không lỗi console/CSP, không tràn ngang ở 390px; lưu screenshot
  và kết quả kiểm tra làm bằng chứng (không đưa ảnh chụp dữ liệu thật vào repo).

## 7. Bài học đã mã hóa thành quy tắc

- Năm mùa chỉ đổi bằng config/roster, không sửa code hay seed.
- Dry-run trước, backup trước `--replace`, in đúng `before/deleted/inserted/after`,
  và chứng minh idempotent bằng lần chạy thứ hai (`added=0`).
- Boot production fail-fast khi placeholder/short `JWT_SECRET`, placeholder
  `ADMIN_DEFAULT_PASSWORD`, hoặc debug bật; development chỉ cảnh báo.
- SBD có unique index và upsert chịu được hai lần ghi đồng thời; không chạy hai
  `--replace` song song.
- Mọi đường tải file tiếng Việt phải test `Đ`/`đ` + dấu đầy đủ qua RFC 5987 và
  encode được latin-1.
- Deploy từ commit đã push, không dùng zip cũ; xác minh bằng screenshot browser
  desktop + 390px ở cả `vi`/`en`.
- Dữ liệu thật không vào repo, test hay screenshot công khai.

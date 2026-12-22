# Deploy với Docker

Hãy tự host khi bạn muốn dùng SQLite lưu trữ bền vững thay vì phải xoay xở với `/tmp` tạm thời của Vercel, hoặc khi môi trường deploy không có serverless Python runtime.

## Image có sẵn

Root repo cung cấp sẵn `Dockerfile`, cài core engine cùng gunicorn và serve ứng dụng Flask trên port 8000. Phù hợp cho production quy mô nhỏ: một gunicorn worker mặc định xử lý khoảng 30 req/s trên phần cứng giá rẻ.

```bash
docker build -t my-portal:latest .
```

## Runtime

```bash
docker run --rm -p 8000:8000 \
  -e CERT_ENV=production \
  -e JWT_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  -e ADMIN_DEFAULT_PASSWORD="$(python -c 'import secrets; print(secrets.token_urlsafe(24))')" \
  -e PUBLIC_BASE_URL="https://mycerts.example" \
  -e ALLOWED_ORIGINS="https://mycerts.example" \
  -e TRUST_PROXY_HEADERS=1 \
  -e FORCE_HSTS=1 \
  -v "$(pwd)/data:/app/project/data" \
  -v "$(pwd)/private_key.pem:/app/project/private_key.pem:ro" \
  my-portal:latest
```

### Checklist env

| Tên | Tại sao |
|-----|---------|
| `CERT_ENV` | Đặt `production` cho bản deploy. Boot guard sẽ từ chối khởi động nếu `JWT_SECRET` còn placeholder/quá ngắn, `ADMIN_DEFAULT_PASSWORD` còn placeholder, hoặc biến debug đang bật; thông báo liệt kê từng cấu hình vi phạm. |
| `JWT_SECRET` | Bắt buộc. Tối thiểu 32 byte; không có fallback. |
| `ADMIN_DEFAULT_PASSWORD` | Không được để placeholder `change-me` ở production. |
| `PUBLIC_BASE_URL` | Ghim magic-link + URL QR. |
| `ALLOWED_ORIGINS` | CORS whitelist; thu hẹp từ `*` khi biết origin front-end. |
| `TRUST_PROXY_HEADERS=1` | Chỉ bật khi có reverse proxy Nginx/Caddy như mô tả bên dưới. Nếu không có proxy ghi đè `X-Forwarded-For`, hãy để `0`; nếu không, client có thể giả mạo IP và vượt qua rate limit. |
| `FORCE_HSTS=1` | Bật khi reverse proxy đã terminate TLS. |
| `WEB_CONCURRENCY` | Mặc định `1` (xem `Dockerfile`). Với `KV_BACKEND=local`, startup sẽ raise khi `WEB_CONCURRENCY > 1` vì local file KV không an toàn khi chạy đa tiến trình; hãy chuyển sang `upstash` hoặc `vercel-kv` trước khi tăng worker. |
| `GSHEET_WEBHOOK_URL` | Tùy chọn. Phải `https://…`. |

### Volume mount

- `data/`: SQLite lưu trữ bền vững và (tùy chọn) local KV store, tồn tại qua các lần restart container.
- `private_key.pem`: khóa ký QR. Không bao giờ bake vào image.

### User container

Image chạy as non-root `app:app` (system UID/GID). Nếu bind-mount `data/` từ host, đảm bảo directory writable bởi UID đó (`chown $(id -u):$(id -g) data/` trên host work vì Docker daemon map host UID 1:1 mặc định).

## Healthcheck

`/health` trả `{"ok": true}` không ghi KV, không đọc DB, không chạm rate-limit. Healthcheck Dockerfile + compose probe mỗi 30s.

## docker-compose

`docker-compose.yml` ở root repo là điểm khởi đầu tốt. Đặt `.env` bên cạnh và chạy `docker compose up -d`. Mount project directory (config + templates + fonts) dưới `/app/project`; entrypoint đọc `cert.config.json` từ đó.

## Sau reverse proxy

Gunicorn nói HTTP plain; đặt Caddy hoặc Nginx phía trước để terminate TLS. Đoạn
Nginx dưới đây chỉ hợp lệ khi đi kèm `TRUST_PROXY_HEADERS=1`: khi đó ứng dụng
bật Werkzeug `ProxyFix(x_for=1)`, chỉ tin hop `X-Forwarded-For` ngoài cùng bên
phải — địa chỉ mà `$proxy_add_x_forwarded_for` nối thêm từ client kết nối — và
key rate limit + IP audit theo địa chỉ đó; các giá trị bên trái do client tự gửi
bị bỏ qua. Không đặt `TRUST_PROXY_HEADERS=1` thì limiter key theo IP của proxy
(chung một bucket). Đừng bật cờ này khi ứng dụng có thể bị truy cập trực tiếp,
vì client trực tiếp có thể giả mạo entry ngoài cùng bên phải.

```nginx
location / {
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_pass http://127.0.0.1:8000;
}
```

## Backup

Dừng container (hoặc dùng lệnh `.backup` SQLite trên DB đang live), tar up `data/`, và ship off-host. DB là artifact stateful duy nhất.

## Scale

Container mặc định chạy một gunicorn worker; thêm worker sẽ không share memory. Giữ `WEB_CONCURRENCY=1` với `KV_BACKEND=local`. Nếu cần scale, chuyển sang KV backend dùng chung (`upstash` hoặc `vercel-kv`) và điều chỉnh `ALLOWED_ORIGINS` cho phù hợp:

- Rate limit + token CAPTCHA/OTP/magic-link dùng một lần sống trong KV backend cấu hình; `local` chỉ an toàn cho một tiến trình.
- SQLite tuần tự hóa các lần ghi theo từng file database, đủ nhanh cho thao tác admin trong một worker; không trỏ nhiều container vào cùng một file SQLite trên network filesystem.
- FontRegistry là per-process, nên worker thêm chỉ re-register fonts ở request đầu.

Nếu vượt quá khả năng của SQLite (khoảng vài trăm lượt ghi mỗi giây), hãy chuyển data layer sang Postgres; pattern repository trong `luonvuitoi_cert.storage` là điểm thay đổi nhỏ gọn để gắn backend mới.

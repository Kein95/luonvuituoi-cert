# End-user guide

How to use the three surfaces a deployed portal exposes. Screenshots are omitted because pages are plain, accessible HTML with no brand chrome beyond your configured CSS variables.

## Who reads this

- **Recipients** (students, participants, awardees): see section [Student portal](#student-portal).
- **Operators** (competition staff, training admins): see section [Admin panel](#admin-panel).
- **Third parties** (employers, schools, anyone verifying a certificate): see section [Certificate-Checker](#certificate-checker).

If you are a developer deploying the portal, start at [quickstart.md](quickstart.md) instead.

## Student portal

URL: `https://<your-portal>/`

### Look up your certificate

1. The form is fixed by the deploy's `student_search.mode` config setting (there is no mode dropdown):
   - **`name_dob_captcha`** (default): registration number (SBD) + full name + date of birth, then solve the math CAPTCHA.
   - **`name_sbd_captcha`**: registration number (SBD) + full name, then solve the math CAPTCHA.
   - **`sbd_phone`**: registration number (SBD) + last four digits of the phone number on file; no CAPTCHA, still rate-limited.
2. Fill the fields shown. Name matching is accent-tolerant (`Nguyễn` matches `nguyen`). When a date of birth field appears, follow the placeholder format (`DD-MM-YYYY` by default).
3. If a math CAPTCHA is shown, solve it. Click **Refresh** if the numbers are unreadable.
4. Press **Search**. If a match is found, the page reveals a **Download certificate** button.

### Download

Click **Download certificate**. The browser saves a PDF named `<project-slug>-<round>-<subject>-<sbd>.pdf`. Vietnamese diacritics in a download name are sent with an RFC 5987 UTF-8 `filename*` plus an ASCII fallback, so modern browsers preserve them. If QR verification is enabled on this portal, the PDF embeds a signed QR linking to the Certificate-Checker page, so anyone scanning it lands on the verify result directly.

### Troubleshooting

| Symptom | What to try |
| --- | --- |
| "Not found" but you are registered | Check name spelling (diacritics optional, but typos matter). Confirm DOB format. Try an alternate search mode if available. |
| "Too many attempts" | Wait the displayed cooldown (usually 60 s). Rate limit is per-IP + per-session; reloading the page does not reset it. |
| CAPTCHA keeps rejecting | Refresh the CAPTCHA. Each CAPTCHA is single-use; submitting twice without a refresh fails the second time. |
| Download starts but file is 0 bytes | The server rendered an error. Contact the organizer; this is a template / font issue on their side, not yours. |

## Admin panel

URL: `https://<your-portal>/admin`

Access requires an admin account. Three login modes exist; the deploy's `admin.auth_mode` decides which one you see:

- **password**: email + password of an admin account stored in the portal database (`admin_users`). Never deploy the shipped `ADMIN_DEFAULT_PASSWORD=change-me` placeholder; production mode refuses to boot while it is set.
- **otp**: enter email, receive a 6-digit code, paste it back. Code expires in 5 minutes.
- **magic_link**: enter email, receive a one-click link. Link expires in 15 minutes and is single-use.

Sessions persist in `sessionStorage` and expire after the JWT TTL (default 8 hours). Closing the browser tab logs you out.

### Student lookup (admin mode)

Search by **SBD** (registration number) only; admin search bypasses the student-facing accent-tolerant name match. Results show the mapped student fields from the SQLite row, plus the available certificates. Every admin search is recorded in the activity log.

### Record updates

The bundled admin page is read-only for student records: it exposes sign-in, SBD lookup, and (for `super-admin`) the public lookup/download feature toggles. Update student records by re-running `lvt-cert ingest` (idempotent upsert by SBD) rather than editing rows in the browser.

### Shipment tracking

If `features.shipment.enabled` is true, operators manage shipments through the `lvt-cert shipment` / `lvt-cert import-shipments` CLI commands or the authenticated `/api/admin/shipments/*` endpoints (bulk carrier import, draft add/list/cancel/export). The bundled admin page does not include a shipment form.

Recipients then look up shipment status on the student portal via the CAPTCHA-protected shipment card, confirming identity with their full name or the last four phone digits. Only `features.shipment.public_fields` (plus status and update time) are returned.

### Sign out

Click **Sign out** in the header. The JWT is cleared from `sessionStorage` and a server-side revocation is recorded in the KV denylist (`POST /api/admin/logout`). Even if someone copies the token, subsequent requests fail.

## Certificate-Checker

URL: `https://<your-portal>/certificate-checker`

### Verify a QR blob

Three ways to land on this page:

1. **Scan the QR** on a printed certificate → URL opens with `?blob=<...>` pre-filled → page auto-submits → verdict shows immediately.
2. **Click the QR link** in the digital PDF → same auto-submit flow.
3. **Paste the blob manually**. This is useful when the recipient sent you just the blob string (e.g. via email). Paste into the textarea, click **Verify**.

### Reading the verdict

- **Valid** (green badge): signature verifies against the portal's public key, the payload is structurally correct, and if a TTL was configured (`features.qr_verify.max_age_seconds`), the certificate has not expired. Below the badge: the recipient name, round, result, and issue date.
- **Tampered** (red badge): signature does not verify. Either the QR was altered, the blob was corrupted in transit, or the certificate was signed by a different portal. Do not accept the certificate as genuine.
- **Expired** (amber badge): signature is valid but the TTL has elapsed. The certificate was genuine but the organizer flagged it as short-lived (e.g. scholarship offers). Ask the recipient for a fresh copy.

### What the checker does NOT do

- It does not hit the portal's student database. Verification is purely cryptographic: the public key embedded in the page validates the signature. You can verify a blob offline once the page has loaded.
- It does not confirm the recipient's current status (enrolled, graduated, revoked). The QR was a snapshot at issue time.
- It does not reveal any data beyond what was signed into the payload, typically just name + round + result + issue date. Private fields (DOB, phone, email) are never in the QR.

## Privacy notes for recipients

- The CAPTCHA, OTP, and magic-link tokens are single-use. If you submit a form twice, the second submission will fail; this is intentional.
- Your search queries are rate-limited per-IP. The portal logs search attempts (not the content of the search) for abuse detection.
- The QR on your certificate contains only the fields the organizer chose to sign. It is signed, not encrypted, so anyone can read the fields by decoding the blob. If you do not want a field to be publicly readable from the QR, ask the organizer to exclude it from `features.qr_verify.payload_fields`.

## Report issues

Found a bug in the portal behavior? Contact the organizer. If you are the organizer and suspect a bug in the toolkit itself, see the `SECURITY.md` file at the repo root for the threat-model contact, or open an issue at the repo.

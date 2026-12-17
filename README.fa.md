# smartprocess_navatel — راهنمای فارسی

> **وضعیت: پیش‌انتشار و بدون مجوز.** نسخه ۱.۱.۵ روی یک استک خصوصی آزمون شده است.
> مجوز پروژه هنوز انتخاب نشده و فایل `LICENSE` وجود ندارد؛ برنامه `UNLICENSED` گزارش
> می‌کند. تا تکمیل چک‌لیست انتشار در [docs/development.md](docs/development.md)، مخزن را
> منتشر نکنید و مشارکت بیرونی نپذیرید.

یکپارچه‌سازی مرکز تلفن Navatel (Navaphone) با **Frappe CRM** و **ERPNext Desk**.

## چه کاری انجام می‌دهد

- هر تماس provider دقیقاً یک `CRM Call Log` می‌سازد؛ Ringing، Answer و Hangup همان رکورد
  را به‌روز می‌کنند.
- Timeline، تماس مجدد، ضبط مکالمه و اعلان تخصیص، روی همان رکورد.
- تماس ورودی در دو حالت:
  - **تلفن IP**: تلفن رومیزی زنگ می‌خورد و مرورگر فقط اعلان اطلاعاتی نشان می‌دهد.
  - **WebRTC**: مرورگر ثبت می‌شود و پنجره با «پاسخ» و «رد تماس» نمایش داده می‌شود.
- شماره‌گیر شناور، دفترچه تلفن مرکزی و دکمه «تماس» روی رکوردها.
- دسترسی به `CRM Call Log` بر اساس مالک/نقش محدود می‌شود.
- تطبیق دوره‌ای CDR (پیش‌فرض خاموش).

هیچ فایلی از Frappe، ERPNext یا CRM تغییر نمی‌کند؛ همه‌چیز با hookهای رسمی است.

## پیش‌نیازها

| مورد | توضیح |
| --- | --- |
| Frappe Framework | v16 |
| Frappe CRM | **الزامی** (`required_apps`) |
| ERPNext | اختیاری؛ برای فرم‌های طرف حساب و Desk |
| Python | `>=3.14` (طبق `pyproject.toml`) |
| HTTPS | برای WebRTC الزامی |
| حساب Navatel | API Base URL، Token، Tenant، کلید Webhook، داخلی‌ها |

سایتی که CRM ندارد، این اپ را نمی‌پذیرد.

## نصب کوتاه

```bash
cd frappe-bench
bench get-app <repository-url> --branch <tag>
bench --site <site> install-app smartprocess_navatel
bench --site <site> migrate
bench --site <site> clear-cache
```

راهنمای کامل: [docs/installation.md](docs/installation.md)

## پیکربندی کوتاه

1. **Navatel Settings**: `enabled`، `api_base_url`، `api_token`، `tenant`،
   `default_country_code`، `crm_base_url`.
2. Webhook را فعال کنید و کلید را در PBX ثبت کنید.
3. برای هر کارمند یک **Navatel User Mapping** بسازید: داخلی، نام کاربری/رمز SIP،
   `device_mode` و یک شماره خروجی پیش‌فرض.
4. با دکمه‌های «تست / بررسی» وضعیت API، Webhook، SIP و WebRTC را ببینید.
5. یک تماس آزمایشی بگیرید و Call Log و Popup را بررسی کنید.

تنظیمات کامل: [docs/configuration.md](docs/configuration.md)

## نکته مهم Realtime

ماژول به nginx یا تنظیمات سایت دست نمی‌زند. میزبان باید:

- مسیر `/socket.io` را با **Host و Origin هم‌نام** پروکسی کند؛
- هدر `X-Frappe-Site-Name` را بفرستد؛
- اگر احراز هویت داخلی به دامنه عمومی نمی‌رسد، **هر دو** کلید `webserver_host` و
  `webserver_port` را تنظیم کند.

جزئیات و نمونه: [docs/realtime.md](docs/realtime.md)

## تست‌ها

```bash
# JavaScript (بدون Frappe؛ برای تست‌های Playwright نیاز به Chromium)
node smartprocess_navatel/tests/js/notice_lifecycle.mjs
node smartprocess_navatel/tests/js/scope_checkboxes.mjs
node smartprocess_navatel/tests/js/dialer_layout.mjs
node smartprocess_navatel/tests/js/notice_layout.mjs
node smartprocess_navatel/tests/js/overlay_layout.mjs
node smartprocess_navatel/tests/js/portability_guard.mjs

# Python: فقط روی Site آزمایشی
ruff check .
bench --site <test-site> run-tests --app smartprocess_navatel
```

تست‌های Python روی سایت دارای داده واقعی اجرا نشوند.

## محدودیت‌های شناخته‌شده

- نسخه‌های Frappe/ERPNext: فقط v16 بررسی شده است.
- CRM الزامی است؛ نصب بدون CRM پشتیبانی نمی‌شود.
- مسیر WebRTC با تماس واقعی SIP در نسخه ۱.۱.۳ تأیید نشده است.
- چند Site روی یک Bench: از نظر کد بررسی شده، اما اجرای واقعی چند‌سایتی تست نشده است.

فهرست کامل: [docs/compatibility.md](docs/compatibility.md)

## مجوز

مجوز انتخاب نشده است. `app_license = "UNLICENSED"` و فایل `LICENSE` وجود ندارد.
JsSIP نسخه ۳.۱۳.۸ (MIT) به‌صورت vendored همراه است.

## مستندات

[نصب](docs/installation.md) · [پیکربندی](docs/configuration.md) ·
[معماری](docs/architecture.md) · [Realtime](docs/realtime.md) ·
[Webhook](docs/webhooks.md) · [WebRTC](docs/webrtc.md) ·
[سازگاری](docs/compatibility.md) · [عیب‌یابی](docs/troubleshooting.md) ·
[استقرار](docs/deployment.md) · [توسعه](docs/development.md) ·
[امنیت](SECURITY.md) · [مشارکت](CONTRIBUTING.md)

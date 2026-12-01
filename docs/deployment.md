# Deployment Guide

Deploy on Linux with PostgreSQL, a Python WSGI server, and a reverse proxy.
The project does not include Docker, Redis, or Celery. Gunicorn is included as
the WSGI server dependency.

## Deploy

1. Install Python 3.12+, PostgreSQL, `uv`, and a TLS-terminating proxy.
2. Create a production `.env` with a strong secret, `DJANGO_DEBUG=False`,
   production hosts, database credentials, the real Zibal merchant, and the
   Kavenegar key. Set a public `ZIBAL_CALLBACK_URL`.
3. Initialize the application:

   ```bash
   uv sync
   uv run python manage.py migrate
   uv run python manage.py collectstatic
   uv run python manage.py createsuperuser
   ```

4. Run the WSGI server (Gunicorn is a project dependency; `uv sync` already
   installs it), for example:

   ```bash
   uv run gunicorn config.wsgi:application --bind 127.0.0.1:8000 --workers 3
   ```

6. Proxy HTTPS traffic to Django. Serve `/static/` from `STATIC_ROOT` and
   `/media/` from `MEDIA_ROOT`, including `media/designs/` custom-design
   images (kept for historical orders; the custom-design intake is disabled
   by default via `CUSTOM_DESIGN_ENABLED=False`).
7. Set `DJANGO_TRUSTED_PROXY_IPS` to the comma-separated IPs/CIDRs of direct
   proxy peers (default: `127.0.0.1/32,::1/128`). Configure that proxy to
   overwrite `X-Real-IP` with the socket peer address; never append or pass
   through a client-provided value. Django only trusts this header when
   `REMOTE_ADDR` is one of those configured proxy peers, then sets `REMOTE_ADDR`
   to the validated client IP. Forward `X-Forwarded-Proto` as usual. This makes
   the OTP per-IP throttle use proxy-derived client addresses without trusting
   spoofed headers from other peers.
8. Before accepting payment-initiation requests, configure at least one active
   delivery method in Django Admin under **Delivery methods**. Set its stable
   code, name, price delta in Toman, and active status. Order creation does not
   require a method, but payment initiation requires an active method and
   rejects inactive or unknown codes.

## Verify and maintain

Test OTP, profile completion, order creation, payment verification, callback
redirects, and Admin login. Keep database and `media/` backups together because
orders reference uploaded files. Payment verification is server-side and
idempotent; SMS failures do not roll back a successful payment.

Monitor **Payments** in Django Admin with the **Needs reconciliation** filter.
The flag identifies additional gateway-confirmed charges for already paid or
closed orders and payments whose verified amount does not match the order.
Review and reconcile or refund these manually; the application does not issue
automatic refunds. Additional successful charges do not send another order-paid
SMS.

Customer payment SMS uses Kavenegar. Administrator payment SMS is sent to
`ADMIN_PHONE_NUMBER` when it is configured; unset, it is skipped with a log
warning.

Schedule expired-token cleanup:

```bash
uv run python manage.py flushexpiredtokens
```

Schedule `expire_payments` every few minutes. It verifies each expired payment
session with Zibal and only then fails a confirmed unpaid attempt and its
`pending` order, so a customer who paid at the last moment is still recorded as
paid. A `--dry-run` flag lists what would be processed without changing
anything:

```cron
*/5 * * * * cd /path/to/mimo-shop && uv run python manage.py expire_payments >> /var/log/mimo-shop/payment-expiry.log 2>&1
```

Schedule order and OTP cleanup once per day. Order cleanup removes an idle
`pending` cart after 24 hours and an idle `failed` order after 30 days, and it
only removes them when nothing in the order can represent money: every payment
attempt must be failed, without a `needs_reconciliation` flag, without a
`paid_at`, and either without a numeric Zibal track id or with a verify result
of `202`. An order holding a pending attempt, a reconciliation flag, a recorded
payment, or any other gateway answer is kept indefinitely - together with its
payment history - for staff to reconcile or refund in Django Admin. Cleanup
also deletes the custom-design image files of the orders it removes, and never
touches paid, cancelled, processing, shipped, or delivered orders. OTP cleanup
removes codes whose `expires_at` timestamp is more than 24 hours old, keeping
recently expired codes available for that retention window. For example, add
these cron entries, replacing the path with the application directory:

```cron
0 3 * * * cd /path/to/mimo-shop && uv run python manage.py cleanup_orders >> /var/log/mimo-shop/order-cleanup.log 2>&1
15 3 * * * cd /path/to/mimo-shop && uv run python manage.py cleanup_otps >> /var/log/mimo-shop/otp-cleanup.log 2>&1
```

Order retention can be overridden for a one-off run with `--pending-hours`
and `--failed-days`, and `--dry-run` lists every decision - deleted, kept, and
why - without changing anything. Monitor cleanup logs (each removed order is
recorded with its order number and payment attempts, each kept order with the
evidence that kept it), failed payments, database growth, and media health.
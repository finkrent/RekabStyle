# Frontend Integration Guide

This how-to guide covers browser integration. There is no official frontend in
the repository.

## Local proxy

Use a dev proxy so the SPA calls the API on its own origin:

```js
export default {
  server: {
    proxy: {
      "/api": { target: "http://127.0.0.1:8000", changeOrigin: true },
      "/media": { target: "http://127.0.0.1:8000", changeOrigin: true },
    },
  },
};
```

Refresh and sign-up cookies are `SameSite=Strict`. Credentials are enabled for
localhost ports 3000, but same-origin proxying is still recommended.

## Authentication

1. Request an OTP at `/accounts/request-otp/`.
2. Verify it at `/accounts/verify-otp/`.
3. Store the returned access token in memory only.
4. For a new phone, complete registration in the same browser session. Send
   the national ID together with `terms_accepted: true` — do this only when the
   Website Rules and Regulations checkbox is checked, because the backend
   rejects sign-up without it. The response includes a new `access` token and
   sets the refresh cookie, so no separate sign-in step is needed. The backend
   records which rules version the customer accepted; `GET /accounts/profile/`
   reports it under `terms_acceptance`, so you can re-prompt when the published
   version changes.
5. Send `Authorization: Bearer <access>` on protected requests.

Include `credentials: "include"`. On startup refresh once. On a `401`, refresh
once and retry once; a second `401` ends the session. The refresh token is
httpOnly and cannot be read by JavaScript.

Money fields are Decimal strings in Toman. Parse them for arithmetic or display;
never convert them to Rial.

## Requests

### Catalog

`GET /products/` returns 8 products per page. Follow the returned `next` URL
(it keeps the `?subcategory=`/`?q=` filters) and treat `next: null` as the
last page; `?page_size=` is not supported. `GET /products/{id}/` returns an
`options` array — the active attributes of the product's reference
subcategory. `select` options carry `choices` (each with a `price_delta`
added to the product price); `text` options carry `"price_delta": "0"` and
your own `value`. Products assigned to several subcategories need an
explicit `?subcategory=<id>` on the detail call.

When the list is filtered by `?subcategory=<id>`, the same `options` array is
returned once at the top level of the paginated response, next to `results` —
options belong to the subcategory and are shared by all its products, never
inside individual products. The key is absent from unfiltered and search
listings. Do not preselect any option on the product detail page: the
customer must pick the required options themselves (`"required": true` marks
them) before proceeding. The admin-configured default choice carries
`"price_delta": "0"` and the product price is quoted for that default, so
display the product price as-is until a choice is selected.

#### When to call `GET /products/{id}/` (options caching)

A customer who reaches a product **through a subcategory** already has
everything to show the product detail page: `GET /products/?subcategory=<id>`
carries the product grid in `results` and the option controls in the
top-level `options` (and `GET /subcategories/{id}/` embeds both as well).
Cache them and reuse — do **not** call `GET /products/{id}/` from this flow.

Call `GET /products/{id}/` only when the product is reached **outside** a
subcategory context, where no options were cached — for example after a
search (`GET /products/?q=...`), from best-sellers, a category listing, or a
deep link / page refresh. Remember the options depend on the subcategory: use
an explicit `?subcategory=<id>` when the product belongs to several.

Product lists, subcategory details, and best-seller lists include unavailable
products. When `is_active` is `false`, render the product card as unavailable
(for example, gray it out) and disable its purchase controls. The backend
rejects checkout for inactive products even if a client submits one. Product
lists and subcategory details already place unavailable products after the
available ones (newest first inside each group), so render `results` in the
returned order; best-seller lists keep their curated position order instead.

### Checkout (normal, JSON)

Load `GET /delivery-methods/` on the finalization screen so the customer can
choose how the order will be delivered. Order creation itself only submits
items, options, and the address; the returned `total_price` is the item
subtotal. Delivery is submitted with the payment request in the next step.

```js
const order = await api("/orders/", {
  method: "POST",
  body: JSON.stringify({
    items: [
      {
        product_id: 15,
        quantity: 2,
        subcategory_id: 2,
        selected_options: [
          { option_key: "car_type", choice_key: "offroad" },
          { option_key: "car_model", value: "پژو ۲۰۷" },
        ],
      },
    ],
    address_id: 3,
  }),
});
// order.total_price -> item subtotal, before delivery
```

`option_key`/`choice_key` are the stable string keys from the product detail
`options`; ids are not part of the API. `subcategory_id` and
`selected_options` are optional; required attributes (per the product detail
response) must all be submitted. Do not submit delivery with this request.

### Cart updates

To change a pending order without creating a new one, send
`PATCH /orders/{id}/` with the full `items` list (same shape as checkout):
include an item to add it or change its quantity, omit it to remove it. The
response is the updated order. Only pending orders without a custom design or a
pending payment attempt can be edited. If an attempt is pending, verify or
resolve it before changing items; the backend returns `400` and leaves the order
unchanged. The delivery method is locked by payment initiation, so changing it
requires a new order.

### Custom design (multipart)

Currently disabled on the backend (`CUSTOM_DESIGN_ENABLED=False`): the design
fields are ignored, so a plain JSON checkout is enough. The reference below
applies once `CUSTOM_DESIGN_ENABLED=True` is set on the backend.

Custom design requires `FormData`. Do not set `Content-Type` manually:

```js
const form = new FormData();
form.append("items", JSON.stringify([{ product_id: 1, quantity: 2 }]));
form.append("address_id", "3");
form.append("custom_design_product_ids", JSON.stringify([1]));
form.append("custom_design_description", "Print my logo on the front");
form.append("images", file);
await api("/orders/", { method: "POST", body: form });
```

Send one to three JPEG, PNG, or WEBP files, each at most 5 MiB. Selected items
receive the configured surcharge, 30 percent by default. The server is the
source of truth for prices and validation.

## Orders

`GET /orders/` returns paginated summaries with `id`, `order_number`, `status`,
`total_price`, `delivery_method_name`, `payment_status`,
`payment_expires_at`, and `created_at`. Fetch
`GET /orders/{id}/` for items, options, shipping, delivery, payment status, and
custom design details. Superuser list responses additionally include
`customer_full_name`.

While `payment_status` is `pending`, the order is locked and its
`payment_expires_at` is the end of that window. Show the order in the orders
section with a "resume payment" action (see Payments); do not offer item
editing, item removal, or a different delivery method for it, and reset the
customer's cart. If the customer wants different products, they place a new
order instead. After the window lapses the backend verifies the attempt with
Zibal; a confirmed unpaid attempt turns the order `failed`, so offer "order
again" rather than "resume" for failed orders.

## Payments

1. After the customer chooses a delivery method, initiate payment with
   `POST /payments/initiate/` and
   `{ "order_id": order.id, "delivery_method": "express" }`.
   The response `amount` is the final total including delivery.
2. Preserve `track_id` and redirect the full page to `payment_url`.
3. Let Zibal redirect to the backend callback; the callback does not replace
   the original track ID.
4. Confirm with `POST /payments/verify/` and the preserved `track_id` before
   displaying success.

If initiation reports an existing pending attempt (`"resumed": true`), do not
create another session: redirect to the returned `payment_url` again. Resuming
never extends `payment_expires_at` and never changes the delivery method or the
amount. A gateway request failure marks that attempt as failed and allows
another initiation.

A session lasts `PAYMENT_PENDING_TIMEOUT_SECONDS` (30 minutes by default). Once
`payment_expires_at` has passed the customer may still resume it, but a
scheduled backend task then verifies the attempt with Zibal and only closes
sessions that are really unpaid; that marks the payment and its pending order
`failed`. A payment made at the last moment is still recorded as `success`, so
always keep verifying with `POST /payments/verify/` until the backend reports a
final state.

The callback query is not proof of payment. Verification is server-side,
amount-checked, and idempotent. A verified unsuccessful payment changes the
order status to `failed`; the failed order remains visible until scheduled
cleanup removes it after 30 days. Cleanup never removes an order that still has
a pending payment attempt or a payment flagged for reconciliation, so an
unfinished or captured charge never disappears.

Zibal always receives the account's mobile number and national ID as `mobile`
and `nationalCode`. The customer must use a payment card associated with the
same national code; Zibal can reject the payment when they do not match.

## Errors

`400` means validation or payment failure, `401` means missing/expired access,
`403` means forbidden account or sign-up state, `404` means missing or foreign
resource, `409` means duplicate registration data, `429` means OTP limiting,
`502` means Zibal failure, and `503` means OTP SMS failure.
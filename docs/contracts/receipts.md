# Receipts: API contract

Customer receipts for posted payments and revenue. The backend issues them, freezes what they say,
renders the customer copy (one template, English or Kiswahili) and keeps every copy it serves with
its SHA-256. The frontend only displays: the receipt modal shows the backend's own preview page,
and the customer gets the backend's stored PDF.

All routes are under `/api/finance`, need a session, and are scoped to the session's tenant: a
receipt of another tenant answers 404, exactly like one that does not exist.

## Statuses (closes BR-024)

`status` is one of exactly these two values, sent as written:

| Value | Meaning |
|---|---|
| `ISSUED` | The receipt stands. Its copies read as a normal receipt. |
| `VOIDED` | The receipt was cancelled (`POST .../void`). It is kept, never deleted; its copies carry a VOID banner with the voided date. The reason is kept in the receipt record and audit trail only; it is never printed. |

This is the complete set. A new value is a contract change: it is announced here (and in the
frontend-impact note of the change) before any receipt carries it, so the app can add its English
and Kiswahili strings first.

## Endpoints

| Method and path | Who | What |
|---|---|---|
| `POST /transactions/<transaction_id>/receipt` | FARMER, FARM_HAND (`role_required`) | Issues the receipt of a posted payment or revenue, or returns the existing one (idempotent). 200 with the receipt. |
| `GET /receipts/<receipt_id>` | `finance.receipt.view` | The receipt (fields below). Audited `VIEWED`. |
| `GET /receipts/<receipt_id>/preview` | `finance.receipt.view` | The customer copy as an HTML page: the page the PDF is printed from. Audited `PREVIEWED`. |
| `GET /receipts/<receipt_id>/pdf` | `finance.receipt.view` | The customer copy as a PDF download. Audited `DOWNLOADED`, or `SHARED` with `?purpose=share`. |
| `POST /receipts/<receipt_id>/void` | FARMER (`role_required`) | Body `{"void_reason": "..."}` (required). Voids an ISSUED receipt (a VOIDED one is returned unchanged); 422 otherwise. 200 with the receipt. |
| `GET /receipts/<receipt_id>/audit` | FARMER (`role_required`) | `{"items": [{id, action, performed_by, ip_address, details, created_at}]}`, oldest first. |

`finance.receipt.view` answers exactly as `role_required(FARMER, FARM_HAND)` did on these routes
(recorded in `tests/fixtures/access_matrix.json`): by default the farm owner (single farm or
cooperative member), ADMIN and FARM_ADMIN; any other farm role (FARM_HAND included, whose default
pages lack finance) once the owner grants it the finance page; nobody whose finance page was
removed; never the platform admin. The session's `capabilities` lists it exactly when allowed.

### Language (`preview` and `pdf`)

`?lang=en` or `?lang=sw`. Without it (or with another value) the backend uses the best match of
`Accept-Language`, then English. Users have no stored language yet (Phase 5 adds
`preferred_language`), so the app sends its own language as `lang`. The response says which it
used in `Content-Language`.

### `GET /receipts/<id>/preview`

`200 text/html; charset=utf-8`, the complete page (inline CSS, no script, no external resource;
images, if any, are `data:` URIs). Rendered from the same view and template as the PDF; printing
it gives the stored PDF byte for byte.

Headers:

- `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; sandbox`
- `Cache-Control: private, no-cache` and an `ETag`: send `If-None-Match` to get `304` while
  nothing changed. A void (or a template change) changes it.
- `Vary: Authorization, Cookie, Accept-Language`, `X-Content-Type-Options: nosniff`.

### `GET /receipts/<id>/pdf`

`200 application/pdf`, as an attachment named `Receipt <receipt_number> – <farm name>.pdf`
(characters unsafe in file names become spaces; sent as RFC 5987 `filename*` because of the en
dash). `Cache-Control: private, no-store`.

Which copy is served:

- ISSUED, English: the original, made when the receipt was issued (unless it was issued under an
  older template; see below).
- ISSUED, Kiswahili: a Kiswahili copy, made on the first request and stored.
- VOIDED: the voided copy in that language. The English one is made at the moment of voiding; the
  Kiswahili one on its first request.
- A receipt issued under an older template (before template 4) gets a copy in the current template
  on its first request; its original is kept, unchanged.

Every copy is made once and then served as stored; nothing stored is ever rewritten.

## Receipt fields (`GET /receipts/<id>`, and the issue and void responses)

Unchanged fields stay; the new ones are marked.

| Field | Type | Notes |
|---|---|---|
| `id`, `receipt_number` | int, string | `RCPT-<year>-<6 digits>`, per tenant. |
| `status` | string | `ISSUED` or `VOIDED` (above). |
| `issued_at`, `issued_by` | ISO 8601 UTC, int or null | |
| `issued_at_display`, `issued_at_local_display`, `transaction_date_display` | string | Display strings (UTC, farm time). Not printed on the customer copy. |
| `voided_at`, `voided_by`, `void_reason` | ISO 8601 UTC / int / string, or null | |
| `currency` | string | `KES`. |
| `template_version` | string | The template of the original (`4` now). |
| `document_sha256` | string or null | Fingerprint of the original. Never changes once set. |
| `documents` **new** | array | Every copy kept, the original first: `{variant, language, original, template_version, sha256, created_at}`. `variant` is `ISSUED` or `VOIDED`. No content. |
| Snapshot fields | | Frozen when the receipt was issued; never recomputed. |
| `transaction_id`, `transaction_date`, `transaction_type`, `transaction_status`, `category`, `amount`, `counterparty_name`, `payment_method`, `payment_reference`, `description`, `issuer`, `tenant` | | As before. `tenant` stays in the record but is not printed. |
| `farm` | object | `{id, name, receipt_phone}`; `receipt_phone` **new**, E.164 or null, as the farm had it at issue. |
| `balance_after` **new** | number or null | What the payer still owed after this payment (negative: credit on account), at issue. Null when the payment changes no account balance (a revenue entry, a receipt issued later by hand) and on receipts issued before this field. |
| `note` **new** | string or null | The description the farmer typed; the generated "Payment from ..." is not a note. Absent on receipts issued before this field. |

## The customer copy

Top to bottom, a row printed only when it has a value:

farm name; `Tel.` receipt phone; "Payment receipt"; VOID banner with the voided date (voided only);
total received; received from; method; reference; transaction date (farm time); description (the
farmer's note); balance owed (`KES 0.00` included) or credit on account; receipt number; "Made with
Maziwa Smart".

Not printed: an Issued badge, the category, the issue time, the tenant name or registration
number, the fingerprint, the void reason.

100 mm wide, one page as tall as the receipt. Words are in `app/services/receipt_labels.py`;
Kiswahili marked `# REVIEW` there still needs a native speaker's check.

## Farm settings: `receipt_phone`

`GET /api/farm/settings` includes `receipt_phone` (E.164 or null). `PATCH /api/farm/settings` with
`{"receipt_phone": "0712 345 678"}` sets it (stored `+254712345678`); `""` or `null` clears it. An
invalid number answers 400 `VALIDATION_ERROR` with `fields: {"receipt_phone": "invalid"}`. Same
capability as the other farm settings (`farm.settings.update`). Empty by default; a user's own phone
is never used. Receipts issued after a change carry the new number; earlier ones keep theirs.

## Audit actions

`receipt_audit_logs`, append-only. `details` never holds names, phones or amounts.

| Action | When | `details` |
|---|---|---|
| `ISSUED` | Receipt issued | `document_sha256` |
| `VIEWED` | `GET /receipts/<id>` | — |
| `PREVIEWED` | `GET .../preview` | `language`, `variant` |
| `DOWNLOADED` | `GET .../pdf` | `variant`, `language`, `template_version`, `document_sha256` of the copy served |
| `SHARED` | `GET .../pdf?purpose=share` | same as `DOWNLOADED` |
| `DOCUMENT_RENDERED` | A copy is made and stored (first request for it; an original made on first download) | same as `DOWNLOADED` |
| `VOIDED` | Receipt voided | `reason`, `voided_document_sha256` |
| `DOCUMENT_RESTYLED` | Historical only: originals rewritten by the removed restyle script | |

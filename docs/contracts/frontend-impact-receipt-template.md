# Frontend impact: one receipt template

For the receipt modal (`components/finance/ReceiptPreview.jsx`) and the farm settings page. Full
contract: `docs/contracts/receipts.md`.

## What changes

The modal stops drawing the receipt itself. It shows the backend's preview page, and Download and
Share send the backend's stored PDF. Both come from the same template and view, so the modal and
the customer's copy look the same, in English or Kiswahili. The backend decides every field,
label, date format and which rows appear; the frontend renders nothing about the receipt's
content.

## The modal

1. Fetch `GET /api/finance/receipts/{id}/preview?lang={i18n language}` with the normal API client
   (same session and CSRF handling as any GET). Read the body as text.
2. Show it in a sandboxed iframe:

   ```jsx
   <iframe
     title={copy.receipt.title}
     sandbox="allow-same-origin"
     srcDoc={html}
     onLoad={(e) => { e.currentTarget.style.height = `${e.currentTarget.contentDocument.documentElement.scrollHeight}px`; }}
     style={{ width: '100%', maxWidth: '100mm', border: 0 }}
   />
   ```

   - `sandbox="allow-same-origin"` without `allow-scripts`: nothing in the frame can run, and the
     parent may read the frame's height to size it. Never add `allow-scripts` alongside it.
   - `srcDoc` inherits the app's CSP. The page uses only inline styles (`style-src 'unsafe-inline'`
     is allowed) and `data:` images (allowed by `img-src`). **No CSP change is needed.** A `blob:`
     URL in `src` also works (`frame-src blob:` is allowed), but `srcDoc` is simpler.
   - The page is about 100 mm wide and as tall as the receipt; the `onLoad` above fits the iframe
     to it.
3. Cache: keep the last `ETag` and send `If-None-Match`; a `304` means the HTML you have is still
   right. After a void, refetch (the ETag changes).
4. Errors: 404 (not found or another farm's), 403 (no `finance.receipt.view`). Gate the receipt
   actions on `capabilities.includes('finance.receipt.view')`.

## Download and Share

- Download: `GET /api/finance/receipts/{id}/pdf?lang={language}`. Use the file name from
  `Content-Disposition` (`Receipt RCPT-2026-000123 – Kamau Dairy.pdf`, sent as `filename*`).
- Share (navigator.share, WhatsApp hand-off): the same request with `&purpose=share`. It is
  audited as SHARED instead of DOWNLOADED; the file is the same.
- Never build or modify the PDF in the browser.

## What to remove from the modal

The hand-copied layout and its strings: Issued badge, category, "Issued by", issued time,
registration number, verification hash and hint, "Not recorded" placeholders. Strings still used
around the iframe (modal title, Close, Download PDF, Share, preparing/shared/failed messages) stay.

## Receipt statuses (BR-024)

The contract now lists the complete set: `ISSUED`, `VOIDED`. Add `financeCopy.receipt.statuses` in
en and sw, the `BACKEND_STATUS_ENUMS` entry in the status-strings test, and drop the TODO in
`ReceiptPreview.jsx`. Any new value will be announced in the contract first.

## New receipt fields (JSON)

`GET /api/finance/receipts/{id}` now also returns `farm.receipt_phone`, `balance_after`, `note` and
`documents` (fingerprints of every stored copy). The modal doesn't need them to display the
receipt; they are there for lists and audit views.

## Farm settings: receipt phone

`GET /api/farm/settings` returns `receipt_phone` (E.164 or null). Add an optional "Phone on receipts"
field to the farm settings page, shown with `farm.settings.update`:

- `PATCH /api/farm/settings` `{"receipt_phone": "0712 345 678"}`; `""` clears it.
- 400 `VALIDATION_ERROR` with `fields.receipt_phone = "invalid"` for a bad number.
- Empty by default. Explain that it prints on receipts issued from now on; earlier receipts keep
  what they had.

## Language

Pass the app's current language as `lang` on preview and PDF requests. The backend has no stored
user language until Phase 5 (`preferred_language`); without `lang` it falls back to
`Accept-Language`, then English. `Content-Language` says which it used.

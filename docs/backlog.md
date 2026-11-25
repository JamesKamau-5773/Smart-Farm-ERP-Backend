# Backend backlog

Agreed work that is not scheduled yet. Each item says what it is, why, and what it needs.

## Buyer statement endpoint

`GET /api/finance/buyers/<id>/statement?from=YYYY-MM-DD&to=YYYY-MM-DD`, computed on the server:

- `buyer`: the buyer object, as the single-buyer route returns it.
- `lines`: each sale in the period (`date`, `shift`, `liters`, `rate`, `amount`, `amount_paid`,
  `payment_status`), from `SalesLedger`.
- `payments`: each payment in the period (`date`, `amount`, `method`, `reference_code`, receipt
  number), from `Transaction` and `PaymentAllocation`.
- `summary`: `liters_delivered`, `invoice_total`, `payments_received`, `opening_balance` and
  `outstanding_balance`.

Thin over existing data: no new tables. It supplies what the frontend's WhatsApp statement builder
(`src/lib/billing.js`) reads (`summary` and a per-day `consumption_breakdown`). Numbered invoices,
PDFs and tax are separate: they need decisions on numbering and tax rules first. The frontend has
never called the old invoice routes (`/buyers/<id>/invoice/generate`, `/invoices/<id>/send`).

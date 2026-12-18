# Paid dividend receipts: API prototype

The isolated prototype adds schema v10 and profile-scoped append/read APIs
at `/api/holdings/{holding_id}/income`. It has no user interface, no ledger
posting, and no price, P&L, or FX effects.

- A receipt records a paid date, holding, positive Decimal amount, and
  currency. The amount must be sent as an exact string. It is stored losslessly
  as text. Totals are separate by currency; nothing is converted.
- Normal holding/account deletion refuses to discard existing receipts. Both the
  append and deletion paths take the SQLite write lock before checking state.
- Profiles without receipts continue to export v3. Backups with receipts use a
  v4 envelope with an explicit `holding_income` array, so older v3-only apps
  decline them rather than silently ignore the receipts. Restore validates
  receipt IDs, dates, exact amounts, currency, and holding references before
  writing, and remaps the holding reference in the restore transaction.
- Older backup versions remain supported but cannot replace a profile with
  dividend receipts. A v4 replacement includes existing receipts in the
  pre-restore snapshot. Profile copy keeps the existing safe-target behavior.

Only synthetic databases were used. This prototype does not add receipt editing,
auto-import, a UI, or retroactive data changes.

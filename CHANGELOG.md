# Changelog

## 0.1.0 (unreleased)

First public version.

- `fina-orders pull`: reads locations, catalog, current stock, inventory
  changes and completed orders from Square (read-only) and writes CSVs,
  including a rebuilt end-of-day stock history per store.
- `fina-orders plan`: forecasts demand per item and store from in-stock days,
  sizes orders per store or through a warehouse, rounds to cases, prices the
  last case, and checks vendor minimums. Writes `suggested_orders.csv` and
  `forecast.csv`.
- Vendor terms by Square id, SKU or barcode; unmatched rows listed.
- Location roles: `store`, `warehouse`, `ignore`.
- Forecast and sizing shared byte-for-byte with fina's planner (fina commit
  2112205a).

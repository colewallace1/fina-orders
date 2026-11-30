# Connecting Square

`fina-orders pull` reads your locations, catalog, stock, inventory changes and
completed orders through Square's API. It only calls read endpoints. It never
creates, changes or deletes anything in Square.

## Get an access token

1. Sign in at the [Square Developer Console](https://developer.squareup.com/apps)
   with the Square account that owns your stores.
2. Create an application if you have none (any name, e.g. "fina-orders").
3. Open it, choose **Credentials** in the left pane, and choose **Production**
   at the top.
4. In **Production Access token**, choose **Show** and copy the token.

**What this token can do.** Square's personal access token is full-access: it
can read and change everything in your Square account. Square does not offer a
read-only version of it. fina-orders only reads with it, but treat it like a
password:

- Keep it in an environment variable in your own terminal, as below. Never put
  it in a file in this folder, an email, a chat, or a support issue.
- If it leaks, replace it from the same Credentials page.
- If you want a token that is limited to reading, Square's only route is OAuth
  with the scopes `ITEMS_READ`, `ORDERS_READ`, `INVENTORY_READ`,
  `MERCHANT_PROFILE_READ` (and optionally `VENDOR_READ`). That needs a small
  web flow of your own and the token expires every 30 days; fina-orders accepts
  any such token the same way.

## Give it to fina-orders

In the terminal where you will run `pull`:

```sh
export SQUARE_ACCESS_TOKEN='paste the token here'
```

On Windows PowerShell:

```powershell
$env:SQUARE_ACCESS_TOKEN = 'paste the token here'
```

The token is read only from that environment variable. It is never accepted as
a command-line option, never printed, and never written to any file. It lasts
until you close that terminal.

To try Square's sandbox instead, also set
`SQUARE_BASE_URL=https://connect.squareupsandbox.com` and use the sandbox token.

## Pull

```sh
fina-orders pull --out data/
```

How long it takes depends on how many items and sales you have. `--days` changes how much
history it reads (168, the default, is what the forecast uses). Run it while the
stores are closed.

Then open `data/locations.csv` and set each location's `role`: `store`,
`warehouse` for the one location that receives vendor deliveries and supplies
the stores (if you have one), or `ignore` for locations that shouldn't be
planned (a gift-basket counter, an event pop-up, a closed store). `pull` keeps
your roles next time.

## What it reads

| Square API | Used for |
| --- | --- |
| Locations | names and time zones, so sales land on the right local day |
| Catalog (items, categories, vendors) | names, SKUs, barcodes, categories, prices, default vendor and cost |
| Inventory counts | current stock |
| Inventory changes (adjustments, physical counts) | each store's end-of-day stock history |
| Orders (completed) | daily units sold, net of returns |
| Vendors (optional) | vendor names, if the token can read them |

## Troubleshooting

| Message | What to do |
| --- | --- |
| `Set SQUARE_ACCESS_TOKEN...` | The variable isn't set in this terminal. Run the `export` line again. |
| `401` / `UNAUTHORIZED` | The token is wrong, revoked, or a sandbox token used against production. Copy it again from **Production**. |
| `403` / `FORBIDDEN` | An OAuth token is missing a scope from the list above. |
| `429` | Square is rate limiting; `pull` retries with backoff. If it still fails, wait a minute and run it again. |
| "vendor names not read" | Harmless: fill the vendor column in `items.csv` yourself. |
| "N item-store pairs had a Square physical count" | Stock history for those items starts at that count. See [known limits](how-it-works.md#known-limits). |

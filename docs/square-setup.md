# Connecting Square

`fina-orders pull` reads your locations, catalog, stock, inventory changes and
completed orders through Square's API. It only calls read endpoints. It never
creates, changes or deletes anything in Square.

## What it needs access to

Five kinds of Square data, all read-only:

| Square data | Square's permission name | What fina-orders reads | Needed? |
| --- | --- | --- | --- |
| Locations | `MERCHANT_PROFILE_READ` | store names and time zones, so sales land on the right local day | Yes |
| Items (the catalog) | `ITEMS_READ` | item names, SKUs, barcodes, categories, prices, and each item's default vendor and cost | Yes |
| Inventory | `INVENTORY_READ` | stock on hand now, and past adjustments and counts, to rebuild each day's stock | Yes |
| Orders | `ORDERS_READ` | completed sales, for daily units sold net of returns | Yes |
| Vendors | `VENDOR_READ` | vendor names, so each item's vendor is filled in for you | Recommended |

Give it all five. Square stores each item's vendor as an id, and only the
vendors permission turns that into a name. Without it `pull` still works, but
the vendor column in `items.csv` comes out blank and you type every vendor name
yourself.

It asks for nothing else: no customers, payments, payouts, employees or bank
details, and no permission that ends in `_WRITE`.

Which of the two token types below you use decides whether you pick these:

- A **personal access token** (the usual choice for your own store) already
  has every permission. There is nothing to tick; skip to the next section.
- An **OAuth token** (when an app or a developer connects on your behalf) has
  only the permissions that were requested. Request all five.

If a permission is missing, `pull` stops and names it, for example "it needs
Square's ORDERS_READ permission".

**What needs to be set up in Square itself.** The forecast learns from days an
item was in stock, so it works best when inventory tracking is turned on in
Square for the items you order, and your receiving and counts are entered
there. Items without tracked stock still get a forecast from
sales, but every open day counts as in stock. SKUs or barcodes on items make
it easy to match a vendor price list.

## Get an access token

### Personal access token (your own store)

1. Sign in at the [Square Developer Console](https://developer.squareup.com/apps)
   with the Square account that owns your stores.
2. Create an application if you have none (any name, e.g. "fina-orders").
3. Open it, choose **Credentials** in the left pane, and choose **Production**
   at the top.
4. In **Production Access token**, choose **Show** and copy the token.

Square's personal access token is full-access: it can read and change
everything in your Square account, and Square does not offer a read-only
version of it. fina-orders only reads with it, but treat it like a password:

- Keep it in an environment variable in your own terminal, as below. Never put
  it in a file in this folder, an email, a chat, or a support issue.
- If it leaks, replace it from the same Credentials page.

### OAuth token (limited to reading)

If you want a token that can only read, or a developer is connecting for you,
Square's route is OAuth: an application asks the store owner to approve a list
of permissions and gets a token limited to them. Request exactly the
permissions in the table above. This needs a small web flow of your own, and
the access token expires after 30 days (the application refreshes it).
fina-orders accepts such a token the same way as a personal one.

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

How long it takes depends on how many items and sales you have. Square sends
stock changes (every sale, delivery and count) only 100 at a time, and `pull`
reads the whole history each time, so for a busy shop it can take a long
while: a shop with about 2,000 stock changes a day needs roughly 4,000
requests to Square for 24 weeks of history. `pull` prints what it is doing as
it goes, with a running count about every 10 seconds, so you can tell it is
still working. `--days` changes how much history it reads (168, the default,
is what the forecast uses). Run it while the stores are closed.

To go faster, `pull` reads several weeks of stock changes and orders at once:
six by default. `--workers` sets how many, from 1 (one week at a time) to 16.
If Square reports rate limiting (`429`), run it again with a lower number, for
example `fina-orders pull --out data/ --workers 2`. The result is the same
whatever the number.

Then open `data/locations.csv` and set each location's `role`: `store`,
`warehouse` for the one location that receives vendor deliveries and supplies
the stores (if you have one), or `ignore` for locations that shouldn't be
planned (a gift-basket counter, an event pop-up, a closed store). `pull` keeps
your roles next time.

## The Square API calls it makes

For developers checking what the tool does. All are reads.

| Call | Permission | Used for |
| --- | --- | --- |
| `GET /v2/locations` | `MERCHANT_PROFILE_READ` | locations and time zones |
| `POST /v2/catalog/search` | `ITEMS_READ` | items, variations and categories |
| `POST /v2/inventory/counts/batch-retrieve` | `INVENTORY_READ` | current stock |
| `POST /v2/inventory/changes/batch-retrieve` | `INVENTORY_READ` | adjustments and physical counts, for stock history |
| `POST /v2/orders/search` | `ORDERS_READ` | completed orders in the last `--days` days |
| `POST /v2/vendors/bulk-retrieve` | `VENDOR_READ` (recommended; `pull` continues without it) | vendor names |

## Troubleshooting

| Message | What to do |
| --- | --- |
| `Set SQUARE_ACCESS_TOKEN...` | The variable isn't set in this terminal. Run the `export` line again. |
| `401` / `UNAUTHORIZED` | The token is wrong, revoked, or a sandbox token used against production. Copy it again from **Production**. |
| `403` / "it needs Square's ... permission" | An OAuth token is missing the permission the message names. Approve the app again with [all five permissions](#what-it-needs-access-to). |
| `429` | Square is rate limiting; `pull` waits and retries, up to 8 tries per request. If it still fails, wait a minute and run it again with a lower `--workers` (see [Pull](#pull)). |
| "vendor names not read" | The token lacks `VENDOR_READ`. Add that permission and pull again, or fill the vendor column in `items.csv` yourself. |
| "N item-store pairs had a Square physical count" | Stock history for those items starts at that count. See [known limits](how-it-works.md#known-limits). |

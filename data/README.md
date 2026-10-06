# data/ · PitCrew's demo input

| File | What it is |
|---|---|
| `brief.md` | The dealer's plain-language brief (the input the Strategist reads) |
| `inventory.csv` | 12 fictional cars: the **single source of truth** for every price, mileage, year, VIN and feature PitCrew may publish |
| `photos.csv` | One free-license photo per car, with author, license and source page |
| `tools/vin.py` | Generates and **verifies** the fake VINs |

## Everything here is fictional, on purpose
- **Dealer:** Copper Mile Motors does not exist. A web search on 2026-10-06 found no business
  by that name.
- **VINs:** correct shape (17 characters, no I/O/Q, real model-year code in position 10)
  but a **deliberately wrong check digit** (position 9). A real North-American VIN must pass
  the check digit, so these cannot match a real vehicle. Run `python data/tools/vin.py`:
  it prints `12 VINs checked, 12 provably fake`.
- **Prices and mileage:** invented, chosen to look plausible for 2026 **[assumption]**.
  Following the FTC's March 2026 warning that advertised prices must include all mandatory
  fees ([SOURCES.md](../docs/SOURCES.md) S1), every `price_usd` includes the dealer's $599
  doc fee; tax, title and registration are excluded.
- **Features:** kept deliberately short. PitCrew may only advertise a feature that is listed
  in the `features` column.

## Photos
- From **Wikimedia Commons**, licensed **CC BY-SA** (10) or **CC0** (2). CC BY-SA requires
  **credit to the author + a link to the license**, so the generated site must show a photo
  credit for each car. The Web Builder reads `photos.csv` for this.
- Each photo is of **the same make and model, not this exact car**. The site must say so
  (`photo_note` column). Showing a photo as if it were the actual vehicle would itself be
  a misleading ad.
- Hand-checked on 2026-10-06: every photo shows a whole, unmodified car of the right model.
  (Two first choices were rejected: a badge close-up and a heavily modified Jeep.)

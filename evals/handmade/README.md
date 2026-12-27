# Handmade cases

**Who made these:** the owner asked Claude to write them, on 27 December 2026, before any system had run on them. The files and answers were typed by hand, without the generator and without computing any answer with Rowbridge. They are still an AI's idea of a messy file, so they say less than ten files a person has really met. To replace one, follow the format below.

Write these from files you have really met or can imagine. The generator's cases share its habits, so these are the ones that show whether Rowbridge copes with something new. Nobody tunes on them, and they are reported on their own.

Use invented people only, `example.com` addresses, and phone numbers reserved for fiction: `+1 202 555 0100` to `0199`, and `+44 20 7946 0000` to `0999`.

Make one folder for each case, `01` to `10`, with four files. `../cases/dev/01` shows the exact shape.

| File | Holds |
| --- | --- |
| `input.csv` or `input.xlsx` | The messy file |
| `mapping.json` | For each of the ten target fields, a list of the right source columns, or `[]` |
| `rows.json` | For each row: its number in the file, its right status and its right clean values |
| `meta.json` | `{"seed": null, "damages": ["what is wrong with it"], "ambiguous": {}}` |

Put a field in `ambiguous` only when nobody could know the answer from the file alone. Its value is what a person who knows the customer would answer: `day_first` or `month_first` for dates, a country code for phones, and `plain` or `leave_blank` for mixed currencies.

Check your answer files with `make eval-check-handmade`. It scores the right answers against themselves and reports mistakes in the files without running any system on them.

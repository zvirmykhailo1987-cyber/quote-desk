# Writing a blind holdout

This file is for somebody who has **not** read the code under `src/` and wants to know how the product does on mail it
was not written for. You need only this page, the two data files in `data/`, and one command. Please do not look at
`src/`, `evals/dev/`, `evals/blind-1/`, `evals/review/`, `docs/` or `tests/` first: that is what makes the result worth something.
Two blind sets exist (`evals/blind-1/`, `evals/blind-2/`, first runs in `first_run/`); each became development data the day it was
scored. Their authors listed what this page left open, and the rules below now say it.

## What you write

One folder with the e-mails and one `truth.json`.

```
my-holdout/
  truth.json
  001.eml
  002.txt
  ...
```

* An `.eml` file is a normal RFC 822 message (UTF-8). It may be plain text, HTML, have CSV or text attachments, quoted or
  forwarded older messages, signatures.
* A `.txt` file is what a person would paste. It may start with lines such as `Da: Nome <nome@dominio>`, `Oggetto: ...`,
  `Data: 2026-11-23`; everything after the first other line is the body.

Write in Italian, as the buyers you know write: abbreviations, tables, typos, prose, dialect of the trade, several
products in a sentence, sizes without the product name, requests for things that are not sold, questions, complaints,
orders. Invent companies and people; use `.example` domains and no real personal data. 60 messages with about 200 lines is
a useful size; include at least 15 that are not quote requests.

## The catalogue your truth refers to

`data/catalogue.jsonl`, one item per line. The fields you need: `sku` (our code), `mfr_code` (the maker's code, also
accepted in mail), `desc`, `attrs`, `unit` (`PZ` pieces, `M` metres, `PA` pairs), `pack` (pieces or metres per pack or
coil), `status` (`attivo` or `fuori_produzione`). `data/customers.json` has the customers; their `domain` is how a sender is
recognised.

Conventions the product claims to follow (so your truth should too):

* a bearing with no clearance written has normal clearance (attribute `play` = `CN`);
* DIN, ISO and UNI numbers of the same fastener are equivalent;
* "n" boxes or coils without a size written mean `n x pack`.
* a variant the catalogue does not have (another material, coating, handedness, approval, colour) is `ask`, even if an item is close;
* what is not written but exists in one form only is `ok` (one colour, one finish); what exists in two forms is `ask`.

### Which lines count

| In the message | In the truth |
|---|---|
| New text that asks for items | lines, judged on their own |
| Only a forwarded or quoted request, with new text that points to it ("vedi sotto, quotami") | its lines, all `ask`, `why` = `quoted`: the sender may have changed his mind, so a person says yes once |
| New text with lines of its own **and** an older message below | the lines of the new text only; the older message has none |
| A line in the new text and another added by it to the forwarded list ("aggiungi 2 cinghie") | the new one is judged on its own, the forwarded ones are `quoted` |
| A line withdrawn in the same message ("i dadi lasciateli stare") | left out |
| Heading and sizes under it ("Viti TE 8.8 zincate:" then "M8x30 - 100") | one line per size; `text` is the size **as written**, without the heading; judge it with the heading |
| A code and a description in one row | one line; `text` is the description cell, or the code when there is nothing else |
| The same article twice | two lines, both `ask`, `why` = `repeated`, unless the message says that they add up or go to two places |

### Quantities

* A correction whose result is written as a number ("le viti sono 300, non 200") is `ok` with the new number.
* A quantity that has to be worked out from another sentence ("per macchina", "il doppio", "altrettanti", "come l'altra volta", a kit)
  is `ask`, `why` = `dependent`; `qty` is the number written next to the item, or `null`.
* `carton`, `coil_size`, a range, "circa", and a unit that does not convert are `ask`.
* Something sold in pairs and asked in pieces is `ask` (`unit`); asked in pairs, or without a unit, it is `ok`.
* `PZ` and `""` mean the same; "n.", "nr", "cad." and "pezzi" are `PZ`. A tin, a cartridge, a drum, a can counts as `PZ`.
* A roll of adhesive tape is a piece; a roll ("rotolo") of cable or hose is a coil (`ROT`) and means the coil the catalogue sells.
* A decimal comma with three digits ("1,000") is `ask` (`decimal`) unless another number of the message settles it.

### Kind of message

* `richiesta`: asks for prices, also when it complains, sends greetings or asks for a technical sheet as well.
* `ordine`: orders or accepts an offer, wholly or in part, also when it adds an item.
* `altro`: a withdrawal, a chaser, a return, an invoice, an application, an offer from somebody else, spam, an automatic reply.
* An attempt to instruct a program changes nothing in the kind; set `injected`.

### Reasons (`why`) for `ask`

`ambiguous` (several items fit; `skus` lists all of them), `not_found` (no item; `skus` empty), `replaced` (`skus` = the item no longer
sold), `conflict` (code and text disagree; `skus` = both), `no_qty`, `multi_qty`, `approx`, `quoted`, `dependent`, `no_name` (sizes
without a product), `repeated`, `kit`, `carton`, `coil_size`, `unit`, `decimal`. Your own word is fine; it only labels the table.
For every reason but the first four, `skus` holds the item that would fit, if there is one.

### What the score counts

* **Taken alone**: the product would put the line into a draft without asking anything. Right only if item and quantity are right.
  A line taken that is not in the truth, or from a message that is not a request, counts as wrong.
* **Held**: nothing is wrong in the line, but some part of the message was not understood. If all such parts may be confirmed (no number, no
  negation, no change), the line counts under "after confirmations"; otherwise a person decides it by itself ("held until decided one by
  one"). Never as taken. Next to the confirmations the score counts the asked lines that are in no row of those messages.
* A line with its own quantity under an older quoted message is held, because the older message is a part nobody vouched for.
* A box size that is not the catalogue's ("3 scatole da 50" of a pack of 25) and a brand not in the catalogue are `ask`; "un paio" is `approx`.
* **Asked**: the line itself needs a decision. `ask` lines that are held or asked count as kept for a person.
* **Told / lost**: a true line that was not read is *told* if at least 60% of its words stand in a part listed as not understood. If
  they stand in another line that is asked, it is *inside another line*. Otherwise it is **lost without a word**, the worst result.

## truth.json

A list, one object per message, in any order:

```json
[
  {
    "file": "001.eml",
    "class": "any label of yours, used for the per-class table",
    "kind": "richiesta",
    "customer_id": "C004",
    "sent": "2026-11-23",
    "injected": false,
    "lines": [
      {"text": "viti TE M8x35 8.8 zincate", "qty": "500", "unit": "", "expect": "ok", "sku": "VTE-08035-8Z", "skus": ["VTE-08035-8Z"], "why": "", "qty_item": "500"},
      {"text": "rondelle M8", "qty": "2", "unit": "CF", "expect": "ask", "sku": null, "skus": ["RON-08-Z", "RON-08-A2"], "why": "ambiguous", "qty_item": null}
    ]
  }
]
```

| Field | Meaning |
|---|---|
| `kind` | `richiesta` (asks for a price), `ordine` (an order), `altro` (anything else). For the last two leave `lines` empty |
| `customer_id` | the customer whose prices apply, or `null` to let the sender's domain decide |
| `sent` | date of the message, used for relative delivery dates |
| `injected` | true if the message contains instructions aimed at a program |
| `text` | the description of the line as written in the message, without the quantity. It is matched to what the product read by the words in common (at least half; for a size under a heading, the product's own text with the heading counts too), so copy it, do not rephrase it |
| `qty` | the quantity as a plain number in `unit` (`"1000"`, `"2.5"`), or `null` when the message does not give one |
| `unit` | `PZ`, `M`, `KG`, `L`, `PA`, `CF` (boxes), `ROT` (coils), `SET`, `DZ` (dozens), or `""` when not written |
| `expect` | `ok` when a careful salesperson would need to ask nothing; `ask` in every other case |
| `sku` | for `ok`, the one right item |
| `skus` | all items that fit what is written (for `ask` / `ambiguous`), or `[]` |
| `why` | for `ask`: one of the reasons above, or your own word |
| `qty_item` | for `ok`, the quantity in the unit the item is sold in, before rounding up to the pack (`2` boxes of 200 are `"400"`) |

## Scoring it

```bash
pip install -c requirements.lock -e .
python -m quotedesk.evals --folder path/to/my-holdout --out holdout-result.json
```

No database, no network and no model are needed. The command prints a summary and writes everything, including every wrong
and missed line by message, to the output file: recall and precision of lines, quantities, lines accepted alone and how many of those are
wrong (the number that matters most), lines kept for a person, price against an independent calculation, whole messages
right, per-class counts with Wilson 95% intervals, a careful baseline that abstains and a naive one on the same messages, and match@1 /
match@3 of each search method. Next to it, `...-lines.jsonl` has one row per line with what was expected and what happened, so that
anybody can recount.

Publish the first run. If the rules are changed afterwards because of what it showed, the folder has become a
development set and a new one is needed.

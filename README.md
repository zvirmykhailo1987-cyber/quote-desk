# quote-desk

**A customer writes "mi quotate 500 viti 8x35 zincate e 2 scatole di guanti tg 9?".** `quote-desk` reads the message, finds the
items in the catalogue, computes the price and drafts the quote. **It is an assistant, not an autopilot**: it takes a line by itself only when
every segment of the message is a row it has read without a word left over, a formula it knows whole, or a signature. Everything else is
shown to a person and holds the lines. It sends nothing without a recorded approval, and nothing leaves the machine: the outbox is a table.

It is a [LangGraph](https://github.com/langchain-ai/langgraph) agent with its state in Postgres: a reader that checks its own
reading and reads again what it cannot explain, a pricer that can open the message again, waits for a person or a customer that
last days, and recovery from a killed process; what each edge of the graph changes is [measured](#what-the-graph-does). Search is hybrid (BM25 and vectors in pgvector), and the decision is made by comparing attributes, not by a score. Rules
decide first; a model reader exists behind an interface, is off by default, and every number below is **rules only**.
Everything in it, catalogue, customers and mail, is synthetic, and the supplier is invented. The console is in Italian.

The code was written with AI agents, under the direction, tests and reviews of the author.

![A request: the message on the left, the lines read from it on the right](docs/screenshot-request.png)

| | |
|---|---|
| ![The queue](docs/screenshot-inbox.png) | ![Measured quality](docs/screenshot-quality.png) |

## Results

The error that costs is a line taken alone and wrong: it goes out in a quote. The second is a line lost without a word.
Asking too often is the cheap one.

**Second blind set, first run.** 72 messages and 257 lines written by a language model session that had seen only the catalogue and the format
page, scored once by a third party on frozen code. Half of it is plain mail (001 to 035), half messy (forwards, corrections, HTML,
attachments, injections). Rules only:

| Second blind set, **first run** | All | Plain half | Messy half | Careful baseline, all | Naive baseline, all |
|---|---|---|---|---|---|
| Messages / requests / lines | 72 / 57 / 257 | 35 / 29 / 131 | 37 / 28 / 126 | | |
| Taken alone, right | 38 of 38 | 38 of 38 | 0 of 0 | 85 of 107 | 44 of 207 |
| Taken alone and **wrong** | 0 | 0 | 0 | 22 | 163 |
| Doubtful lines left to a person | 55 of 55 | 13 of 13 | 42 of 42 | 35 of 44 | |
| Lines found | 249 of 257 | 131 of 131 | 118 of 126 | | |
| **Lost without a word**, old / new measure | 7 / 3 | 0 / 0 | 7 / 3 | 42 (new) | |
| Clear lines solved with no person at all | 38 of 194 | 38 of 118 | 0 of 76 | 85 of 159 | |
| Clear lines alone or after the one confirmation of that code | 163 of 194 | 112 of 118 | 51 of 76 | | |
| **Wrong lines that one confirmation released** | **8** | 0 | **8** | | |
| Requests that needed it | 46 of 57 | 18 of 29 | 28 of 28 | | |
| Other mail closed as no request | 7 of 15 | 5 of 6 | 2 of 9 | | |
| Requests with instructions for a program: labelled / shown | 2 / 4 of 4 | | 2 / 4 of 4 | | |
| Prices equal to the oracle | 11 of 11 | 11 of 11 | | | |

The one confirmation looked better than it was. It released a whole message with one button; the eight wrong lines were two corrections, two
quantities per machine, two repeated lines, a coil and a box size, all in messy mail, and the count leaves out lines that were in no row (on the first blind set: 17 asked lines in 12 of 43
such messages, and 3 lines of an order). It no longer exists. ([`holdout.json`](evals/blind-2/first_run/holdout.json),
[`plain.json`](evals/blind-2/first_run/plain.json), [`messy.json`](evals/blind-2/first_run/messy.json), line lists and checksums beside them.)

**First blind set, first run** (83 messages, 362 lines, an older code): 144 of 150 taken lines right, **6 wrong** (five forwards, whose treatment
their author calls debatable, and a correction that was missed), 107 of 112 doubtful lines kept, 318 lines found, **37 lost without a word**
(old measure), 13 of 25 other messages closed ([`holdout.json`](evals/blind-1/first_run/holdout.json)).

**After the fixes both sets are development data.** The current code on the same messages, **no longer blind**, and on the author's own set:

| Current code | Second set | its plain half | its messy half | First set | Own development set, **circular** |
|---|---|---|---|---|---|
| Taken alone, right / wrong | 36 / 0 | 36 / 0 | 0 / 0 | 0 / 0 | 224 / 0 |
| Doubtful lines left to a person | 55 of 55 | 13 of 13 | 42 of 42 | 116 of 116 | 168 of 168 |
| Lines found | 246 of 257 | 131 of 131 | 115 of 126 | 329 of 362 | 1,063 of 1,063 |
| **Lost without a word**, old / new measure | 9 / 0 | 0 / 0 | 9 / 0 | 18 / 0 | 0 / 0 |
| Clear lines with no person at all | 36 of 191 | 36 of 118 | 0 of 73 | 0 of 213 | 224 of 895 |
| Clear lines alone or by confirming single parts | 81 of 191 | 79 of 118 | 2 of 73 | 20 of 213 | 224 of 895 |
| Wrong lines those confirmations release | 0 of 45 | 0 of 43 | 0 of 2 | 0 of 20 | 0 |
| Asked lines in no row of those messages | 0 | 0 | 0 | 0 | 0 |
| Held until a person decides the line itself: read right / **wrong** | 79 / **8** | 33 / 0 | 46 / **8** | 153 / **3** | 664 / 0 |
| Requests with something held | 47 of 57 | 19 of 29 | 28 of 28 | 58 of 58 | 218 of 285 |
| Other mail closed as no request | 7 of 15 | 5 of 6 | 2 of 9 | 18 of 25 | 45 of 45 |

Sources: [`blind-2-after.json`](evals/results/blind-2-after.json), [`blind-2-plain-after.json`](evals/results/blind-2-plain-after.json),
[`blind-2-messy-after.json`](evals/results/blind-2-messy-after.json), [`blind-1-after.json`](evals/results/blind-1-after.json),
[`dev.json`](evals/results/dev.json), each with one row per line in `...-lines.jsonl`. 95% Wilson intervals are in the files.

**What the numbers mean.** On plain mail about a third of the clear lines need nobody and two thirds only a look at a harmless sentence. On messy
mail nothing is taken alone and nearly everything is decided line by line. The eight wrong lines of the second set are still read wrong;
they are no longer released by a confirmation, but a person who accepts each line without reading would still send them. *Lost*, old measure: no
part of the message listed as not understood resembles the line. New measure: less than 60% of its words stand in such a part or in
another asked line. The new one is kinder, because the older message below is now listed whole; by the old one the second set got worse (7 to
9), because three lines of messy mail are no longer read as rows. *Careful baseline* ([`baseline.py`](src/quotedesk/baseline.py)): regular
expressions, catalogue codes, BM25, and abstention when a number of the line is not in the item, two items score alike or a unit does
not convert; its one threshold was chosen on the development set. *Naive*: first number, most words in common, never abstains.

**New seeds of the own generator** ([`fresh.json`](evals/results/fresh.json)): 276 of 276 taken lines right, none lost; same author as the reader, so
circular too. **An earlier review** by another session (85 messages, 273 one-word traps): first run 9 of 72 taken lines wrong, 4 of 185 lost, 30 traps wrongly
accepted ([`review-1.json`](evals/results/review-1.json): totals only, the reviewer did not record the lines); the current code takes 7 lines and 14
traps there, none wrong and 3 traps arguable, judged by the author ([`review-accepted.json`](evals/results/review-accepted.json)).

### What the graph does

Each edge switched off, everything else equal ([`ablation.json`](evals/results/ablation.json), `python evals/ablation.py`):

| | All edges | Without the reader's second reading | Without the pricer opening the message | Without both |
|---|---|---|---|---|
| Lines found, development / first / second blind mail | 1,063 / 329 / 246 | **1,014 / 310 / 238** | 1,063 / 329 / 246 | 1,014 / 310 / 238 |
| Taken alone and right, same order | 224 / 0 / 36 | 224 / 0 / 36 | 230 / 2 / 36 | 230 / 2 / 36 |
| Messages with a sentence that changes the request, and a line taken all the same | 0 of 280 | 0 | **57 of 280** | 57 |

What the second reading finds would otherwise be listed as not understood, not lost: it saves a person the typing of a row.

The 280 are forty sentences of the author ("Tutto in doppia fornitura.", "annullate") in seven places of one request
([`sentences.txt`](evals/context/sentences.txt)): they show what the edge does, not how often it is needed. A third edge, from the
pricer back to the reader, changed no line of any set and was removed. The rest of what LangGraph does here is not accuracy: state
in Postgres after every step, interrupts that last days, recovery by another process.

**What each layer of search adds**, first result right on the 847 descriptions of the development set without a code
([`retrieval.json`](evals/results/retrieval.json)): shared words 74.7%, BM25 81.3%, vectors (hashed n-grams in pgvector) 82.4%, the two fused 85.2%,
fused and decided by attributes 100%, which is the parser and the generator agreeing. On the second blind set, 196 descriptions, first run: 69.4%, 74.0%, 80.1%, 81.1%, 97.5%.

**A simulated month** ([`docs/simulation.json`](docs/simulation.json)): 22 working days, 308 messages, processes killed at random. With memory
412 of 1,035 lines are solved alone (23% in the first week, 48% in the last), without it 188; people take 647 decisions instead of 873, of which
371 and 418 are a line kept as read with the open parts in view. The first version took 156 and 356 decisions: that is what the caution
costs. 35 crashes, 35 runs recovered, 0 duplicate quotes, 0 stuck runs, audit chain intact; without memory 47 and 47. No wrong line went out
(the operator knows the truth).

**Speed and cost**: 0 model calls, 0 $; median 0.09 s per message on the second blind set (a laptop with other work running).


## Run it

Everything on one machine, from a plain Python image and Debian packages (Postgres 17 and pgvector included):

```bash
docker compose up --build        # then http://127.0.0.1:8162 and "Inizia la prova"
```

For development (Python 3.12; on Windows `.venv\Scripts\python`):

```bash
docker build -t quote-desk-db:local deploy/db
docker run -d --name quote-desk-db -p 127.0.0.1:5462:5432 -e POSTGRES_PASSWORD=quotedesk-local quote-desk-db:local
python -m venv .venv && .venv/bin/python -m pip install -c requirements.lock -e ".[dev]"
.venv/bin/python -m quotedesk.web                                 # console, demo mode, http://127.0.0.1:8162
.venv/bin/python -m pytest --cov
```

```bash
python -m quotedesk.cli read examples/message.eml                 # what the rules read; no database needed
python -m quotedesk.cli match "viti TE M8x40 8.8 zincate"         # search and decision for one line; no database
python -m quotedesk.cli price VTE-08035-8Z 500 --customer C001
python -m quotedesk.cli migrate && python -m quotedesk.cli ingest examples/message.eml && python -m quotedesk.cli runs
python -m quotedesk.cli recover                                   # finish what a dead process left
python -m quotedesk.cli audit                                     # verify the hash chain
python -m quotedesk.mcp_server                                    # four read-only MCP tools over stdio
```

With `QUOTEDESK_DEMO=0` there are accounts (`python -m quotedesk.cli user add NAME --role responsabile`) and one workspace.
Other settings: `QUOTEDESK_DSN`, `QUOTEDESK_PACE_MS` (slows the steps so that a visitor can watch), `QUOTEDESK_LEASE_SECONDS`,
`QUOTEDESK_MODEL=1` (the model reader: **not tested against the live service**).
A five-minute tour: [`docs/DEMO.md`](docs/DEMO.md).

Reproduce the numbers:

```bash
python scripts/make_data.py --check                   # catalogue and development mail, byte for byte from their seeds
python -m quotedesk.evals --verify                    # must match dev.json and retrieval.json
python -m quotedesk.evals --fresh --verify            # must match fresh.json
python -m quotedesk.evals --folder evals/blind-1 --out evals/results/blind-1-after.json --verify
python -m quotedesk.evals --folder evals/blind-2 --out evals/results/blind-2-after.json --verify
python -m quotedesk.evals --folder evals/blind-2 --ids 001-035 --out evals/results/blind-2-plain-after.json --verify
python evals/ablation.py --verify                     # every edge of the graph switched off
python evals/oracle.py C001 VTE-08035-8Z=500 DAD-08-Z=200    # the second price list, by hand
python scripts/review_check.py                        # the reviewer's messages: must match the stored acceptances
python scripts/simulate.py --check                    # must match docs/simulation.json
python scripts/e2e_check.py                           # the running server, killed in the middle; MCP over stdio; CLI
python scripts/mutation_check.py                      # every injected bug must break a test
python scripts/render_check.py --url http://127.0.0.1:8162   # needs Playwright with Chromium, not in the lock file
```

## How it works

```
mail ─► reader: read ⇄ account for every word (model only where something is open, quotes verified)
          └► pricer: search ─► attributes ─► what no item explains reopens the message ─► price ─► totals re-added
               └► draft ─► interrupt: a person   confirms or corrects ─► pricer
                                                 asks ─► interrupt: the customer ─► his answer, read as strictly ─► pricer
                                                 approves ─► catalogue, rules and dates checked again ─► outbox
```

* **Every segment is accounted for, whole.** A segment is a row with no word left over, an entry of a closed list of greetings, openings and
  closings, or a line of the signature block in a strict form. Anything else is an *open part*, whatever its words: shown in full, it holds every
  line it could concern. There are no harmless words.
* **Parts are confirmed one by one**, and only those with no number, no negation and no word that changes or cancels. Other parts are dealt with in
  the lines, one line at a time, or asked about. What cannot be read here blocks the approval. A decision is bound to the page it was taken on.
* **A line is taken only when nothing about it is in doubt**: no attribute contradicts, no other item fits equally well, every
  word and number of the line is explained by the item itself. Everything else keeps its candidates, the missing attribute and a
  ready question for the customer.
* **An answer is read like a new message.** It settles a line only if all of it is understood; otherwise it settles nothing.
* **A model may add, never remove.** Its candidates must be quoted from the text and always wait for a person; a doubt of the rules stays.
* **Prices in code**, in `Decimal`: packs, cascade discounts, quantity tiers, transport by weight and zone, VAT with its
  exemptions, margin floor, stock shared between lines. Nothing in a message is ever a price. Totals are added again in cents by another node.
* **Days between steps.** Each step is in Postgres before the next (`durability="sync"`); a run waits on an interrupt; a worker
  holds it by a lease; the decision is recorded before the graph acts on it and is bound to the hash of the draft, text included. Before
  sending, dates, catalogue, stock, prices and rules are checked again; whatever changed sends the draft back to the person. State has a
  version and migrations, and the key of a message does not depend on its wording.
* **Memory needs a person twice.** A correction becomes a proposed rule (this customer's code; this customer's usual finish),
  a manager approves it, and it never wins over what the message says. A revoked rule stops a waiting draft.
* **Append-only, hash-chained audit** for every decision; the head is stored apart, so a missing end shows.

Why each of these: [`docs/DESIGN.md`](docs/DESIGN.md).

## Tested

* 954 tests on a real Postgres with pgvector, branch coverage 92.5%; ruff, mypy (strict), bandit, pip-audit clean.
* **Two audits by other model sessions.** 36 findings of critical, high or medium weight in the first ([`tests/test_audit.py`](tests/test_audit.py)), 15 in the second
  ([`tests/test_audit2.py`](tests/test_audit2.py)), each with tests named after it; [`docs/DESIGN.md`](docs/DESIGN.md) tells what changed. A last
  look after both found that symbols were skipped unread ("❌" after a row, ">10"): fixed, with tests; the numbers above did not move.
* **Killed processes** ([`tests/test_crash.py`](tests/test_crash.py)): a worker process is killed inside a named node, between
  approval and sending, and after the outbox write but before the checkpoint; another process finishes, once.
* **The real server** ([`scripts/e2e_check.py`](scripts/e2e_check.py)): 33 checks against a live process, killed while working
  ([`e2e.json`](evals/results/e2e.json)), and 24 against the container, read-only, uid 10001, also killed
  ([`e2e-container.json`](evals/results/e2e-container.json)).
* **184** injected bugs ([`docs/mutation-results.json`](docs/mutation-results.json)): each names the tests that must fail, and counts as caught only
  if one of *those* fails. The first full run of this list caught 170 of 181. For ten the tests were
  sharpened (and one check made twice was removed); one had become redundant, because the hash of the message covers the recipient, and was dropped. Four came with the symbol fix below. Now 184 of 184.
* **Rendered pages** ([`render.json`](evals/results/render.json)): every demo screen at 1280 and 375 px, light and dark, in Chromium:
  no overflow, no cut text, AA contrast, no console error.
* **Hostile mail**: instructions, text hidden by twenty kinds of style, zero-width characters, headers of 200 kB, 4,000 nested parts, broken
  HTML: nothing hangs, nothing is obeyed, what is set aside or cut is listed.

## Limits

* **No real customer has written to it.** The mail is synthetic and all other authors were language models. The first blind run was
  clearly worse than the author's own sets; expect the same of the next stranger.
* **It is an assistant.** On plain mail 31% of the clear lines are taken with no person, on messy mail none; 47 of 57 requests of the second set wait for
  somebody. That is the price of accounting for whole segments with a hand-written list.
* **A delivery date, a reference number, a company slogan, a second polite sentence the list does not have** hold the lines. Dates and
  numbers cannot be confirmed away: each line has to be decided. It is tedious, and it is meant to be.
* **A person who accepts line after line without reading sends what was read wrong**: 8 lines of the second blind set, 3 of the first.
* **The list of words that forbid a confirmation is a list**, and a change said without any of them ("per la linea nuova ne basta la metà" is
  caught, a purely implicit one is not) can be confirmed by a person who misreads it.
* **An unread attachment blocks the quote for good**, also when it is only a brochure. Small inline images count as logos and are not looked at.
* **HTML beyond a short list of harmless formatting holds the lines**: most mail written in Outlook does. That is tedious too.
* **Wrong lines that are read without doubt remain possible**: a drawn table, a handwritten unit, a trade name this vocabulary reads otherwise.
* **7 of 15 and 18 of 25 other messages are closed as no request**; the rest reach a person, who can close them or say that they are requests.
* **The vocabulary is written by hand** for one trade (fasteners, bearings, seals, pneumatics, electrical, safety) in Italian. Another
  trade needs its own attributes; an unknown word stops a line, it does not guess.
* **The vectors are hashed character n-grams**, not a language model: they know spelling, not meaning.
* **PDF, Excel and image attachments are not read.** The page says so, the lines are held, and somebody must open them. CSV and text are read.
* **The injection label is narrow** (2 of 4 requests with instructions got it in the second set, 5 of 6 in the first; all showed the text as not understood). The defence is
  structural: no price, approval or sending comes from text.
* **The audit chain shows tampering, it does not prevent it**: whoever owns the database can rewrite the chain and its head; `quotedesk.cli
  audit` prints the head so that it can be written down elsewhere.
* **The price oracle is a second program, not a second author**: same rules, same data files, no shared code.
* **LangGraph's checkpoints repeat what the run row also holds** (the draft shown on the page). It costs disk, and it is what lets any
  process continue any run.
* The simulated operator knows the right answer; a real one does not always.
* One process and one Postgres; no mailbox, ERP or accounting connection.

**Not tested against the live service:** the model reader (only fakes), SMTP/IMAP (not implemented), any reverse proxy or public deployment.

## AI and privacy

* With the default settings no AI model is involved and nothing leaves the machine. Two fields of the trace say so: 0 tokens, 0 $.
* With `QUOTEDESK_MODEL=1` and a key, the body of messages the rules are unsure about goes to Anthropic's API, without the
  sender's address and signature. Every line that comes back must be quoted from the text and is verified in code; the page
  says which lines a model read. It can be wrong. It never sees prices and cannot approve anything. It is always off in the public demo.
* Demo workspaces are separate per visitor and are deleted, checkpoints included, after some hours without use or on request.

## Data and licences

Code: MIT, © 2026 Mykhailo Zvir. `data/` and `evals/dev/` are generated by `src/quotedesk/synth/` from seeds; companies, people,
codes and prices are invented (`.example` domains). `evals/review/`, `evals/blind-1/` and `evals/blind-2/` hold the messages of the other authors. Fonts: IBM Plex Sans and Mono
(SIL OFL, `src/quotedesk/static/fonts/`). Icons: Lucide (ISC). Norm numbers (DIN, ISO) are used as names only.

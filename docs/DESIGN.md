# Design notes

Why the product is built the way it is. Numbers live in the README and in `evals/results/`; this file explains the
choices behind them.

## The job

An industrial supplier receives quote requests by e-mail: lists, tables, forwarded threads, "idem M10", "2 scatole",
half-remembered codes. Somebody reads them, finds the items, works out the discounts and writes back. Two errors cost
money: quoting the wrong thing with confidence, and losing a line in silence. Both are worse than asking. So the whole
design serves one rule: **take a line only when nothing about it is in doubt, and show everything else to a person with the
one question that settles it.**

## Why a graph, and where LangGraph earns its place

The work is not a chain. Reading may have to be repeated (the lines are in the forwarded message, one line names two products),
the catalogue may show that words of a line mean nothing it knows, a person may correct and approve only days later, a customer may have to answer first. That is
a graph with cycles and long waits, and it must survive the process that started it.

```
ingresso ─► lettore ─► prezzatore ─► bozza ─► approvazione (interrupt) ─► invio ─► (something changed) correggi
                                       │  │  └► domanda ─► attesa_cliente (interrupt) ─► risposta_cliente ─► prezzatore
                                       │  └► correggi ─► prezzatore
                                       └► chiudi
lettore     leggi_regole ⇄ conta,  then leggi_modello ─► verifica_citazioni where something is open and a model is set
prezzatore  cerca ─► contraddizioni ─► calcola ─► verifica_totali
```

* **The verifier has work to do.** `conta` subtracts what was read from the message and asks the reader for another reading of exactly
  the lines it cannot explain, piece by piece; of two readings it keeps the one that explains more (`reader.cost`). At most four passes.
* **The pricer answers the reader.** `contraddizioni` knows the catalogue: words of a line that no item explains become an open part
  of the message and hold the other lines; a line that may be about another one ("Viti: 5000" under "500 viti TE M8x35") holds that one.
* **What each edge is worth is measured** (`evals/ablation.py`). Without the second reading 49 of 1,063 lines of the development set,
  19 of 362 and 8 of 257 of the blind mail are not read as rows (they are listed as not understood); without the edge from the catalogue to
  the message, 57 of 280 sentences that change a request let a line through. Two other cycles of the first version were removed because they changed nothing: a second,
  wider search, and an edge from the pricer back to the reader. The sub-graphs themselves could be plain functions; what LangGraph carries
  is the state between steps, the interrupts and the recovery.
* **State is plain JSON with a version.** Amounts are strings, dates ISO. `runtime.upgrade` runs before every node and brings an
  older state up to date; a state of a newer release is refused with a message, unknown fields are ignored, an article that has left the
  catalogue becomes "not found". A checkpoint written by one process is readable by any other and
  contains no pickled objects; a test walks a real checkpoint and checks it.
* **`interrupt` for people.** The graph stops; the run row in Postgres says what it waits for and on which interrupt. Hours
  or days later a decision is recorded (below) and the graph continues with `Command(resume={interrupt_id: decision})`. The
  interrupt id matters: if the process dies after acting on a correction but before the row is updated, the old decision
  must not be applied to the next question.
* **`durability="sync"`.** Each step is in Postgres before the next one starts. Slower than writing in the background, and
  the reason a killed process loses at most the step it was in.

## Runs, leases, and what happens when a process dies

A run is a row with a status and a lease. A worker claims it with `FOR UPDATE SKIP LOCKED`, renews the lease while it works,
and stops if it lost it. A run whose lease expired is claimed by any other worker, which asks the checkpointer where the
graph was and continues there. Tests start a worker process, kill it inside a named node, and let another process finish:
finished steps are not repeated, the interrupted one is, and the quote is the same as that of an undisturbed run.

The dangerous moment is between writing to the outbox and checkpointing that fact. The outbox has a unique key (run, kind,
round): "the quote of this run", "the question of round 2". It does not depend on the wording, so a process that restarts with a new
template or a new price finds the earlier row and returns it: one message, one number.

The other dangerous moment is the time between the approval and the sending. `stale` runs at both: the validity date, the
calendar (a promised date may have passed), every price, the stock, the articles, and the memory rules the draft used. Whatever changed
sends the draft back to the person, recalculated, and says what it was.

## A decision is a record before it is an action

`Desk.decide` checks, in one transaction: the run waits for exactly this kind of decision, the draft's hash is the one the
person saw, no line is open, the role is enough. It stores the approval (unique per interrupt: a double click is one
decision), the pending decision and an audit entry. Then the graph acts, checks the decision again (it trusts nobody, not
even the service), and the outbox checks a third time that an approval of *this* hash exists. The hash covers lines,
amounts, recipient, exclusions, the text of the mail, the message received, every open part, what holds each line and what was
confirmed. A decision also carries the version of the page it was taken on (draft, question, answers nobody has used): a stale page is
refused. What is sent is the stored text.

A customer's answer is stored, recorded as a decision and marked as used in one transaction, under the same lock as the operator's
decision and the sending. A crash leaves nothing half done and the mail is delivered again; of two who decide at once one sees the other;
an answer that arrives between the approval and the sending stops the sending.

## Reading: rules first

The reader is deterministic. It splits the message into roles (new text, quoted, forwarded, signature, legal footer),
turns HTML tables and CSV attachments into rows, finds quantities after masking everything that is a size, a norm, a code, a date
or a price, follows headings and "idem", joins wrapped lines, and cuts one sentence into several lines only where both
halves name a product and each has its own quantity. Two strong quantity signs that disagree are not resolved: the line is
flagged.

**Every segment is accounted for, whole** (`account.py`). The first version looked for sentences that cancel, correct or multiply. The
second subtracted harmless words and patterns; an audit put harmless words together into harmful sentences ("Via la seconda riga, grazie"
was an address, "Annullate. Giulia" a signature, "50000 pezzi" contact data). So no word is harmless any more. A segment of the subject,
body, attachment, signature or footer is accounted for only if it is

* a row read as a request line, with no word left over;
* exactly one entry of a closed list of greetings, openings and closings (there is no free place in an entry; the only names are the
  sender's and his company's, and a display name that contains an instruction is none);
* a line of the signature block, which starts right after a closing and has no gaps, in the strict form of a name, role, phone
  number, full address, tax number or the sender's own domain; or a whole known legal notice.

Everything else is an *open part*, whatever its words: a delivery date, a reference number, a second closing sentence the list does not
have, the older message below. It is shown in full and holds every line it could concern.

**What a person may do about a part.** Each part is decided by itself. "It does not change the lines" is offered only for a part with no
number, no negation and no word that changes or cancels. Any other part releases nothing: the lines are decided one by one, with the parts in
front of the person, and the approval acknowledges each remaining part by its own digest. A part that arrives later holds the lines again.
What cannot be read here (an unread attachment, text cut at a limit) blocks the approval for good. That a message asks for a price at
all is a separate choice.

**Formatting is part of the message.** An HTML mail is taken as it reads only if every tag, attribute and style declaration is on a
short list that can hide nothing; otherwise what is odd is told and holds the lines. The plain and the HTML version must have the same words.

**A customer's answer goes through the same function**, legal notice included. Only the lines of our own question may be quoted back. It
settles a line only if nothing else is in it but the product's name, a value that was asked for, or a quantity; "riga 2" settles nothing,
because the customer's rows are not our question numbers.

**The model** (Claude, structured output) is asked only where the rules are unsure, only when configured, and never in the
public demo. Its answer is kept line by line only if code finds the quoted words in the cited lines, the quantity inside the
quote, and no word that is not in the mail. It adds candidates for open parts; it changes no line of the rules, removes no
doubt, and nothing it adds is taken without a person. The signature and
the sender's address are not sent. It has been run only against fakes, and no published number comes from it.

## Matching: search proposes, attributes decide

* **Embedding.** Hashed word tokens and character 3- and 4-grams in 512 signed buckets, in pgvector. It is not a language
  model: it knows spelling, not meaning. Chosen because it is free, offline, identical on every machine, and easy to beat by
  anybody who wants to plug a real model into the same table. Exact scan, no approximate index: 1,500 rows do not need one,
  and the result is deterministic.
* **BM25** over the same tokens, and **reciprocal rank fusion** of the two. If Postgres is slow or away, BM25 answers alone
  and the trace says so.
* **Attributes decide.** `attrs.parse` turns text into *attribute → acceptable values* ("inox" allows A2 and A4, "viti"
  four families). An item is taken only if nothing contradicts, no other item fits equally well, and every word and number
  of the request is explained by the item, one by one: a word that gives an attribute another value contradicts, even if the rest of
  the line said the right one ("6204 2RS ZZ", "M8x35 M10"). "Viti M8x40 sinistre" is not taken, because "sinistre" explains nothing in the catalogue.
  "2RS o ZZ" is not taken, because the choice is the customer's. A code that contradicts its description, an item out of
  range, a code one character away from ours: a person.

The retrieval table in the README shows what each layer adds on the dev set. The last row is 100% because the attribute
parser and the generator share an author; read it as "the two agree".

## What the outside readings changed

**A review** before the first version: a model session wrote 85 messages and 273 one-word traps. 9 of 72 lines taken alone were wrong and 4 of 185
were lost (`evals/results/review-1.json`, totals only). It led to the stricter rule for words, to tables that ask when two columns could be the
quantity, to a time bound on every regular expression that meets untrusted text, and to a pass that looked for correcting sentences.

**An audit** of that version by a second session, with the source: 11 critical, 15 high and 10 medium findings. Most critical ones were one
fault: the pass that looked for sentences. It was replaced as described above. Others: a decimal comma read as thousands, customer answers
read loosely, a rule that won over the line, a model that could clear a doubt, a double sending after a change of template, drafts sent after
their date, checkpoints of an older release, mail as servers really store it, text hidden by styles the parser did not know, internal
notes on the customer's PDF, the same stock promised twice. `tests/test_audit.py` has one test per finding. The evaluation was audited
too: invented lines and lines taken from other mail now count as wrong, the oracle (`evals/oracle.py`) shares no code and takes items and
quantities from the truth, the line lists are published, and a careful baseline stands beside the naive one.

**A blind set** by a third session that saw only the catalogue and `evals/HOLDOUT_FORMAT.md`: the first column of the README. Its messages are
kept in `evals/blind-1/` with the first result and are development data since.

**A second audit** found nine critical or high ways through the accounting above (N1 to N5), a page that confirmed parts nobody had seen, a late
answer that a stale approval overran, an answer lost in a crash (N6 to N8) and a button that released a whole message (N9). The accounting
was replaced by whole segments, confirmation by part, and the decision bound to the page. `tests/test_audit2.py` has one test per finding.

**A second blind set**, plain and messy halves, is the first table of the README. It was scored once on the frozen code, before that round.

What was not followed literally: a price list cannot be checked by an oracle with another price list, so the oracle reads the same two data
files; the lines of the first review cannot be published because they were never recorded.

## Prices

Only `pricing.py`, only `Decimal`, rounding half up where the Italian practice rounds, each step visible on the quote: pack
rounding (always up), cascade discount ("40+10"), quantity tier, handling fee below the minimum order, transport by weight
and zone, VAT once on the taxable total, two VAT exemptions with their article of law. A margin floor and unknown customers
need a manager. Nothing in the e-mail is ever used as a price or a discount. Two independent checks: a node of the graph
re-adds the totals in integer cents before anybody sees them, and the evals compare every quote with an oracle written in exact
fractions that shares no code with the engine and takes articles and quantities from the truth (the price list itself is, of course, the same).

## Memory

*Short*: the run's state and the customer's answers on that thread. *Long*: when a person corrects a line, the correction
becomes a **proposed** rule, in one of two narrow shapes (this customer's code means this item; this customer, when he does
not say the finish, means zinc). A size can never become a habit. Only a manager can approve it, contradicting rules are
refused, it can be revoked, and it never wins over what the mail says: matching still compares every stated attribute. The
rules are in an ordinary table rather than LangGraph's Store, because their life (proposed, approved, revoked, by whom) and
their audit are relational.

## Hostile mail

Everything in a message is data. Lines that try to give orders to a machine are reported, struck through on the page, and hold
the other lines like any text that was not understood. But the filter is not the defence, and is easy to word around. The defence is structural: prices come from the price
list, nothing is sent without a recorded approval, each node has a closed list of tools (reading cannot price, pricing cannot
send), the model's words are checked against the text, zero-width and direction characters are removed before any rule sees
the text, hidden HTML is set aside and listed, and the size of everything is bounded.

## Audit

One append-only table with a hash chain per workspace, written inside the transaction of the action it records. A trigger refuses updates,
deletes and truncation; the only exception is the purge of a whole expired demo workspace, which names it. Whoever has full rights on the
database can still disable the trigger, and then the chain shows it. The head of each chain is stored in a table of its own, so a
missing end shows too; a chain rewritten as a whole, head included, does not, unless the head was written down elsewhere
(`quotedesk.cli audit` prints it).

## The console

Italian, because the people who would use it are. Server-rendered; `script-src 'none'` everywhere except the page of a run in
progress, which loads one self-hosted file through a per-response nonce and an integrity hash; that file only reads the event
stream and reloads the page at the end. Without JavaScript the page refreshes itself. Charts are SVG drawn on the server.

**Direction: "la riga e la sua origine".** The unit of the product is a line and the place it came from. The message is on
the left, numbered like a ledger; each line that was read carries a numbered tag, and the same tag marks the card on the
right. Petrol is the one accent and belongs to that tag, to the station the graph is in, and to the next action. Amber means
"a person decides", and nothing else is amber. White ground, graphite text, IBM Plex. The graph is drawn as the stations of a
production line, because that is what the customer's customers run.

**Demo.** Each visitor gets a workspace of his own under an unguessable cookie; every query is scoped to it; it is deleted,
checkpoints included, after some hours without use or at once on request. Starting one is a POST, so crawlers do not create
them. With `QUOTEDESK_DEMO=0` there are accounts (scrypt, session tokens stored as hashes) and one workspace.

## What it deliberately does not do

Send e-mail, read a mailbox, learn without a person, negotiate, guess. The outbox is a table.

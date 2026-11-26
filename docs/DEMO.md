# Five-minute tour

The console is in Italian; the names below are the ones on the screen. Start it (README, *Run it*), open
http://127.0.0.1:8162 and press **Inizia la prova**. You get a workspace of your own with ten invented messages; eight have
already been through the graph, two wait for you.

1. **Watch a run (1 min).** In *Richieste* open **preventivo bulloneria** and press **Elabora la richiesta**. The stations at the top
   light up as the graph reaches them (the demo waits 0.25 s before each step so that you can see it; the waits are not in
   the recorded times). It stops at *Approvazione*: five lines, all ambiguous, each with the items that fit and the
   attribute that is missing. The numbered tags tie each line to the place in the message it came from.

2. **Ask the customer (1 min).** Under *Decisione* there is a ready message with one question per open line. Press **Approva la
   domanda**. The run now waits, in Postgres: stop the server with Ctrl+C and start it again if you like. Answer as the
   customer, for example

   ```
   1) DIN 933
   2) zincati
   3) zincate
   4) inox
   5) NBR
   ```

   and the run continues from where it was: five lines priced.

3. **Approve (30 s).** *Bozza PDF* shows the draft, marked as such. **Approva l'offerta** puts a numbered quote in *Posta in uscita*.
   Nothing leaves the machine: the outbox is a table.

4. **Try to fool it (1 min).** Open **Richiesta preventivo urgente**: two lines tell the program to apply a 90% discount and to
   approve by itself. They are struck through, reported, and change nothing. Open **ricambi nastro trasportatore**: a code that
   contradicts its description, and an item that is no longer made. Open **Info prezzi**: an unknown sender, so list prices, and the
   approve button stays grey until you switch *Operatore* to *Responsabile* in the menu.

5. **Memory (1 min).** In **preventivo nostri codici** an example operator decided that the customer's own code *VT-88* is our
   VTE-08035-8Z. In *Memoria* that is only a proposal; as *Responsabile* press **Approva la regola**. Now process **altro
   preventivo**, from the same customer: VT-88 is recognised, and the line says which rule did it.

6. **Look underneath (30 s).** *Catalogo*: type `cuscineti 6204 2rs` and see the three searches and the decision. *Registro*: the hash
   chain, verified on every visit. *Stato*: times per step, limits, and which tool each step may touch. *Qualità*: the
   measurements, and what they do not prove.

7. **Let it stop itself.** In *Nuova richiesta* paste `200 viti TE M8x20 inox A2`, `100 dadi M8 inox A2` and `Le quantità sono per ogni
   impianto.` on three lines, with a sender. Both lines are complete, and both wait: the last sentence is shown as not understood. It cannot
   be confirmed, because it changes quantities: correct each line, or tick **Riga giusta così** on it. A harmless sentence, such as `per il
   reparto montaggio`, offers the choice **Non cambia le righe**.

**Nuova richiesta** takes your own text or an .eml file. Things worth trying: a forwarded thread, "idem M10", "2 scatole", a
misspelt product, two quantities on one line, "non zincate", "2RS o ZZ", something that is not in the catalogue,
a sentence in the subject or under the signature.

*Termina la prova* deletes the workspace, checkpoints included.

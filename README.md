# finance-agents

Two small accounts-receivable tools on a synthetic ledger:

- `reconciliation/` matches bank-statement lines to open invoices.
- `collections_agent/` decides what to do about each unpaid invoice and drafts the reminder emails.

## Why

Finance teams spend hours each week matching incoming payments to invoices and chasing late payers by hand.
Most of that work follows rules, but the rules break on messy bank memos, partial payments and disputed invoices.
The useful part is automating the routine 90% safely and handing the rest to a person with the reason attached.

## Run it

```
pip install -r requirements.txt
python generate_data.py            # 40 customers, 200 invoices, ~100 bank lines (seed 7)
python run_demo.py                 # writes samples/
```

`python -m pytest` runs the tests. No API key needed. To use an LLM, set
`OPENAI_API_KEY`, `MODEL` and, for non-OpenAI providers, `OPENAI_BASE_URL` (any OpenAI-compatible endpoint).

## What happened on the sample run (offline, seed 7)

Reconciliation, 102 bank lines:

```
auto-matched        91 / 102 (89.2%)   70 full, 21 partial payments
  reference+amount             46
  reference, partial amount    21
  payer name+amount            18
  payer name+invoice combo      6
wrong matches        0   (checked against the generator's ground truth)
exceptions queue    11   10 are not customer payments (tax refund, Stripe payout, interest),
                          1 is a payment that two different invoice combinations add up to
```

So 91 of the 92 lines that were real customer payments were matched, none incorrectly.

Collections, 111 invoices still open after reconciliation, as of 2026-12-01:

```
customers by segment   13 reliable, 11 slow, 14 at risk, 2 new
final action           28 firm reminder, 17 gentle reminder, 34 call task, 2 escalate,
                       6 held (disputed), 5 deferred (customer contacted < 5 days ago), 19 not due yet
touches                32 customers: 20 emails drafted, 12 call tasks
guardrail violations   0
```

A drafted email (template mode), from `samples/collections/drafted_emails.md`:

```
Subject: Overdue: EUR 10,270.72 outstanding

Hello Nordvik Studio Ltd accounts team,

Following up on the invoice(s) below, which are now overdue.

- INV-10016: EUR 7,875.49, due 2026-11-08 (23 days overdue)
- INV-10095: EUR 950.00, due 2026-10-19 (43 days overdue)
...
```

## Design notes

Reconciliation (`reconciliation/matcher.py`)

- Deterministic rules run first: invoice reference in the memo plus matching amount; reference with a smaller
  amount is a partial payment; otherwise the payer name is fuzzy-matched to one customer and the amount has to
  equal exactly one open invoice or exactly one combination of 2-4 of them.
- References are parsed loosely (`INV10012`, `inv 10012 payment`, `INV-1O012` with a letter O).
- A payer name only resolves if one customer clearly wins; "LUMEN" with two Lumen customers resolves to nobody.
- If a rule finds more than one valid answer, the line is ambiguous. It is retried after all other lines are
  applied (another line may have settled one of the candidates), then sent to the LLM, which can only pick one
  of the listed candidates and must report confidence >= 0.8. Without an LLM it goes to the exceptions queue.
- Money is integer cents throughout.

Collections (`collections_agent/`)

- A LangGraph pipeline: segment -> decide -> guardrails -> draft -> audit.
- Segments come from payment history: average days late and number of past disputes.
- Each segment has its own escalation ladder (gentle reminder, firm reminder, call task, escalate). Balances
  over EUR 25k that are 30+ days late go straight to a call.
- Guardrails live in plain code (`policy.py`), not in the prompt:
  - disputed invoices are held and never appear in an email;
  - at most one touch per customer per run, and none within 5 days of the last contact;
  - one email covers all of a customer's chased invoices; if any of them needs a call, the call covers all.
- Every LLM draft is checked before use: it must list exactly the invoices in that touch, mention no disputed
  invoice, and avoid words that do not fit the tone (no "legal" or "debt collector" in a gentle reminder).
  A draft that fails is replaced by the template and the reason is recorded.
- The last graph node audits the whole run and the script refuses to write output if anything fails.

## Limitations

- The data is synthetic. Real bank memos and customer names are messier, and the thresholds here were not tuned
  on real collections outcomes.
- Single currency. No FX, bank fees deducted from payments, credit notes or overpayments on account.
- Non-customer lines (tax refunds, payouts, interest) end up in the exceptions queue; a real system would
  classify them with their own rules.
- The subset search for multi-invoice payments is capped at 12 open invoices per customer and 4 per payment.
- The sample outputs were produced offline, so the drafted emails are templates. The LLM paths are covered
  by tests with a stubbed model, not by a live run.
- Nothing is sent. The output is a plan and drafts for a person to approve.

## Layout

```
generate_data.py           synthetic ledger, payment history, contact log, bank statement (+ ground truth)
llm_client.py              OpenAI-compatible client with offline fallback
reconciliation/            matcher.py (rules + LLM fallback), run.py (CLI, metrics)
collections_agent/         policy.py (segments, ladder, guardrails), drafting.py, graph.py (LangGraph)
run_demo.py                reconcile, then chase what is still open
samples/                   outputs from the run above
tests/                     guardrail and matching edge cases
```

## Business-verification evidence example

Run `python evidence_review.py samples/business-evidence.json` to check three synthetic cases. The script checks whether a claimed legal name and registration ID cite matching observations for the same entity and field. Conflicting evidence goes to a reviewer even when the claim cites a matching source. The output includes the conflicting observation IDs so a reviewer can trace the discrepancy. It checks consistency of supplied observations only. Source authenticity, regulatory decisions, and document extraction remain outside the example.

## Independent reconciliation grader

After generating the ledger and running the demo, run `python -m reconciliation.grade data/bank_truth.csv samples/reconciliation/matches.csv`. The grader reads the answer key separately from the candidate's CSV and calculates exact invoice-set matches itself. It rejects incorrect or unknown matches and repeated IDs, and requires a configurable fraction of real payments to be matched. Omitted lines count as abstentions and do not improve coverage. Exit codes are 0 for a pass, 1 for a failing score, and 2 for an invalid input file. The public fixtures use synthetic data. In a real benchmark, the runner would keep evaluation answer keys separate from candidate execution.

## Invoice extraction with page citations

`invoice_review.py` checks extractor output before it goes into a draft bill. Each claim for the invoice number, purchase order, or total due must agree with the labeled field on its cited page. The reviewer gets the source lines and page numbers for each field. If two pages give different values for a field, the gate abstains even when the cited page supports the claim. A packet is marked `needs_review` whenever any required field abstains.

Run the five synthetic packets with Python 3.11 or later. The script uses only the standard library.

```sh
python invoice_review.py samples/invoice-review/documents.json samples/invoice-review/predictions.json --answer-key samples/invoice-review/answer-key.json
```

The fixtures cover a supported bill, conflicting totals, a missing purchase order, the correct total cited to the wrong page, and a misread total. The separate answer key labels fields with a normalized value or `null` when review is expected. The grader reports exact matches (including correct abstentions), coverage (accepted share), precision among accepted values, and each disagreement. Omitting `--answer-key` runs just the gate.

The documents are plain text split into pages. The gate recognizes three explicit labels, normalizes money with decimal arithmetic, and checks evidence inside one invoice packet at a time. It does not read PDFs, authenticate documents, reconcile a purchase order or receipt, or write to an ERP.

Built by Abdul Ahad Ali Khan - github.com/abdulahadalikhan12

# Expense claim pipeline

A command-line pipeline that reads `claims.csv` and the PDF documents, and gives each claim a category,
an amount in EUR and a decision (`APPROVED`, `REJECTED` or `MANUAL_REVIEW`) with a short explanation.
An AI model reads the documents; plain Python code applies the expense policy.

## How to run

Requires Python 3.10 or newer.

```
python -m pip install -r requirements.txt
```

Set the API key:

1. Create a free key at https://aistudio.google.com/api-keys.
2. Copy `.env.example` to `.env`.
3. Put the key after `GEMINI_API_KEY=`. The `.env` file is ignored by git.

An environment variable with the same name also works and takes priority.

```
python -m expense_pipeline          # writes results.csv
python -m unittest                  # offline tests, no API key needed
python evaluate.py                  # compares results.csv with tests/golden.csv
```

A first run takes about 3.5 minutes because requests are spaced out to respect the rate limit.
Options: `--claims`, `--documents`, `--policy`, `--output` and `--no-cache`.

## AI model

The pipeline uses Google Gemini, model `gemini-flash-lite-latest`, through its REST API.

- The free tier allows enough requests for 40 documents, with room for retries and repeated runs.
- The task given to the model is short text extraction and classification, which suits a small, fast model.
- It supports JSON output with a schema, so answers have a fixed structure.

`GEMINI_MODEL` and `GEMINI_RPM` in `.env` change the model and the request rate.

## How it arrives at the results

1. **Load.** Claims come from `claims.csv`, text from the PDFs (`pypdf`), limits and rules from `policy.json`.
2. **Check that it is a receipt.** Code looks for a title, the seller's tax ID, a document number and date with
   the same year, line items and a total, and checks the arithmetic. If anything is missing or inconsistent, the
   claim cannot be approved. A document without a total, such as a CV, goes to `MANUAL_REVIEW` without an AI call.
3. **Extract facts with AI.** There is one request per claim. The model returns the total, the line items
   (category, alcohol, personal use, nights), the type of transport, the client's name, and whether the
   business purpose is clear, missing or doubtful. It does not make the decision.
4. **Check the answer.** The total must equal the total printed in the PDF, and the line items must add up to
   it. If not, the model is asked again with the error described, up to three attempts in total.
5. **Decide in code.** `rules.py` applies the policy:
   - A duplicate or a credit note always goes to `MANUAL_REVIEW`.
   - Otherwise, any broken rule means `REJECTED`.
   - Otherwise, anything a person must judge means `MANUAL_REVIEW`.
   - Otherwise, the claim is `APPROVED`.
6. **Save** `results.csv`. The explanation is built from the rule that decided the claim.

The split is deliberate. Understanding text ("is this seller a hotel, or did it rent out a meeting room?") needs
a model. Comparing amounts with limits does not, and in code it is exact, repeatable and testable.

Duplicates are found by comparing the text of the documents, so the same receipt is caught even under another
file name.

### What the AI decides and what the code decides

The model makes the judgements that need understanding of text. The code turns them into a decision.

| Claim | Judgement by the AI | Rule in the code | Decision |
|---|---|---|---|
| 1 | Both items on the "client lunch" receipt are alcoholic drinks | Alcohol is not reimbursed | `REJECTED` |
| 5 | The hotel rented out a conference room, so this is `services`, not `accommodation` | Up to 200 EUR is approved | `APPROVED` |
| 10 | A game controller and a video game are personal, although the claim says "headset" | Personal expenses are not reimbursed | `REJECTED` |
| 11 | "misc" does not state a business purpose | A clear purpose is required | `REJECTED` |
| 33 | A business meeting is doubtful for a taxi ride at 03:10 on a Saturday | A doubtful purpose needs a person | `MANUAL_REVIEW` |

So the AI directly affects the outcome, but it cannot approve a claim that breaks a limit, and every decision can
be traced to one rule. The prompt is in `expense_pipeline/extraction.py`.

### Interpretation of the policy

The policy leaves some cases open. These are my choices:

- `amount_eur` is the amount on the document, also when the claim states a different one.
- A claim whose amount differs from the document is rejected.
- A description that says nothing about the expense ("misc") is rejected for lack of a business purpose.
- A purpose that is stated but does not fit the document, such as a business meeting in the middle of the night,
  goes to manual review, because a person can ask the employee.
- Both copies of a duplicate go to manual review.
- The 200 EUR limit applies to the sum of equipment, software and services on one document.
- If only some items are alcohol or personal, the claim goes to manual review instead of being rejected whole.
- Public transport needs no separate business purpose, but the amount must still match.

### Rate limits and errors

- Requests are sent one at a time, at most 12 per minute by default. Retries count towards that limit.
- HTTP 429, 5xx and network errors are retried up to six attempts with growing pauses. If the API says how long
  to wait, the pipeline follows it, up to two minutes.
- If a claim still fails, or its PDF cannot be read, it is written as `MANUAL_REVIEW` with the reason, and the
  run continues. The exit code is then 1.
- An invalid key or a used-up daily quota stops further requests immediately.
- Model answers are saved in `.cache/`, so a repeated run continues where the last one stopped. Changing the
  prompt, the policy rules or the model name makes new requests.

## Protection against regressions

`tests/golden.csv` holds the expected category, amount and decision for all 40 claims, written by reading each
document against the policy. The pipeline never reads this file. `evaluate.py` lists every difference.

For each change to the prompt or model I would:

1. Run the offline tests, which cover the rules, the answer checks and error recovery without the API.
2. Run the pipeline with `--no-cache` and then `evaluate.py`, and block the change if a result gets worse.
   A wrong `APPROVED` matters most, because it pays out money.
3. Repeat the run several times, since model answers can vary, and look at claims that change between runs.
4. Use a fixed model version in production. The `latest` alias can change without any change in this repository.
5. Add every mistake found by reviewers to the golden set, and keep a separate set that is not used while
   tuning the prompt, so the prompt does not become fitted to known documents.

## What I would improve with more time

- Read scanned documents and photos by sending the image to the model.
- Convert other currencies using the rate on the document date. They now go to manual review.
- Detect near-duplicates, such as two different scans of one receipt.
- Extend the golden set with mixed receipts, other languages and other layouts. The receipt check
  expects the English labels used in these documents, so other layouts now go to manual review.
- Verify the seller's tax ID in a public register. The receipt check finds incomplete documents, but not a
  well-made forgery.
- Give reviewers a simple screen with the document next to the explanation.

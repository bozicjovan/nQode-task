"""Command line entry point: python -m expense_pipeline"""
import argparse
import csv
import hashlib
import os
import sys
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from .document_check import find_document_problems
from .extraction import extract_facts
from .gemini import DEFAULT_URL, FatalModelError, GeminiClient, ModelError
from .loader import load_claims, load_env, load_policy, printed_total, read_pdf
from .rules import MANUAL_REVIEW, Result, decide

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="Process expense claims into results.csv")
    parser.add_argument("--claims", type=Path, default=ROOT / "claims.csv")
    parser.add_argument("--documents", type=Path, default=ROOT / "documents")
    parser.add_argument("--policy", type=Path, default=ROOT / "policy.json")
    parser.add_argument("--output", type=Path, default=ROOT / "results.csv")
    parser.add_argument("--no-cache", action="store_true", help="ignore saved model answers")
    args = parser.parse_args()

    load_env(ROOT / ".env")
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not api_key:
        print("GEMINI_API_KEY is not set. Copy .env.example to .env and paste your key there.")
        return 2
    client = GeminiClient(
        api_key,
        model=os.environ.get("GEMINI_MODEL") or "gemini-flash-lite-latest",
        rpm=float(os.environ.get("GEMINI_RPM") or 12),
        cache_dir=None if args.no_cache else ROOT / ".cache",
        base_url=os.environ.get("GEMINI_BASE_URL") or DEFAULT_URL,
    )
    policy, claims = load_policy(args.policy), load_claims(args.claims)

    texts, errors, same_document = {}, {}, defaultdict(list)
    for claim in claims:
        try:
            texts[claim.id] = read_pdf(args.documents / claim.document)
            same_document[fingerprint(texts[claim.id])].append(claim.id)
        except Exception as exc:  # one broken PDF must not stop the run
            errors[claim.id] = f"the document could not be read ({exc})"

    print(f"Processing {len(claims)} claims with {client.model}")
    results, fatal = [], None
    for number, claim in enumerate(claims, 1):
        text = texts.get(claim.id, "")
        error = errors.get(claim.id) or fatal
        result = None
        if text and printed_total(text) is None:
            # Without a printed total nothing the model says about the amount can be verified.
            result = Result(claim.id, "other", claim.amount, MANUAL_REVIEW, (
                f"The document does not look like a receipt: {'; '.join(find_document_problems(text))}. "
                "Check the attached file and ask the employee for the receipt; the amount is the claimed one."))
        elif not error:
            try:
                facts = extract_facts(client, claim, text, policy)
                others = [i for i in same_document[fingerprint(text)] if i != claim.id]
                result = decide(claim, text, facts, others, policy)
            except FatalModelError as exc:
                error = fatal = str(exc)
            except ModelError as exc:
                error = str(exc)
        if result is None:
            errors[claim.id] = error
            total = printed_total(text)
            result = Result(claim.id, "other", claim.amount if total is None else total, MANUAL_REVIEW,
                            f"Automatic processing failed: {error}. Check the whole document by hand.")
        results.append(result)
        print(f"[{number}/{len(claims)}] claim {result.id}: {result.category}, {result.amount:.2f} EUR, "
              f"{result.decision}")

    write_results(args.output, results)
    counts = Counter(r.decision for r in results)
    print("Saved " + str(args.output) + " - " + ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())))
    if errors:
        print(f"WARNING: {len(errors)} claims were not processed automatically: {', '.join(errors)}")
        print("First error: " + next(iter(errors.values())))
        return 1
    return 0


def fingerprint(text: str) -> str:
    """Identical content gives the same value even if the PDF files differ."""
    return hashlib.sha256(" ".join(text.split()).casefold().encode()).hexdigest()


def write_results(path: Path, results: list[Result]) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "category", "amount_eur", "decision", "reasoning"])
        for r in results:
            writer.writerow([r.id, r.category, f"{r.amount.quantize(Decimal('0.01'))}", r.decision, r.reasoning])


if __name__ == "__main__":
    sys.exit(main())

"""Loading of claims, PDF text, the policy and local settings."""
import csv
import json
import os
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from pypdf import PdfReader


@dataclass
class Claim:
    id: str
    employee: str
    submitted_date: str
    amount: Decimal
    description: str
    document: str


def load_env(path: Path) -> None:
    """Read KEY=VALUE lines from .env; real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def load_policy(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_claims(path: Path) -> list[Claim]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return [
            Claim(
                id=row["id"].strip(),
                employee=row["employee"].strip(),
                submitted_date=row["submitted_date"].strip(),
                amount=Decimal(row["amount_eur"].strip()),
                description=row["description"].strip(),
                document=row["document"].strip(),
            )
            for row in csv.DictReader(f)
        ]


def read_pdf(path: Path) -> str:
    pages = PdfReader(path).pages
    text = "\n".join(p.extract_text(extraction_mode="layout") or "" for p in pages)
    lines = (re.sub(r" {3,}", "   ", line.strip()) for line in text.splitlines())
    text = "\n".join(line for line in lines if line)
    if not text:
        raise ValueError("the PDF contains no readable text (possibly a scan)")
    return text


def printed_total(text: str) -> Decimal | None:
    """The amount on the TOTAL line, used to cross-check the model."""
    match = re.search(r"^TOTAL\s+(-?\d+(?:\.\d{2})?)\s*EUR\b", text, re.M | re.I)
    return Decimal(match.group(1)) if match else None

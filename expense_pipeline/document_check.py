"""Checks, without AI, that a document has the parts every invoice or receipt must have."""
import re
from decimal import Decimal

from .loader import printed_total

TITLE = re.compile(r"\b(invoice|receipt|ticket|credit note)\b", re.I)
TAX_ID = re.compile(r"\b(?:Tax ID|VAT(?: ID)?)[ :]+(?=\w*\d)\w{6,}", re.I)
NUMBER = re.compile(r"\bNo\.\s*(\d+)/(\d{4})\b", re.I)
DATE = re.compile(r"\bDate:\s*\d{1,2} \w{3,9} (\d{4})\b", re.I)
# "Item   Qty   Price   Amount"
ITEM = re.compile(r"^.+?\s+(\d+(?:\.\d+)?)\s+(-?\d+\.\d{2})\s+(-?\d+\.\d{2})$", re.M)


def find_document_problems(text: str) -> list[str]:
    """Return what is missing or inconsistent; an empty list means it looks like a real receipt."""
    problems = []
    number, date, total = NUMBER.search(text), DATE.search(text), printed_total(text)
    items = [tuple(map(Decimal, match)) for match in ITEM.findall(text)]

    if not TITLE.search(text):
        problems.append("it is not titled as an invoice, receipt, ticket or credit note")
    if not TAX_ID.search(text):
        problems.append("the seller's tax ID is missing")
    if not number:
        problems.append("the document number is missing")
    if not date:
        problems.append("the date is missing")
    if number and date and number[2] != date[1]:
        problems.append(f"the year in the document number ({number[2]}) differs from the date ({date[1]})")
    if not items:
        problems.append("there are no line items")
    elif any(abs(quantity * price - amount) > Decimal("0.01") for quantity, price, amount in items):
        problems.append("quantity times price does not give the amount of a line item")
    if total is None:
        problems.append("the total is missing")
    elif items and sum(amount for *_, amount in items) != total:
        problems.append("the line items do not add up to the total")
    return problems

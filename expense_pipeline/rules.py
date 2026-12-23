"""The policy step: plain code that turns facts into a decision."""
from dataclasses import dataclass
from decimal import Decimal

from .document_check import find_document_problems
from .extraction import money
from .loader import Claim

APPROVED, REJECTED, MANUAL_REVIEW = "APPROVED", "REJECTED", "MANUAL_REVIEW"
PURCHASES = ("equipment", "software", "services")


@dataclass
class Result:
    id: str
    category: str
    amount: Decimal
    decision: str
    reasoning: str


def main_category(facts: dict) -> str:
    totals: dict[str, Decimal] = {}
    for item in facts["items"]:
        totals[item["category"]] = totals.get(item["category"], Decimal(0)) + money(item["amount"])
    return max(totals, key=lambda category: abs(totals[category]))


def decide(claim: Claim, text: str, facts: dict, duplicate_ids: list[str], policy: dict) -> Result:
    category, total = main_category(facts), money(facts["total"])

    def result(decision, reasoning):
        return Result(claim.id, category, total, decision, reasoning)

    # Rules 9 and 10 send the claim to a person whatever else is true about it.
    if duplicate_ids:
        others = " and ".join(duplicate_ids)
        return result(MANUAL_REVIEW, (
            f"The same document ({facts['vendor']}, no. {facts['document_number']}) is also attached to "
            f"claim {others}. Check which claim is valid and that the expense is paid only once."))
    if total < 0 or facts["document_type"] == "credit_note":
        return result(MANUAL_REVIEW, (
            f"This credit note from {facts['vendor']} is for {total} EUR. Check that the original "
            "purchase was reimbursed and that the refund is deducted from it."))

    # Any violation rejects the claim; only then do open questions go to review.
    rejections, reviews, passed = check_policy(claim, text, facts, total, policy["limits"])
    if rejections:
        return result(REJECTED, " ".join(rejections[:2]))
    if reviews:
        return result(MANUAL_REVIEW, " ".join(reviews[:2]))
    return result(APPROVED, passed)


def check_policy(claim, text, facts, total, limits):
    rejections, reviews = [], []
    items = facts["items"]

    problems = find_document_problems(text)
    if problems:
        reviews.append(f"The document may not be a valid receipt: {'; '.join(problems)}. "
                       "Ask the employee for the original.")

    def spent(*categories):
        return sum((money(i["amount"]) for i in items if i["category"] in categories), Decimal(0))

    if facts["currency"].upper() != "EUR":
        reviews.append(f"The document is in {facts['currency']}, not EUR. Check the exchange rate "
                       "and the amount to reimburse.")
    elif claim.amount != total:
        rejections.append(f"The claim is for {claim.amount} EUR, but the document shows {total} EUR.")

    for flag, label in (("is_alcohol", "Alcohol"), ("is_personal", "A personal expense")):
        flagged = [i for i in items if i[flag]]
        names = ", ".join(i["description"] for i in flagged)
        if flagged and len(flagged) == len(items):
            rejections.append(f"{label} is not reimbursed, and the document contains nothing else ({names}).")
        elif flagged:
            amount = sum(money(i["amount"]) for i in flagged)
            reviews.append(f"{label} is not reimbursed: {names} ({amount} EUR). Check whether the "
                           "remaining items should be paid without it.")

    # Public transport is always approved, so it needs no separate justification.
    public_only = facts["transport_kind"] == "public" and all(i["category"] == "transport" for i in items)
    if facts["business_purpose"] == "missing" and not public_only:
        rejections.append(f"The claim has no clear business purpose: the description \"{claim.description}\" "
                          "does not say what the expense was for.")
    elif facts["business_purpose"] == "doubtful" and not public_only:
        reviews.append(f"The stated purpose \"{claim.description}\" is doubtful: "
                       f"{facts['purpose_note'].strip().rstrip('.')}. Check with the employee what it was for.")

    details = []
    meal = spent("meal")
    if meal > 0:
        client = facts["client_name"].strip()
        named = bool(client) and client.casefold() in (claim.description + "\n" + text).casefold()
        client_meal = facts["client_meal"] and named
        limit = limits["client_meal_eur"] if client_meal else limits["meal_eur"]
        kind = f"meal with a client ({client})" if client_meal else "meal"
        if meal > limit:
            extra = " The higher client limit needs the client's name." if facts["client_meal"] and not named else ""
            rejections.append(f"The {kind} costs {meal} EUR, over the {limit} EUR limit.{extra}")
        details.append(f"the {kind} of {meal} EUR is within the {limit} EUR limit")

    stay = spent("accommodation")
    if stay > 0:
        nights = sum(i["nights"] for i in items if i["category"] == "accommodation")
        limit = limits["accommodation_per_night_eur"]
        if nights < 1:
            reviews.append("The number of nights is not clear from the document. Check it against the "
                           f"{limit} EUR per night limit.")
        else:
            rate = money(stay / nights)
            if rate > limit:
                rejections.append(f"Accommodation costs {rate} EUR per night, over the {limit} EUR limit.")
            details.append(f"accommodation at {rate} EUR per night is within the {limit} EUR limit")

    purchases = spent(*PURCHASES)
    if purchases > 0:
        limit = limits["purchase_review_over_eur"]
        if purchases > limit:
            reviews.append(f"Equipment, software and services cost {purchases} EUR, over the {limit} EUR "
                           "limit for automatic approval. Check that the purchase was needed and agreed in advance.")
        details.append(f"the {purchases} EUR purchase is within the {limit} EUR limit")

    if facts["transport_kind"] == "public":
        details.append("public transport is always approved")
    elif facts["transport_kind"] == "taxi":
        details.append("the taxi ride was for business")

    if not details:
        reviews.append("The policy has no specific rule for this type of expense. Check whether it should be reimbursed.")
    summary = "; ".join(details)
    passed = f"{summary[:1].upper()}{summary[1:]}. The amount matches the document (\"{claim.description}\")."
    return rejections, reviews, passed

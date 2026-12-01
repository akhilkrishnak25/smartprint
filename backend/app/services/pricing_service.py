from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List

from sqlalchemy.orm import Session

from app.models import PricingSettings, PrintJob


def _q(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def get_pricing_settings(db: Session) -> PricingSettings:
    pricing = db.query(PricingSettings).order_by(PricingSettings.id.asc()).first()
    if not pricing:
        pricing = PricingSettings()
        db.add(pricing)
        db.commit()
        db.refresh(pricing)
    return pricing


def calculate_job_quote(
    db: Session,
    job: PrintJob,
    *,
    printable_pages: int,
    paper_size: str,
    color_mode: str,
    print_side: str,
    copies: int,
) -> Dict[str, Any]:
    pricing = get_pricing_settings(db)

    base_rate = Decimal(pricing.bw_price_per_page if color_mode == "bw" else pricing.color_price_per_page)
    paper_multipliers = {
        "A4": Decimal(pricing.a4_multiplier),
        "A3": Decimal(pricing.a3_multiplier),
        "Letter": Decimal(pricing.letter_multiplier),
        "Legal": Decimal(pricing.legal_multiplier),
    }
    paper_mult = paper_multipliers.get(paper_size, Decimal("1.000"))
    side_mult = Decimal(pricing.double_sided_multiplier if print_side == "double" else pricing.single_sided_multiplier)
    extra_copy_mult = Decimal(pricing.additional_copy_multiplier)

    unit_page_price = _q(base_rate * paper_mult * side_mult)

    if printable_pages <= 0:
        subtotal = Decimal("0.00")
        total = Decimal("0.00")
        min_applied = False
    else:
        first_copy = unit_page_price * printable_pages
        additional_copies = Decimal("0.00")
        if copies > 1:
            additional_copies = _q(unit_page_price * extra_copy_mult * printable_pages * (copies - 1))
        subtotal = _q(first_copy + additional_copies)
        min_payment = Decimal(pricing.min_payment_amount)
        min_applied = subtotal < min_payment
        total = _q(max(subtotal, min_payment))

    breakdown_lines: List[Dict[str, Any]] = [
        {
            "label": f"Base rate ({'Black & White' if color_mode == 'bw' else 'Color'})",
            "value": str(_q(base_rate)),
        },
        {
            "label": f"Paper size ({paper_size} × {paper_mult})",
            "value": str(paper_mult),
        },
        {
            "label": f"Print side ({'Double-sided' if print_side == 'double' else 'Single-sided'} × {side_mult})",
            "value": str(side_mult),
        },
        {
            "label": f"Effective rate per page × {printable_pages} page(s)",
            "value": str(_q(unit_page_price * printable_pages)),
        },
    ]
    if copies > 1:
        breakdown_lines.append(
            {
                "label": f"Additional copies ({copies - 1} × factor {extra_copy_mult})",
                "value": str(_q(unit_page_price * extra_copy_mult * printable_pages * (copies - 1))),
            }
        )
    if min_applied:
        breakdown_lines.append(
            {
                "label": "Minimum payment adjustment",
                "value": str(_q(total - subtotal)),
            }
        )

    return {
        "job_id": job.id,
        "document_name": job.original_filename,
        "printable_pages": printable_pages,
        "copies": copies,
        "color_mode": color_mode,
        "paper_size": paper_size,
        "print_side": print_side,
        "currency": pricing.currency,
        "currency_symbol": pricing.currency_symbol,
        "unit_page_price": unit_page_price,
        "paper_multiplier": paper_mult,
        "side_multiplier": side_mult,
        "subtotal": subtotal,
        "total_cost": total,
        "minimum_payment_applied": min_applied,
        "breakdown_lines": breakdown_lines,
    }

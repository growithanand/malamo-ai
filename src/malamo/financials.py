from collections.abc import Callable
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from operator import sub

from malamo.evidence import Metric, Unit

REPORTED_CONCEPTS = {
    "revenue": (
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
    ),
    "net_sales": (
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
    ),
    "operating_income": ("OperatingIncomeLoss",),
    "net_income": ("NetIncomeLoss",),
    "operating_cash_flow": ("NetCashProvidedByUsedInOperatingActivities",),
    "capital_expenditure": (
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",
    ),
}
# Read only when a year has no figure under the first concept: this line can
# include intangible assets, so the two are not interchangeable.
FALLBACK_CONCEPTS = {"capital_expenditure": "PaymentsToAcquireProductiveAssets"}

METRIC_LABELS = {
    "revenue": "Total revenue",
    "net_sales": "Net sales",
    "operating_income": "Operating income",
    "net_income": "Net income",
    "operating_cash_flow": "Operating cash flow",
    "capital_expenditure": "Cash capital expenditure",
    "revenue_growth": "Revenue growth",
    "operating_margin": "Operating margin",
    "net_margin": "Net margin",
    "free_cash_flow": "Free cash flow",
}


def _calculate(
    left: Metric,
    right: Metric,
    unit: Unit,
    formula: str,
    operation: Callable[[Decimal, Decimal], Decimal],
) -> Metric:
    inputs = left.evidence_ids + right.evidence_ids
    result = Metric(unit=unit, formula=formula, evidence_ids=inputs)
    if left.value is None or right.value is None:
        result.note = "A required input is unavailable."
        return result
    if unit == "percent" and right.value == 0:
        result.note = "The denominator is zero."
        return result

    with localcontext(Context(prec=50, rounding=ROUND_HALF_EVEN)):
        value = operation(Decimal(left.value), Decimal(right.value))
        if unit == "percent":
            result.value = value.quantize(Decimal("0.0001"))
        else:
            result.value = int(value) if value == value.to_integral_value() else value
    return result


def derived_metrics(
    reported: dict[str, Metric], prior_revenue: Metric | None, *, consecutive: bool
) -> dict[str, Metric]:
    growth_formula = (
        "(revenue - prior fiscal year revenue) / prior fiscal year revenue * 100"
    )
    if prior_revenue is None:
        growth = Metric(
            unit="percent",
            formula=growth_formula,
            note="Prior year is outside the report window.",
        )
    elif not consecutive:
        growth = Metric(
            unit="percent",
            formula=growth_formula,
            note="The reported fiscal periods are not consecutive.",
        )
    else:
        growth = _calculate(
            reported["revenue"],
            prior_revenue,
            "percent",
            growth_formula,
            lambda current, prior: (current - prior) / prior * 100,
        )
    return {
        "revenue_growth": growth,
        "operating_margin": _calculate(
            reported["operating_income"],
            reported["revenue"],
            "percent",
            "operating income / revenue * 100",
            lambda income, revenue: income / revenue * 100,
        ),
        "net_margin": _calculate(
            reported["net_income"],
            reported["revenue"],
            "percent",
            "net income / revenue * 100",
            lambda income, revenue: income / revenue * 100,
        ),
        "free_cash_flow": _calculate(
            reported["operating_cash_flow"],
            reported["capital_expenditure"],
            "USD",
            "operating cash flow - cash capital expenditure",
            sub,
        ),
    }

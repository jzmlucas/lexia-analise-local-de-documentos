"""Deterministic arithmetic for evidence-backed legal worksheets."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pydantic import BaseModel, Field


class Calculation(BaseModel):
    operation: str
    values: list[str] = Field(min_length=1, max_length=10000)
    rate: str | None = None
    periods: int = Field(default=1, ge=0, le=1200)
    source_ids: list[str] = Field(default_factory=list)


def calculate(request: Calculation) -> dict:
    try:
        values = [Decimal(item.replace(".", "").replace(",", ".") if "," in item else item)
                  for item in request.values]
        rate = Decimal(request.rate.replace(",", ".")) if request.rate is not None else None
    except InvalidOperation as exc:
        raise ValueError("Valor numérico inválido") from exc
    if any(not item.is_finite() for item in values) or (rate is not None and not rate.is_finite()):
        raise ValueError("Valor numérico inválido")
    operation = request.operation
    if operation == "sum":
        result = sum(values, Decimal(0))
    elif operation == "difference" and len(values) == 2:
        result = values[0] - values[1]
    elif operation == "percentage" and len(values) == 2:
        result = values[0] * values[1] / Decimal(100)
    elif operation in {"simple_interest", "compound_interest"} and len(values) == 1 and rate is not None:
        factor = rate / Decimal(100)
        result = values[0] * (1 + factor * request.periods) if operation == "simple_interest" else values[0] * (1 + factor) ** request.periods
    else:
        raise ValueError("Operação ou parâmetros inválidos")
    return {"operation": operation, "inputs": request.model_dump(),
            "result": str(result.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            "exact_result": str(result), "rounding": "HALF_UP, 2 casas",
            "source_ids": request.source_ids}

"""Inclusão na fila de um código que já veio de outra origem (Excel x Jueri).

A fila tem uma linha por código. Quando o mesmo código chega pelas duas
origens, o cadastro da planilha Excel prevalece, qualquer que seja a ordem
de inclusão, e as quantidades são somadas. Divergências nos dados impressos
nunca são resolvidas em silêncio: viram conflitos para o operador decidir.
Se o cadastro que prevalece não informa o tipo e a outra linha identifica
um anel (ou já carregava essa identificação), a linha fica pendente de
confirmação (ver keep_ring_identification).
Inclusões da mesma origem mantêm o comportamento da v1.2.0.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum

from core.catalog_product import CatalogProduct
from core.label_classification import (
    ORIGIN_EXCEL,
    ORIGIN_JUERI,
    classification_text,
    keep_ring_identification,
    knows_type,
    materials,
    origin,
    ring_evidence,
)
from core.print_item import PrintItem, normalize_quantity
from core.print_queue import PrintQueue


class InclusionResult(Enum):
    ADDED = "adicionado"
    UPDATED = "atualizado"
    CANCELLED = "cancelado"


@dataclass(frozen=True)
class FieldConflict:
    field: str
    excel: str
    jueri: str


@dataclass(frozen=True)
class QueueAddition:
    product: CatalogProduct
    quantity: object
    existing: PrintItem | None
    excel: CatalogProduct | None = None
    jueri: CatalogProduct | None = None
    conflicts: tuple[FieldConflict, ...] = ()

    @property
    def crosses_origins(self) -> bool:
        return self.excel is not None and self.jueri is not None


def _text(value: object) -> str:
    return unicodedata.normalize("NFC", " ".join(str(value or "").split()))


def _number(value: object) -> str:
    text = _text(value)
    match = re.fullmatch(r"(\d+)(?:[.,]0+)?", text)
    return match.group(1) if match else text


def _price(value: float | None) -> str:
    return "" if value is None else f"R$ {value:.2f}".replace(".", ",")


def _materials_text(product: CatalogProduct) -> str:
    return " / ".join(sorted(materials(product)))


def _classification_pairs(excel: CatalogProduct, jueri: CatalogProduct) -> list[tuple[str, str, str]]:
    """Tipo e material vêm de qualquer campo de classificação das duas origens;
    numa linha pendente, o anel identificado antes conta como tipo.
    Diferenças só de acento, caixa ou plural são equivalentes; tipo ou
    material ausente em uma das origens não é divergência."""
    if not ring_evidence(excel) and not ring_evidence(jueri):
        return [("Categoria", _text(excel.display_category), _text(jueri.display_category))]
    pairs = []
    if knows_type(excel) and knows_type(jueri) and ring_evidence(excel) != ring_evidence(jueri):
        pairs.append(("Classificação", classification_text(excel), classification_text(jueri)))
    if materials(jueri) and materials(excel) != materials(jueri):
        pairs.append(("Material", _materials_text(excel), _materials_text(jueri)))
    return pairs


def find_conflicts(excel: CatalogProduct, jueri: CatalogProduct) -> tuple[FieldConflict, ...]:
    """Compara os dados impressos e a classificação que escolhe o modelo da etiqueta."""
    pairs = [
        ("Descrição", _text(excel.descricao), _text(jueri.descricao)),
        ("Preço", _price(excel.preco), _price(jueri.preco)),
        ("Numeração", _number(excel.numeracao), _number(jueri.numeracao)),
        *_classification_pairs(excel, jueri),
    ]
    return tuple(FieldConflict(name, left, right) for name, left, right in pairs if left != right)


def plan_addition(queue: PrintQueue, product: CatalogProduct, quantity: object) -> QueueAddition:
    existing = queue.find(product)
    if existing is None:
        return QueueAddition(product, quantity, None)
    origins = {origin(existing.product): existing.product, origin(product): product}
    if set(origins) != {ORIGIN_EXCEL, ORIGIN_JUERI}:
        return QueueAddition(product, quantity, existing)
    excel, jueri = origins[ORIGIN_EXCEL], origins[ORIGIN_JUERI]
    return QueueAddition(product, quantity, existing, excel, jueri, find_conflicts(excel, jueri))


def inclusion_result(plan: QueueAddition) -> InclusionResult:
    return InclusionResult.ADDED if plan.existing is None else InclusionResult.UPDATED


def apply_addition(queue: PrintQueue, plan: QueueAddition, chosen: CatalogProduct | None = None) -> PrintItem:
    """Aplica o plano. Em inclusões entre origens, `chosen` (padrão: Excel)
    passa a ser o cadastro da linha e as quantidades são somadas."""
    if not plan.crosses_origins:
        return queue.add_or_increment(plan.product, quantity=plan.quantity)
    product = chosen or plan.excel
    other = plan.jueri if origin(product) == ORIGIN_EXCEL else plan.excel
    product = keep_ring_identification(product, other)
    merged = PrintItem(product=product, quantity=plan.existing.quantity + normalize_quantity(plan.quantity))
    queue.replace([merged if item.product.codigo == product.codigo else item for item in queue.to_list()])
    return merged

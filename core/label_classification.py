"""Classificação do modelo de etiqueta de cada produto da fila.

Decide se o produto usa o rolo Padrão (30 × 15 mm) ou o rolo de Anel
(95 × 12 mm) e qual material vai impresso no anel. Usa apenas os campos de
classificação do cadastro: a descrição livre, o preço e o fornecedor nunca
mudam o modelo nem o material.
"""

from __future__ import annotations

import re
from dataclasses import replace
from enum import Enum

from core.catalog_product import CatalogProduct
from core.text_normalize import normalize_search_text

# O Excel pode acrescentar qualificadores ao tipo (ex. ANEL REGULÁVEL CRAVEJADO).
_RING_TYPE = re.compile(r"^(anel|aneis|alianca|aliancas)(?:$|[\W_])")
_RING_TYPE_NAMES = {"anel": "ANEL", "aneis": "ANEL", "alianca": "ALIANÇA", "aliancas": "ALIANÇA"}

_MATERIALS = {
    "banhado ouro": "BANHADO OURO",
    "banhado prata": "BANHADO PRATA",
    "aco inox prata": "AÇO INOX - PRATA",
    "aco inox dourado": "AÇO INOX - DOURADO",
    "prata 925": "PRATA 925",
}

ORIGIN_EXCEL = "excel"
ORIGIN_JUERI = "jueri"
# Marca a linha consolidada cujo cadastro escolhido não informa o tipo,
# enquanto a outra origem identifica um anel.
PENDING_RING = "anel_sem_tipo_no_cadastro"


class LabelKind(Enum):
    STANDARD = "padrao"
    RING = "anel"
    RING_WITHOUT_MATERIAL = "anel_sem_material"


def _classifications(product: CatalogProduct) -> tuple:
    return (
        product.display_category,
        product.attributes.get("categoria_visual"),
        product.attributes.get("subcategoria_visual"),
        *product.attributes.get("ring_fields", ()),
    )


def material_name(value: object) -> str | None:
    """Nome oficial do material, se o valor for exatamente um material reconhecido."""
    key = re.sub(r"[\s_–—−-]+", " ", normalize_search_text(value))
    return _MATERIALS.get(key)


def origin(product: CatalogProduct) -> str | None:
    return product.attributes.get("origem")


def is_ring(product: CatalogProduct) -> bool:
    """O tipo vem da classificação. A descrição livre não muda o rolo."""
    return bool(ring_types(product))


def ring_types(product: CatalogProduct) -> frozenset[str]:
    """Tipos de anel presentes em qualquer campo de classificação (singular e plural se equivalem)."""
    matches = (_RING_TYPE.match(normalize_search_text(value)) for value in _classifications(product))
    return frozenset(_RING_TYPE_NAMES[match.group(1)] for match in matches if match)


def has_type(product: CatalogProduct) -> bool:
    """Há classificação de tipo (qualquer valor que não seja só material)?"""
    return any(normalize_search_text(value) and not material_name(value) for value in _classifications(product))


def materials(product: CatalogProduct) -> frozenset[str]:
    return frozenset(name for name in map(material_name, _classifications(product)) if name)


def classification_text(product: CatalogProduct) -> str:
    """Todos os valores de classificação do produto, material primeiro, sem repetir equivalentes."""
    seen: dict[str, str] = {}
    for value in sorted(_classifications(product), key=lambda value: material_name(value) is None):
        text = " ".join(str(value or "").split())
        seen.setdefault(normalize_search_text(text), text)
    return " / ".join(text for key, text in seen.items() if key)


def ring_material(product: CatalogProduct) -> str:
    """Só usa um acabamento inequívoco, sem inferir pelo preço ou fornecedor."""
    found = set(materials(product))
    if len(found) > 1:
        raise ValueError(f"Código {product.codigo} — materiais diferentes em CATEGORIA e SUBCATEGORIA.")
    if not found:
        raise ValueError(f"Código {product.codigo} — confira o material nas colunas CATEGORIA e SUBCATEGORIA.")
    return found.pop()


def keep_ring_identification(product: CatalogProduct, other: CatalogProduct) -> CatalogProduct:
    """Na consolidação, um cadastro sem tipo não apaga o anel identificado
    pela outra origem: a linha fica pendente, sem etiqueta especial."""
    if is_ring(product) or has_type(product) or not is_ring(other):
        return product
    return replace(product, attributes={**product.attributes, PENDING_RING: True})


def is_pending_ring(product: CatalogProduct) -> bool:
    """Anel identificado só pela outra origem de uma linha consolidada."""
    return not is_ring(product) and bool(product.attributes.get(PENDING_RING))


def label_kind(product: CatalogProduct) -> LabelKind:
    """Anel do Jueri (em categoria ou subcategoria) fica sempre no grupo
    separado: a etiqueta especial de anel só usa o material homologado da
    planilha, e o rolo Padrão exige confirmação. O mesmo vale para a linha
    consolidada cujo cadastro não informa o tipo, mas a outra origem
    identifica um anel. Anéis do Excel continuam no lote de anéis, que é
    bloqueado se o cadastro estiver incompleto."""
    if is_pending_ring(product):
        return LabelKind.RING_WITHOUT_MATERIAL
    if not is_ring(product):
        return LabelKind.STANDARD
    if origin(product) == ORIGIN_JUERI:
        return LabelKind.RING_WITHOUT_MATERIAL
    return LabelKind.RING

"""Classificação do modelo de etiqueta de cada produto da fila.

Decide se o produto usa o rolo Padrão (30 × 15 mm) ou o rolo de Anel
(95 × 12 mm) e qual material vai impresso no anel. Usa apenas os campos de
classificação do cadastro: a descrição livre, o preço e o fornecedor nunca
mudam o modelo nem o material.
"""

from __future__ import annotations

import re
from enum import Enum

from core.catalog_product import CatalogProduct
from core.text_normalize import normalize_search_text

# O Excel pode acrescentar qualificadores ao tipo (ex. ANEL REGULÁVEL CRAVEJADO).
_RING_TYPE = re.compile(r"^(?:anel|aneis|alianca|aliancas)(?:$|[\W_])")

_MATERIALS = {
    "banhado ouro": "BANHADO OURO",
    "banhado prata": "BANHADO PRATA",
    "aco inox prata": "AÇO INOX - PRATA",
    "aco inox dourado": "AÇO INOX - DOURADO",
    "prata 925": "PRATA 925",
}

ORIGIN_EXCEL = "excel"
ORIGIN_JUERI = "jueri"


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
    return any(_RING_TYPE.match(normalize_search_text(value)) for value in _classifications(product))


def ring_material(product: CatalogProduct) -> str:
    """Só usa um acabamento inequívoco, sem inferir pelo preço ou fornecedor."""
    found = {name for name in map(material_name, _classifications(product)) if name}
    if len(found) > 1:
        raise ValueError(f"Código {product.codigo} — materiais diferentes em CATEGORIA e SUBCATEGORIA.")
    if not found:
        raise ValueError(f"Código {product.codigo} — confira o material nas colunas CATEGORIA e SUBCATEGORIA.")
    return found.pop()


def label_kind(product: CatalogProduct) -> LabelKind:
    """Anel do Jueri sem material fica separado: não trava os anéis válidos
    nem vai ao rolo Padrão sem confirmação. Anéis do Excel continuam no lote
    de anéis, que é bloqueado se o cadastro estiver incompleto."""
    if not is_ring(product):
        return LabelKind.STANDARD
    if origin(product) == ORIGIN_JUERI:
        try:
            ring_material(product)
        except ValueError:
            return LabelKind.RING_WITHOUT_MATERIAL
    return LabelKind.RING

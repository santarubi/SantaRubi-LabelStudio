"""PrintQueueAdapter — converte PrintQueue/PrintItem para o modelo tipado
(LabelData) que ZplBuilder.build_row() espera.

Responsabilidade única: adaptar o modelo de dados do Catálogo Integrado ao
formato de entrada do motor de impressão existente. Nenhuma regra de
impressão (agrupamento em colunas, largura do rolo, envio para a
impressora) vive aqui — isso é responsabilidade de quem monta o job de
impressão, usando build_row()/PrinterService diretamente.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from core.catalog_product import CatalogProduct
from core.label_data import LabelData
from core.print_item import PrintItem
from core.print_queue import PrintQueue
from core.text_normalize import normalize_search_text


# O Excel pode acrescentar qualificadores ao tipo (ex. ANEL REGULÁVEL CRAVEJADO).
_RING_TYPE = re.compile(r"^(?:anel|alianca)(?:$|[\W_])")


_MATERIALS = {
    "banhado ouro": "BANHADO OURO",
    "banhado prata": "BANHADO PRATA",
    "aco inox prata": "AÇO INOX - PRATA",
    "aco inox dourado": "AÇO INOX - DOURADO",
    "prata 925": "PRATA 925",
}


def _classifications(product: CatalogProduct) -> tuple:
    return (
        product.display_category,
        product.attributes.get("categoria_visual"),
        product.attributes.get("subcategoria_visual"),
        *product.attributes.get("ring_fields", ()),
    )


def is_ring(product: CatalogProduct) -> bool:
    """O tipo vem da classificação. A descrição livre não muda o rolo."""
    return any(_RING_TYPE.match(normalize_search_text(value)) for value in _classifications(product))


def ring_material(product: CatalogProduct) -> str:
    """Só usa um acabamento inequívoco, sem inferir pelo preço ou fornecedor."""
    found = set()
    for value in _classifications(product):
        key = re.sub(r"[\s_–—−-]+", " ", normalize_search_text(value))
        if key in _MATERIALS:
            found.add(_MATERIALS[key])
    if len(found) > 1:
        raise ValueError(f"Código {product.codigo} — materiais diferentes em CATEGORIA e SUBCATEGORIA.")
    if not found:
        raise ValueError(f"Código {product.codigo} — confira o material nas colunas CATEGORIA e SUBCATEGORIA.")
    return found.pop()


class PrintQueueAdapter:
    """Converte PrintQueue -> lista de LabelData compatível com build_row()."""

    @staticmethod
    def to_label_data(queue: PrintQueue) -> list[LabelData]:
        """Expande cada PrintItem em N LabelData (um por etiqueta, N =
        item.quantity) no formato esperado por ZplBuilder.build_row()."""
        return PrintQueueAdapter.labels_for_items(queue)

    @staticmethod
    def labels_for_items(items: Iterable[PrintItem], *, ring: bool = False) -> list[LabelData]:
        """Expande somente os itens do rolo escolhido, na ordem da fila."""
        labels: list[LabelData] = []
        for item in items:
            product = item.product
            label = LabelData(
                codigo=product.codigo,
                descricao=product.descricao,
                categoria=ring_material(product) if ring else product.display_category,
                numero=product.numeracao,
                preco=product.preco,
            )
            labels.extend([label] * item.quantity)
        return labels

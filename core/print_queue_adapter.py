"""PrintQueueAdapter — converte PrintQueue/PrintItem para o modelo tipado
(LabelData) que ZplBuilder.build_row() espera.

Responsabilidade única: adaptar o modelo de dados do Catálogo Integrado ao
formato de entrada do motor de impressão existente. Nenhuma regra de
impressão (agrupamento em colunas, largura do rolo, envio para a
impressora) vive aqui — isso é responsabilidade de quem monta o job de
impressão, usando build_row()/PrinterService diretamente.
"""

from __future__ import annotations

from collections.abc import Iterable

from core.label_classification import is_ring, ring_material
from core.label_data import LabelData
from core.print_item import PrintItem
from core.print_queue import PrintQueue

__all__ = ["PrintQueueAdapter", "is_ring", "ring_material"]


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

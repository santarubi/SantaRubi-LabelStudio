"""Mensagem de feedback discreto ao adicionar produtos à fila de impressão.

Pura formatação de texto — não depende de PrintQueue nem de nenhum widget:
quem chama informa o resultado efetivo de cada inclusão (adicionada,
atualizada ou cancelada pelo operador), nunca uma contagem prévia.
"""

from __future__ import annotations

from collections.abc import Iterable

from core.queue_consolidation import InclusionResult


def describe_queue_addition(added: int, updated: int, cancelled: int = 0) -> str:
    """Monta a mensagem exibida pelo Toast (ui/toast.py) depois de uma
    adição à fila. Nunca lançada como MessageBox — só texto para um
    rótulo temporário. Inclusões canceladas pelo operador nunca contam
    como adicionadas ou atualizadas."""
    message = _describe_changes(added, updated)
    if not cancelled:
        return message
    if not message:
        if cancelled == 1:
            return "Inclusão cancelada. A fila não foi alterada."
        return f"{cancelled} inclusões canceladas. A fila não foi alterada."
    plural = "inclusão cancelada" if cancelled == 1 else "inclusões canceladas"
    return f"{message}\n{cancelled} {plural}."


def describe_inclusions(results: Iterable[object]) -> str:
    """Resume os resultados de várias inclusões (InclusionResult)."""
    results = list(results)
    return describe_queue_addition(
        results.count(InclusionResult.ADDED),
        results.count(InclusionResult.UPDATED),
        results.count(InclusionResult.CANCELLED),
    )


def _describe_changes(added: int, updated: int) -> str:
    if added and not updated:
        plural = "s" if added != 1 else ""
        return f"✓ {added} produto{plural} adicionado{plural} à fila."

    if updated and not added:
        if updated == 1:
            return "✓ Produto já existia na fila.\nQuantidade atualizada."
        return f"✓ {updated} produtos já existiam na fila.\nQuantidade atualizada."

    if added and updated:
        return f"✓ {added} novo(s) e {updated} atualizado(s) na fila."

    return ""

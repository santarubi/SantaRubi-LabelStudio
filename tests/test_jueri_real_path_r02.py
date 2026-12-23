"""Rodada 02: produtos do Jueri pelo caminho real da interface.

Percorre a pesquisa do painel Jueri (_fetch_products/_finish_search), a
inclusão pelo painel (_on_add_selected) e pelo histórico
(_on_add_jueri_selection_to_queue) até a fila real do CatalogTab. A
CategoriesAPI é a classe real, com um cliente simulado que conta as
requisições; nenhuma chamada de rede real é permitida.
"""

from __future__ import annotations

import re
import tkinter as tk
import unittest
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from app.api.categories import CategoriesAPI
from app.api.product import Product
from core.catalog_repository import CatalogRepository
from core.label_classification import LabelKind, label_kind
from core.print_item import PrintItem
from core.print_layout import BATCH_COLUMN_PITCH, BATCH_ROW_COLUMNS
from core.print_queue import PrintQueue
from core.print_queue_adapter import PrintQueueAdapter
from core.printer import PrinterService
from core.zpl_builder import ZplBuilder
from ui.main_window import MainWindow
from ui.product_search_dialog import CATEGORY_ALL, STOCK_ALL

CATEGORIES_PAYLOAD = {
    "data": [
        {"id": 1, "nome": "BANHADO PRATA", "subcategoria": [
            {"id": 11, "nome": "ANEL"}, {"id": 12, "nome": "COLAR"},
            {"id": 13, "nome": "ALIANÇA"}, {"id": 14, "nome": "ALIANCA"},
        ]},
        {"id": 2, "nome": "BANHADO OURO", "subcategoria": [{"id": 21, "nome": "ANEL"}]},
        {"id": 3, "nome": "ANEL", "subcategoria": [{"id": 31, "nome": "BANHADO PRATA"}]},
        {"id": 4, "nome": "COLARES", "subcategoria": [{"id": 41, "nome": "BANHADO OURO"}]},
    ]
}


class FakeJueriClient:
    def __init__(self) -> None:
        self.credentials = SimpleNamespace(cliente_sistema="teste")
        self.calls: list[str] = []

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        self.calls.append(path)
        return CATEGORIES_PAYLOAD


class FakeProductsAPI:
    def __init__(self, products: list[Product]) -> None:
        self.products = products

    def search_multiple_products(self, codes: list[str], **_filters: Any) -> list[Product]:
        return list(self.products)

    def search_products(self, search: str | None = None) -> SimpleNamespace:
        return SimpleNamespace(products=list(self.products))


class FakeConfigManager:
    def save(self, config: dict[str, Any]) -> None:
        pass


def jueri(code: str, category: int | None, subcategory: int | None, *, quantity: int = 1,
          price: float = 77.9, number: str | None = "15", description: str = "ANEL TRANÇADO CRAVEJADO") -> Product:
    return Product.from_api({
        "id": int(code), "descricao": description, "codigo_barras": code, "numero_peca": number,
        "quantidade": quantity, "fk_categoria_id": category, "fk_subcategoria_id": subcategory,
        "tipo_preco": [{"id": 1, "nome": "Varejo", "pivot": {"preco": price}}],
    })


def excel(code: str = "131770", *, subcategory: str = "ANEL", category: str = "BANHADO PRATA", quantity: int = 1,
          price: float = 77.9, number: str = "15", description: str = "ANEL TRANÇADO CRAVEJADO"):
    row = {"CODIGO": code, "DESCRICAO": description, "PRECO": price, "SUBCATEGORIA": subcategory,
           "CATEGORIA": category, "NUMERO": number, "QTD": quantity}
    column_map = {"codigo": "CODIGO", "descricao": "DESCRICAO", "preco": "PRECO", "categoria": "SUBCATEGORIA",
                  "numeracao": "NUMERO", "quantidade": "QTD"}
    return CatalogRepository(Mock())._to_product(row, column_map)


def build_window(root: tk.Tk) -> MainWindow:
    window = MainWindow.__new__(MainWindow)
    window.root = root
    window.root.geometry("1200x800+0+0")
    window.config_manager = FakeConfigManager()
    window.config = {"last_printer": "Teste"}
    window._jueri_categories_api = None
    window._jueri_dialog = None
    window.jueri_last_search_results = []
    window.jueri_search_history = []
    window.jueri_favorite_searches = []
    window.jueri_status_var = tk.StringVar(value="Desabilitada")
    window.jueri_client_var = tk.StringVar(value="—")
    window.jueri_last_sync_var = tk.StringVar(value="Nunca")
    window.jueri_result_count_var = tk.StringVar(value="0")
    window.jueri_queue_count_var = tk.StringVar(value="0")
    window.jueri_queue_labels_var = tk.StringVar(value="0")
    window.jueri_queue_updated_var = tk.StringVar(value="—")
    window._setup_style()
    window._build_widgets()
    return window


def standard_rows(items: list[PrintItem]) -> list[str]:
    legacy = PrintQueue()
    for item in items:
        legacy.add(item.product, item.quantity)
    labels = PrintQueueAdapter.to_label_data(legacy)
    width = BATCH_COLUMN_PITCH * BATCH_ROW_COLUMNS
    return [
        ZplBuilder().build_row(labels[i : i + BATCH_ROW_COLUMNS], column_pitch=BATCH_COLUMN_PITCH, total_width=width)
        for i in range(0, len(labels), BATCH_ROW_COLUMNS)
    ]


class RealJueriPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch("app.api.client.JueriClient.get", side_effect=AssertionError("HTTP real proibido")))
        self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError("rede real proibida")))
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("Sem display Tk")
        self.addCleanup(self.root.destroy)
        self.window = build_window(self.root)
        self.client = FakeJueriClient()
        self.categories = CategoriesAPI(self.client)
        self.window._jueri_categories_api = self.categories
        self.panel = self.window.jueri_search_panel
        self.panel.categories_api = self.categories
        self.tab = self.window.catalog_tab
        self.tab.printer_var.set("Teste")
        self.send = self.enterContext(patch.object(PrinterService, "print_raw"))
        self.enterContext(patch("ui.catalog_tab.log_print_job"))
        self.enterContext(patch("ui.catalog_tab.messagebox.showerror"))
        self.enterContext(patch("ui.catalog_tab.messagebox.showwarning"))
        self.enterContext(patch("ui.main_window.messagebox.showinfo"))
        self.thread = self.enterContext(patch("ui.catalog_tab.threading.Thread"))
        self.conflicts: list[Any] = []
        self.conflict_choice = "excel"
        self.enterContext(patch("ui.catalog_tab._ConflictDialog", side_effect=self._conflict_dialog))

    def _conflict_dialog(self, _root: Any, plan: Any) -> Any:
        self.conflicts.append(plan)
        choice = {"excel": plan.excel, "jueri": plan.jueri, "cancel": None}[self.conflict_choice]
        return SimpleNamespace(result=choice)

    def search(self, *products: Product) -> None:
        self.panel.products_api = FakeProductsAPI(list(products))
        result = self.panel._fetch_products(",".join(p.codigo_barras for p in products), {}, STOCK_ALL, CATEGORY_ALL)
        self.panel._finish_search(self.panel._search_generation, *result, None)

    def add_from_panel(self, *products: Product, rows: list[str] | None = None) -> str:
        self.search(*products)
        self.panel.results_tree.selection_set(rows or [str(i) for i in range(len(products))])
        self.panel._on_add_selected()
        return self.panel.feedback_var.get()

    def add_from_history(self, *products: Product, rows: list[str] | None = None) -> str:
        self.search(*products)
        self.window.jueri_results_tree.selection_set(rows or [str(i) for i in range(len(products))])
        self.window._on_add_jueri_selection_to_queue()
        return self.panel.feedback_var.get()

    def add_from_excel_table(self, product) -> None:
        self.tab.service = Mock(create_print_item=lambda p: PrintItem(p, p.attributes["default_quantity"]))
        self.tab.catalog_filtered_products = [product]
        with patch.object(self.tab.catalog_tree, "selection", return_value=("0",)):
            self.tab._on_add_to_queue()

    def queue_state(self) -> list[tuple[Any, int]]:
        return [(item.product, item.quantity) for item in self.tab.print_queue]

    def only_item(self) -> PrintItem:
        item, = self.tab.print_queue
        return item

    def dispatch(self, choice: Any) -> Mock:
        with patch("ui.catalog_tab._RollDialog") as dialog:
            dialog.return_value.result = choice
            self.tab._on_print_queue()
        if self.thread.called:
            kwargs = self.thread.call_args.kwargs
            kwargs["target"](*kwargs["args"])
            self.root.update()
            self.thread.reset_mock()
        return dialog


class ClassificationTests(RealJueriPathTests):
    """ACHADO 01 / 03: classificação vinda do Jueri pelo mapeamento real."""

    def test_material_category_and_ring_subcategory_is_jueri_ring(self) -> None:
        self.add_from_panel(jueri("171001", 1, 11))
        product = self.only_item().product
        self.assertEqual(product.categoria, "ANEL")
        self.assertEqual(product.attributes["categoria_visual"], "BANHADO PRATA")
        self.assertEqual(product.attributes["subcategoria_visual"], "ANEL")
        self.assertIs(label_kind(product), LabelKind.RING_WITHOUT_MATERIAL)

    def test_ring_category_and_material_subcategory_is_jueri_ring(self) -> None:
        self.add_from_panel(jueri("171002", 3, 31))
        product = self.only_item().product
        self.assertEqual(product.categoria, "BANHADO PRATA")
        self.assertIs(label_kind(product), LabelKind.RING_WITHOUT_MATERIAL)

    def test_ring_category_and_empty_subcategory_is_jueri_ring(self) -> None:
        self.add_from_history(jueri("171003", 3, None))
        product = self.only_item().product
        self.assertEqual(product.categoria, "")
        self.assertIs(label_kind(product), LabelKind.RING_WITHOUT_MATERIAL)

    def test_absent_category_and_subcategory_stays_standard(self) -> None:
        self.add_from_panel(jueri("181001", None, None, description="COLAR"))
        product = self.only_item().product
        self.assertEqual(product.categoria, "")
        self.assertFalse(product.attributes.get("categoria_visual"))
        self.assertFalse(product.attributes.get("subcategoria_visual"))
        self.assertIs(label_kind(product), LabelKind.STANDARD)

    def test_standard_jueri_product_keeps_v120_conventional_data(self) -> None:
        source = jueri("181002", 4, 41, description="COLAR")
        self.add_from_panel(source)
        product = self.only_item().product
        legacy = replace(source.to_catalog_product(), categoria="BANHADO OURO")
        self.assertIs(label_kind(product), LabelKind.STANDARD)
        self.assertEqual(
            PrintQueueAdapter.labels_for_items([PrintItem(product, 2)]),
            PrintQueueAdapter.labels_for_items([PrintItem(legacy, 2)]),
        )

    def test_jueri_ring_never_goes_to_ring_or_standard_roll_without_confirmation(self) -> None:
        self.add_from_panel(jueri("171002", 3, 31), jueri("171001", 1, 11))
        dialog = self.dispatch(True)
        dialog.assert_called_once_with(self.root, 0, 0, pending=2)
        self.send.assert_not_called()
        self.dispatch(False)
        self.send.assert_not_called()
        self.assertEqual(self.tab.print_queue.total_labels(), 2)

    def test_explicit_confirmation_prints_jueri_ring_on_standard_roll(self) -> None:
        self.add_from_panel(jueri("171002", 3, 31, quantity=2))
        expected = standard_rows(list(self.tab.print_queue))
        with patch("ui.catalog_tab.messagebox.askyesno", return_value=True) as ask:
            self.dispatch("pending")
        self.assertIn("171002", ask.call_args_list[0].args[1])
        self.assertIn("planilha Excel", ask.call_args_list[0].args[1])
        self.assertEqual([call.args[0] for call in self.send.call_args_list], expected)
        self.assertTrue(all("^PW760" not in zpl for zpl in expected))
        self.assertTrue(self.tab.print_queue.is_empty())

    def test_declined_confirmation_sends_nothing(self) -> None:
        self.add_from_panel(jueri("171002", 3, 31, quantity=2))
        with patch("ui.catalog_tab.messagebox.askyesno", return_value=False) as ask:
            self.dispatch("pending")
        ask.assert_called_once()
        self.send.assert_not_called()
        self.assertEqual(self.tab.print_queue.total_labels(), 2)

    def test_queue_inclusion_makes_no_additional_http_request(self) -> None:
        self.search(jueri("171003", 3, None))
        self.assertEqual(len(self.client.calls), 1)
        self.panel.results_tree.selection_set(["0"])
        self.panel._on_add_selected()
        self.window._on_add_jueri_selection_to_queue()
        self.assertEqual(len(self.client.calls), 1)

    def test_absent_cache_is_not_loaded_by_queue_inclusion(self) -> None:
        self.window._on_jueri_products_selected([jueri("171003", 3, None)])
        self.assertEqual(self.client.calls, [])
        self.assertIsNone(self.categories._categoria_por_id)


class ConflictTests(RealJueriPathTests):
    """ACHADO 02: conflitos de classificação, nas duas ordens de inclusão."""

    def run_both_orders(self, excel_product, jueri_product) -> list[str]:
        orders = []
        for order in ("excel_primeiro", "jueri_primeiro"):
            self.tab.print_queue.clear()
            self.conflicts.clear()
            if order == "excel_primeiro":
                self.add_from_excel_table(excel_product)
                self.add_from_panel(jueri_product)
            else:
                self.add_from_panel(jueri_product)
                self.add_from_excel_table(excel_product)
            orders.append((order, list(self.conflicts), list(self.tab.print_queue)))
        return orders

    def assert_both_orders(self, excel_product, jueri_product, check) -> None:
        for order, conflicts, items in self.run_both_orders(excel_product, jueri_product):
            with self.subTest(order=order):
                check(conflicts, items)

    @staticmethod
    def fields(conflicts) -> list[list[str]]:
        return [[conflict.field for conflict in plan.conflicts] for plan in conflicts]

    def test_scenario_a_material_conflict(self) -> None:
        def check(conflicts, items):
            self.assertEqual(self.fields(conflicts), [["Material"]])
            material, = conflicts[0].conflicts
            self.assertEqual((material.excel, material.jueri), ("BANHADO PRATA", "BANHADO OURO"))
            self.assertEqual([(i.product.attributes["origem"], i.quantity) for i in items], [("excel", 2)])
        self.assert_both_orders(excel(), jueri("131770", 2, 21), check)

    def test_scenario_b_ring_versus_necklace_is_classification_conflict(self) -> None:
        def check(conflicts, items):
            self.assertEqual(self.fields(conflicts), [["Classificação"]])
            conflict, = conflicts[0].conflicts
            self.assertEqual((conflict.excel, conflict.jueri), ("BANHADO PRATA / ANEL", "BANHADO PRATA / COLAR"))
        self.assert_both_orders(excel(), jueri("131770", 1, 12), check)

    def test_scenario_c_ring_versus_wedding_band_keeps_both_origins(self) -> None:
        def check(conflicts, items):
            self.assertEqual(self.fields(conflicts), [["Classificação"]])
            conflict, = conflicts[0].conflicts
            self.assertEqual((conflict.excel, conflict.jueri), ("BANHADO PRATA / ANEL", "BANHADO PRATA / ALIANÇA"))
        self.assert_both_orders(excel(), jueri("131770", 1, 13), check)

    def test_accent_only_difference_is_not_a_conflict(self) -> None:
        def check(conflicts, items):
            self.assertEqual(conflicts, [])
            self.assertEqual([(i.product.attributes["origem"], i.quantity) for i in items], [("excel", 2)])
        self.assert_both_orders(excel(subcategory="ALIANÇA"), jueri("131770", 1, 14), check)

    def test_equivalent_classification_is_not_a_conflict(self) -> None:
        def check(conflicts, items):
            self.assertEqual(conflicts, [])
            self.assertEqual([(i.product.attributes["origem"], i.quantity) for i in items], [("excel", 2)])
        self.assert_both_orders(excel(), jueri("131770", 1, 11), check)

    def test_choosing_jueri_data_keeps_jueri_ring_pending(self) -> None:
        self.conflict_choice = "jueri"
        self.add_from_excel_table(excel())
        self.add_from_panel(jueri("131770", 2, 21))
        self.assertIs(label_kind(self.only_item().product), LabelKind.RING_WITHOUT_MATERIAL)


class CancelFeedbackTests(RealJueriPathTests):
    """Seção 5: cancelamento nunca é anunciado como inclusão. O conflito de
    preço existe desde a Rodada 01, isolando este achado do ACHADO 02."""

    def setUp(self) -> None:
        super().setUp()
        self.conflict_choice = "cancel"
        self.add_from_excel_table(excel(quantity=3))
        self.before = self.queue_state()

    def test_cancel_from_search_panel(self) -> None:
        feedback = self.add_from_panel(jueri("131770", 1, 11, price=79.9))
        self.assertEqual(len(self.conflicts), 1)
        self.assertEqual(self.queue_state(), self.before)
        self.assertNotIn("adicionado", feedback)
        self.assertNotIn("atualizada", feedback)
        self.assertIn("cancelada", feedback)

    def test_cancel_from_history(self) -> None:
        feedback = self.add_from_history(jueri("131770", 1, 11, price=79.9))
        self.assertEqual(len(self.conflicts), 1)
        self.assertEqual(self.queue_state(), self.before)
        self.assertNotIn("adicionado", feedback)
        self.assertNotIn("atualizada", feedback)
        self.assertIn("cancelada", feedback)

    def test_partial_cancel_in_multi_selection(self) -> None:
        feedback = self.add_from_panel(jueri("131770", 1, 11, price=79.9), jueri("181021", 4, 41, description="COLAR"),
                                       jueri("131780", 1, 11))
        self.assertEqual([item.product.codigo for item in self.tab.print_queue], ["131770", "131780", "181021"])
        self.assertEqual(self.queue_state()[0], self.before[0])
        self.assertEqual(feedback, "✓ 2 produtos adicionados à fila.\n1 inclusão cancelada.")

    def test_partial_cancel_in_history_counts_updates(self) -> None:
        self.add_from_panel(jueri("181021", 4, 41, description="COLAR"))
        feedback = self.add_from_history(jueri("131770", 1, 11, price=79.9), jueri("181021", 4, 41, description="COLAR"))
        self.assertEqual(feedback, "✓ Produto já existia na fila.\nQuantidade atualizada.\n1 inclusão cancelada.")
        self.assertEqual(self.queue_state()[0], self.before[0])


if __name__ == "__main__":
    unittest.main()

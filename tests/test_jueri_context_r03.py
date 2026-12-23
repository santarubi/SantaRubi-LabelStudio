"""Rodada 03: classificação do Jueri preservada entre abas e Configurações,
e consolidação Excel x Jueri com cadastro incompleto.

A pesquisa passa por _fetch_products/_finish_search; a troca de abas usa o
Notebook real, e Configurações passa por _open_settings. O JueriClient real
recebe um get simulado que conta as requisições: nenhuma chamada de rede real
é permitida e as credenciais são sintéticas.
"""

from __future__ import annotations

import queue
import tkinter as tk
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from app.api.exceptions import JueriConnectionError
from app.api.product import Product
from core.label_classification import LabelKind, label_kind
from core.print_item import PrintItem
from core.printer import PrinterService
from test_jueri_real_path_r02 import CATEGORIES_PAYLOAD, FakeProductsAPI, build_window, excel, jueri, standard_rows
from ui.product_search_dialog import CATEGORY_ALL, STOCK_ALL

CREDENTIALS = {"enabled": True, "cliente_sistema": "cliente-sintetico", "token": "token-sintetico-1"}
CHANGED = {**CREDENTIALS, "token": "token-sintetico-2"}


class JueriContextTests(unittest.TestCase):
    def setUp(self) -> None:
        self.http_calls: list[str] = []
        self.http_failure: Exception | None = None
        self.enterContext(patch("app.api.client.JueriClient.get", side_effect=self._http_get))
        self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError("rede real proibida")))
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("Sem display Tk")
        self.addCleanup(self.root.destroy)
        self.window = build_window(self.root)
        self.window.config["jueri"] = dict(CREDENTIALS)
        self.window._refresh_jueri_connection_status()
        self.panel = self.window.jueri_search_panel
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
        self.window.notebook.select(self.window.jueri_tab_frame)
        self.root.update()

    def _http_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        self.http_calls.append(path)
        if self.http_failure is not None:
            raise self.http_failure
        if path.endswith("/produto/categoria"):
            return CATEGORIES_PAYLOAD
        raise AssertionError(f"requisição inesperada: {path}")

    def _conflict_dialog(self, _root: Any, plan: Any) -> Any:
        self.conflicts.append(plan)
        choice = {"excel": plan.excel, "jueri": plan.jueri, "cancel": None}[self.conflict_choice]
        return SimpleNamespace(result=choice)

    def search(self, *products: Product) -> None:
        self.panel.products_api = FakeProductsAPI(list(products))
        result = self.panel._fetch_products(",".join(p.codigo_barras for p in products), {}, STOCK_ALL, CATEGORY_ALL)
        self.panel._finish_search(self.panel._search_generation, *result, None)
        self.calls_after_search = len(self.http_calls)

    def switch_tabs(self) -> None:
        self.window.notebook.select(self.window.catalog_tab_frame)
        self.root.update()
        self.window.notebook.select(self.window.jueri_tab_frame)
        self.root.update()

    def open_settings(self, credentials: dict[str, Any] | None = None) -> None:
        def dialog(_root: Any, _manager: Any, config: dict[str, Any]) -> Mock:
            if credentials is not None:
                config["jueri"] = dict(credentials)
            return Mock()

        with patch("ui.main_window.SettingsDialog", side_effect=dialog), patch.object(self.root, "wait_window"):
            self.window._open_settings()
        self.root.update()

    def add_from_panel(self, rows: list[str] | None = None) -> str:
        self.panel.results_tree.selection_set(rows or list(self.panel.results_tree.get_children()))
        self.panel._on_add_selected()
        return self.panel.feedback_var.get()

    def add_by_double_click(self, row: str = "0") -> str:
        self.panel.results_tree.selection_set([row])
        self.panel._on_double_click_add()
        return self.panel.feedback_var.get()

    def add_from_history(self, rows: list[str] | None = None) -> str:
        tree = self.window.jueri_results_tree
        tree.selection_set(rows or list(tree.get_children()))
        self.window._on_add_jueri_selection_to_queue()
        return self.panel.feedback_var.get()

    def add_from_excel_table(self, product) -> None:
        self.tab.service = Mock(create_print_item=lambda p: PrintItem(p, p.attributes["default_quantity"]))
        self.tab.catalog_filtered_products = [product]
        with patch.object(self.tab.catalog_tree, "selection", return_value=("0",)):
            self.tab._on_add_to_queue()

    def kinds(self) -> dict[str, LabelKind]:
        return {item.product.codigo: label_kind(item.product) for item in self.tab.print_queue}

    def queue_state(self) -> list[tuple[str, int, str]]:
        return [(i.product.codigo, i.quantity, i.product.attributes.get("origem")) for i in self.tab.print_queue]

    def assert_no_request_after_search(self) -> None:
        self.assertEqual(self.http_calls[self.calls_after_search:], [])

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


class ContextChangeTests(JueriContextTests):
    """ACHADO 01: trocar de aba ou fechar Configurações não muda o anel pesquisado."""

    def test_scenario_a_tab_switch_keeps_ring_category_without_subcategory(self) -> None:
        self.search(jueri("171003", 3, None))
        self.switch_tabs()
        self.add_from_panel()
        self.assertEqual(self.kinds(), {"171003": LabelKind.RING_WITHOUT_MATERIAL})
        self.assert_no_request_after_search()

    def test_scenario_b_settings_without_change_keeps_ring(self) -> None:
        self.search(jueri("171003", 3, None))
        self.open_settings()
        self.add_from_panel()
        self.assertEqual(self.kinds(), {"171003": LabelKind.RING_WITHOUT_MATERIAL})
        self.assert_no_request_after_search()

    def test_scenario_c_inclusion_after_tab_switch_makes_no_request(self) -> None:
        self.search(jueri("171004", 3, 31))
        self.switch_tabs()
        self.add_from_panel()
        item, = self.tab.print_queue
        self.assertEqual(item.product.categoria, "BANHADO PRATA")
        self.assertIs(label_kind(item.product), LabelKind.RING_WITHOUT_MATERIAL)
        self.assert_no_request_after_search()

    def test_scenario_d_unavailable_connection_during_multi_selection(self) -> None:
        self.search(jueri("171003", 3, None), jueri("171004", 3, 31))
        self.switch_tabs()
        self.http_failure = JueriConnectionError("conexão indisponível (simulada)")
        feedback = self.add_from_panel()
        self.assertEqual(self.kinds(), {"171003": LabelKind.RING_WITHOUT_MATERIAL,
                                        "171004": LabelKind.RING_WITHOUT_MATERIAL})
        self.assertEqual(feedback, "✓ 2 produtos adicionados à fila.")
        self.assert_no_request_after_search()

    def test_ring_in_inverse_field_survives_settings_and_tab_switch(self) -> None:
        self.search(jueri("171001", 1, 11))
        self.open_settings()
        self.switch_tabs()
        self.add_from_panel()
        item, = self.tab.print_queue
        self.assertEqual(item.product.categoria, "ANEL")
        self.assertIs(label_kind(item.product), LabelKind.RING_WITHOUT_MATERIAL)
        self.assert_no_request_after_search()

    def test_double_click_after_tab_switch(self) -> None:
        self.search(jueri("171003", 3, None))
        self.switch_tabs()
        self.add_by_double_click()
        self.assertEqual(self.kinds(), {"171003": LabelKind.RING_WITHOUT_MATERIAL})
        self.assert_no_request_after_search()

    def test_history_after_tab_switch_and_settings(self) -> None:
        self.search(jueri("171003", 3, None), jueri("181002", 4, 41, description="COLAR"))
        self.switch_tabs()
        self.open_settings()
        self.add_from_history()
        self.assertEqual(self.kinds(), {"171003": LabelKind.RING_WITHOUT_MATERIAL, "181002": LabelKind.STANDARD})
        self.assert_no_request_after_search()

    def test_settings_without_change_keeps_results_and_refreshes_categories(self) -> None:
        # Rodada 04: sem alteração de credenciais, os resultados ficam e a
        # próxima pesquisa recarrega a lista de categorias (comportamento da R02).
        self.search(jueri("171003", 3, None))
        self.open_settings()
        self.switch_tabs()
        self.assertEqual(len(self.panel.results), 1)
        self.search(jueri("171004", 3, 31))
        self.assertEqual(len(self.http_calls), 2)

    def test_conventional_product_keeps_v120_data_after_tab_switch(self) -> None:
        source = jueri("181002", 4, 41, description="COLAR")
        self.search(source)
        self.switch_tabs()
        self.add_from_panel()
        item, = self.tab.print_queue
        self.assertEqual(item.product.categoria, "BANHADO OURO")
        self.assertIs(label_kind(item.product), LabelKind.STANDARD)


class CredentialChangeTests(JueriContextTests):
    """Credenciais realmente alteradas: resultados antigos saem; a fila fica."""

    def setUp(self) -> None:
        super().setUp()
        self.search(jueri("171003", 3, None), jueri("171004", 3, 31))
        self.add_from_panel(["1"])
        self.before = self.queue_state()

    def test_changed_credentials_discard_old_results_and_keep_queue(self) -> None:
        self.open_settings(CHANGED)
        self.assertEqual(self.panel.results, [])
        self.assertEqual(self.panel.results_tree.get_children(), ())
        self.assertEqual(self.window.jueri_last_search_results, [])
        self.assertIn("Refaça a pesquisa", self.panel.status_var.get())
        self.assertEqual(self.queue_state(), self.before)
        self.window._on_add_jueri_selection_to_queue()
        self.assertEqual(self.queue_state(), self.before)

    def test_old_products_without_classification_are_refused_explicitly(self) -> None:
        stale = list(self.window.jueri_last_search_results)
        self.open_settings(CHANGED)
        self.http_failure = JueriConnectionError("conexão indisponível (simulada)")
        message = self.window._on_jueri_products_selected(stale)
        self.assertIn("Refaça a pesquisa", message)
        self.assertIn("A fila não foi alterada", message)
        self.assertEqual(self.queue_state(), self.before)
        self.assertEqual(len(self.http_calls), self.calls_after_search)

    def test_product_without_classification_ids_is_still_accepted(self) -> None:
        self.open_settings(CHANGED)
        message = self.window._on_jueri_products_selected([jueri("181001", None, None, description="COLAR")])
        self.assertEqual(message, "✓ 1 produto adicionado à fila.")
        self.assertEqual(self.kinds()["181001"], LabelKind.STANDARD)

    def test_search_started_before_change_does_not_restore_old_results(self) -> None:
        with patch("ui.product_search_dialog.threading.Thread") as thread:
            self.panel.products_api = FakeProductsAPI([jueri("171005", 3, None)])
            self.panel.search_var.set("171005")
            self.panel._run_search()
            thread.call_args.kwargs["target"]()
        self.open_settings(CHANGED)
        for _ in range(5):
            self.root.after(60)
            self.root.update()
        self.assertEqual(self.panel.results, [])
        self.assertEqual(self.window.jueri_last_search_results, [])

    def test_new_search_after_change_uses_new_context(self) -> None:
        self.open_settings(CHANGED)
        self.search(jueri("171003", 3, None))
        self.assertEqual(len(self.http_calls), 2)
        self.add_from_panel()
        self.assertEqual(self.kinds()["171003"], LabelKind.RING_WITHOUT_MATERIAL)
        self.assert_no_request_after_search()


class IncompleteExcelTests(JueriContextTests):
    """ACHADO 02: a origem sem tipo não apaga o anel identificado pela outra."""

    def run_both_orders(self, excel_product, *jueri_products: Product):
        orders = []
        for order in ("jueri_primeiro", "excel_primeiro"):
            self.tab.print_queue.clear()
            self.conflicts.clear()
            self.search(*jueri_products)
            if order == "excel_primeiro":
                self.add_from_excel_table(excel_product)
                self.add_from_panel()
            else:
                self.add_from_panel()
                self.add_from_excel_table(excel_product)
            orders.append((order, list(self.conflicts), list(self.tab.print_queue)))
        return orders

    def assert_both_orders(self, excel_product, jueri_product, check) -> None:
        for order, conflicts, items in self.run_both_orders(excel_product, jueri_product):
            with self.subTest(order=order):
                check(conflicts, items)

    def test_architect_scenario_ring_kept_pending(self) -> None:
        def check(conflicts, items):
            item, = items
            self.assertEqual(conflicts, [])
            self.assertEqual((item.product.codigo, item.quantity), ("131770", 2))
            self.assertIs(label_kind(item.product), LabelKind.RING_WITHOUT_MATERIAL)
        self.assert_both_orders(excel(subcategory="", category="BANHADO PRATA"), jueri("131770", 3, None), check)

    def test_excel_without_any_classification_keeps_ring_pending(self) -> None:
        def check(conflicts, items):
            item, = items
            self.assertIs(label_kind(item.product), LabelKind.RING_WITHOUT_MATERIAL)
        self.assert_both_orders(excel(subcategory="", category=""), jueri("131770", 3, None), check)

    def test_jueri_ring_in_subcategory_with_incomplete_excel(self) -> None:
        def check(conflicts, items):
            item, = items
            self.assertIs(label_kind(item.product), LabelKind.RING_WITHOUT_MATERIAL)
        self.assert_both_orders(excel(subcategory="", category="BANHADO PRATA"), jueri("131770", 1, 11), check)

    def test_complete_excel_keeps_approved_ring_label(self) -> None:
        def check(conflicts, items):
            item, = items
            self.assertEqual(conflicts, [])
            self.assertEqual(item.product.attributes["origem"], "excel")
            self.assertIs(label_kind(item.product), LabelKind.RING)
        self.assert_both_orders(excel(), jueri("131770", 3, None), check)

    def test_excel_ring_without_material_stays_in_blocked_ring_lot(self) -> None:
        def check(conflicts, items):
            item, = items
            self.assertIs(label_kind(item.product), LabelKind.RING)
        self.assert_both_orders(excel(subcategory="ANEL", category=""), jueri("131770", 4, 41), check)

    def test_quantities_are_summed_in_both_orders(self) -> None:
        def check(conflicts, items):
            item, = items
            self.assertEqual(item.quantity, 5)
            self.assertIs(label_kind(item.product), LabelKind.RING_WITHOUT_MATERIAL)
        self.assert_both_orders(excel(subcategory="", category="BANHADO PRATA", quantity=3),
                                jueri("131770", 3, None, quantity=2), check)

    def test_price_conflict_resolved_with_excel_keeps_ring_pending(self) -> None:
        def check(conflicts, items):
            self.assertEqual([[c.field for c in plan.conflicts] for plan in conflicts], [["Preço"]])
            item, = items
            self.assertEqual(item.product.preco, 77.9)
            self.assertIs(label_kind(item.product), LabelKind.RING_WITHOUT_MATERIAL)
        self.assert_both_orders(excel(subcategory="", category="BANHADO PRATA"),
                                jueri("131770", 3, None, price=79.9), check)

    def test_choosing_jueri_data_keeps_ring_pending(self) -> None:
        self.conflict_choice = "jueri"
        def check(conflicts, items):
            item, = items
            self.assertEqual(item.product.attributes["origem"], "jueri")
            self.assertIs(label_kind(item.product), LabelKind.RING_WITHOUT_MATERIAL)
        self.assert_both_orders(excel(subcategory="", category="BANHADO PRATA"),
                                jueri("131770", 3, None, price=79.9), check)

    def test_cancelled_conflict_preserves_previous_queue(self) -> None:
        self.conflict_choice = "cancel"
        self.add_from_excel_table(excel(subcategory="", category="BANHADO PRATA", quantity=3))
        before = self.queue_state()
        before_kinds = self.kinds()
        self.search(jueri("131770", 3, None, price=79.9))
        feedback = self.add_from_panel()
        self.assertEqual(feedback, "Inclusão cancelada. A fila não foi alterada.")
        self.assertEqual(self.queue_state(), before)
        self.assertEqual(self.kinds(), before_kinds)

    def test_real_classification_conflict_is_preserved(self) -> None:
        def check(conflicts, items):
            self.assertEqual([[c.field for c in plan.conflicts] for plan in conflicts], [["Classificação"]])
        self.assert_both_orders(excel(subcategory="COLAR"), jueri("131770", 3, None), check)

    def test_conventional_products_without_ring_evidence_stay_standard(self) -> None:
        def check(conflicts, items):
            item, = items
            self.assertEqual(conflicts, [])
            self.assertEqual(item.quantity, 2)
            self.assertIs(label_kind(item.product), LabelKind.STANDARD)
        self.assert_both_orders(excel(subcategory="COLAR", description="COLAR"),
                                jueri("131770", 1, 12, description="COLAR"), check)

    def test_pending_row_needs_confirmation_and_prints_conventional_excel_data(self) -> None:
        self.search(jueri("131770", 3, None))
        self.add_from_panel()
        self.add_from_excel_table(excel(subcategory="", category="BANHADO PRATA"))
        item, = self.tab.print_queue
        expected = standard_rows([PrintItem(excel(subcategory="", category="BANHADO PRATA"), 2)])
        with patch("ui.catalog_tab.messagebox.askyesno", return_value=False):
            dialog = self.dispatch(False)
        dialog.assert_called_once_with(self.root, 0, 0, pending=2)
        self.send.assert_not_called()
        with patch("ui.catalog_tab.messagebox.askyesno", return_value=False):
            self.dispatch("pending")
        self.send.assert_not_called()
        self.assertEqual(self.tab.print_queue.total_labels(), 2)
        with patch("ui.catalog_tab.messagebox.askyesno", return_value=True) as ask:
            self.dispatch("pending")
        self.assertIn("131770", ask.call_args_list[0].args[1])
        self.assertIn("planilha Excel", ask.call_args_list[0].args[1])
        self.assertEqual([call.args[0] for call in self.send.call_args_list], expected)
        self.assertTrue(all("^PW760" not in zpl for zpl in expected))
        self.assertTrue(self.tab.print_queue.is_empty())


if __name__ == "__main__":
    unittest.main()

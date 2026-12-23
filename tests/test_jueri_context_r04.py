"""Rodada 04: categorias do Jueri atualizadas a cada nova pesquisa, pesquisa
presa ao contexto em que começou e anel preservado em consolidações
sucessivas.

Usa a montagem da Rodada 03: callbacks reais da MainWindow, troca de abas
pelo Notebook, Configurações por _open_settings e o JueriClient real com get
simulado (credenciais sintéticas, nenhuma rede real). Aqui a pesquisa passa
pelo worker real de _run_search, executado em linha.
"""

from __future__ import annotations

import copy
from typing import Any
from unittest.mock import patch

from app.api.product import Product
from core.label_classification import LabelKind, label_kind
from core.print_item import PrintItem
from test_jueri_context_r03 import CHANGED, JueriContextTests
from test_jueri_real_path_r02 import CATEGORIES_PAYLOAD, FakeProductsAPI, excel, jueri, standard_rows


class CountingProductsAPI(FakeProductsAPI):
    def __init__(self, products: list[Product], during_query=None) -> None:
        super().__init__(products)
        self.calls = 0
        self.during_query = during_query

    def _query(self) -> None:
        self.calls += 1
        if self.during_query is not None:
            self.during_query()

    def search_multiple_products(self, codes: list[str], **filters: Any) -> list[Product]:
        self._query()
        return super().search_multiple_products(codes, **filters)

    def search_products(self, search: str | None = None) -> Any:
        self._query()
        return super().search_products(search)


class R04Tests(JueriContextTests):
    def setUp(self) -> None:
        super().setUp()
        self.payload = copy.deepcopy(CATEGORIES_PAYLOAD)
        self.tokens: list[str] = []
        # Função comum na classe: o Python a liga a cada cliente, e o token de quem pediu fica registrado.
        self.enterContext(patch("app.api.client.JueriClient.get", new=lambda client, path, params=None:
                                self._client_get(client, path, params)))

    def _client_get(self, client: Any, path: str, params: dict[str, Any] | None = None) -> Any:
        self.tokens.append(client.credentials.token)
        self.http_calls.append(path)
        if self.http_failure is not None:
            raise self.http_failure
        if path.endswith("/produto/categoria"):
            return copy.deepcopy(self.payload)
        raise AssertionError(f"requisição inesperada: {path}")

    def set_category(self, category_id: int, name: str) -> None:
        for category in self.payload["data"]:
            if category["id"] == category_id:
                category["nome"] = name
                return
        self.payload["data"].append({"id": category_id, "nome": name, "subcategoria": []})

    def start_search(self, api: CountingProductsAPI) -> Any:
        """Inicia a pesquisa real e devolve o worker sem executá-lo."""
        self.panel.products_api = api
        with patch("ui.product_search_dialog.threading.Thread") as thread:
            self.panel.search_var.set(",".join(p.codigo_barras for p in api.products))
            self.panel._run_search()
        return thread.call_args.kwargs["target"]

    def pump(self) -> None:
        for _ in range(10):
            self.root.after(50)
            self.root.update()

    def run_search(self, *products: Product) -> CountingProductsAPI:
        api = CountingProductsAPI(list(products))
        self.start_search(api)()
        self.pump()
        self.calls_after_search = len(self.http_calls)
        return api

    def item(self) -> PrintItem:
        item, = self.tab.print_queue
        return item


class CategoryRefreshTests(R04Tests):
    """ACHADO 01: categoria renomeada ou criada no Jueri."""

    def setUp(self) -> None:
        super().setUp()
        self.set_category(7, "COLAR")

    def test_renamed_category_is_recognized_by_new_search_after_tab_switch(self) -> None:
        self.run_search(jueri("171020", 7, None))
        self.set_category(7, "ANEL")
        self.switch_tabs()
        self.run_search(jueri("171020", 7, None))
        self.add_from_panel()
        self.assertEqual(self.item().product.attributes["categoria_visual"], "ANEL")
        self.assertIs(label_kind(self.item().product), LabelKind.RING_WITHOUT_MATERIAL)
        self.assert_no_request_after_search()

    def test_renamed_category_is_recognized_after_settings_without_change(self) -> None:
        self.run_search(jueri("171020", 7, None))
        self.set_category(7, "ANEL")
        self.open_settings()
        self.run_search(jueri("171020", 7, None))
        self.add_from_panel()
        self.assertIs(label_kind(self.item().product), LabelKind.RING_WITHOUT_MATERIAL)
        self.assert_no_request_after_search()

    def test_existing_results_keep_classification_of_their_search(self) -> None:
        self.run_search(jueri("171020", 7, None))
        self.set_category(7, "ANEL")
        self.switch_tabs()
        self.open_settings()
        self.assertEqual(len(self.panel.results), 1)
        self.add_from_panel()
        self.assertEqual(self.item().product.attributes["categoria_visual"], "COLAR")
        self.assertIs(label_kind(self.item().product), LabelKind.STANDARD)
        self.assert_no_request_after_search()

    def test_new_ring_category_is_recognized_by_new_search(self) -> None:
        self.run_search(jueri("171021", 8, None))
        self.set_category(8, "ANEL")
        self.switch_tabs()
        self.run_search(jueri("171021", 8, None))
        self.add_from_history()
        self.assertEqual(self.item().product.attributes["categoria_visual"], "ANEL")
        self.assertIs(label_kind(self.item().product), LabelKind.RING_WITHOUT_MATERIAL)
        self.assert_no_request_after_search()

    def test_new_ring_category_found_without_leaving_the_tab(self) -> None:
        self.run_search(jueri("171021", 8, None))
        self.set_category(8, "ANEL")
        self.run_search(jueri("171021", 8, None))
        self.add_by_double_click()
        self.assertIs(label_kind(self.item().product), LabelKind.RING_WITHOUT_MATERIAL)
        self.assert_no_request_after_search()

    def test_unknown_classification_id_is_not_silently_standard(self) -> None:
        self.run_search(jueri("171021", 8, None), jueri("181002", 4, 41, description="COLAR"))
        feedback = self.add_from_panel()
        self.assertEqual(feedback, "✓ 2 produtos adicionados à fila.")
        self.assertEqual(self.kinds(), {"171021": LabelKind.RING_WITHOUT_MATERIAL, "181002": LabelKind.STANDARD})
        self.assert_no_request_after_search()
        with patch("ui.catalog_tab.messagebox.askyesno", return_value=False) as ask:
            self.dispatch("pending")
        self.assertIn("171021", ask.call_args_list[0].args[1])
        self.assertIn("não consta", ask.call_args_list[0].args[1])
        self.send.assert_not_called()

    def test_unknown_classification_prints_conventional_only_after_confirmation(self) -> None:
        self.run_search(jueri("171021", 8, None, quantity=2))
        self.add_from_panel()
        expected = standard_rows(list(self.tab.print_queue))
        with patch("ui.catalog_tab.messagebox.askyesno", return_value=False):
            self.dispatch(False)
        self.send.assert_not_called()
        with patch("ui.catalog_tab.messagebox.askyesno", return_value=True):
            self.dispatch("pending")
        self.assertEqual([call.args[0] for call in self.send.call_args_list], expected)

    def test_conventional_search_keeps_request_count(self) -> None:
        self.run_search(jueri("181002", 4, 41, description="COLAR"))
        self.run_search(jueri("181002", 4, 41, description="COLAR"))
        self.assertEqual(len(self.http_calls), 1)


class SearchContextTests(R04Tests):
    """ACHADO 01: a pesquisa usa só o contexto com que foi iniciada."""

    def setUp(self) -> None:
        super().setUp()
        self.run_search(jueri("171003", 3, None))
        self.tokens.clear()
        self.http_calls.clear()

    def test_worker_deferred_past_credential_change_makes_no_query(self) -> None:
        old = CountingProductsAPI([jueri("171005", 3, None)])
        worker = self.start_search(old)
        self.open_settings(CHANGED)
        worker()
        self.pump()
        self.assertEqual(old.calls, 0)
        self.assertEqual(self.http_calls, [])
        self.assertEqual(self.panel.results, [])
        self.assertEqual(self.window.jueri_last_search_results, [])

    def test_worker_running_during_change_uses_only_its_own_context(self) -> None:
        old = CountingProductsAPI([jueri("171005", 8, None)], during_query=lambda: self.open_settings(CHANGED))
        self.start_search(old)()
        self.pump()
        self.assertEqual(old.calls, 1)
        self.assertNotIn("token-sintetico-2", self.tokens)
        self.assertTrue(all(path.endswith("/produto/categoria") for path in self.http_calls))
        self.assertEqual(self.panel.results, [])
        self.assertEqual(self.window.jueri_last_search_results, [])

    def test_search_after_change_uses_new_context(self) -> None:
        self.open_settings(CHANGED)
        self.run_search(jueri("171003", 3, None))
        self.assertEqual(self.tokens, ["token-sintetico-2"])
        self.add_from_panel()
        self.assertIs(label_kind(self.item().product), LabelKind.RING_WITHOUT_MATERIAL)
        self.assert_no_request_after_search()


class SuccessiveConsolidationTests(R04Tests):
    """ACHADO 02: a evidência de anel atravessa consolidações sucessivas."""

    def setUp(self) -> None:
        super().setUp()
        self.add_from_excel_table(excel("131770", subcategory="ANEL", category="BANHADO PRATA"))
        self.conflict_choice = "jueri"
        self.run_search(jueri("131770", 1, None, price=79.9))
        self.add_from_panel()
        self.conflicts.clear()

    def test_architect_sequence_step_three(self) -> None:
        self.assertEqual(self.item().quantity, 2)
        self.assertEqual(self.item().product.attributes["origem"], "jueri")
        self.assertIs(label_kind(self.item().product), LabelKind.RING_WITHOUT_MATERIAL)

    def test_excel_without_classification_keeps_pending_ring(self) -> None:
        for choice in ("excel", "jueri"):
            with self.subTest(choice=choice):
                self.conflict_choice = choice
                before = self.item().quantity
                self.add_from_excel_table(excel("131770", subcategory="", category="", price=79.9))
                self.assertEqual(self.item().quantity, before + 1)
                self.assertIs(label_kind(self.item().product), LabelKind.RING_WITHOUT_MATERIAL)

    def test_cancelled_successive_consolidation_preserves_queue(self) -> None:
        self.conflict_choice = "cancel"
        before = self.item()
        self.add_from_excel_table(excel("131770", subcategory="", category="", price=79.9))
        self.assertEqual(len(self.conflicts), 1)
        self.assertIs(self.item().product, before.product)
        self.assertEqual(self.item().quantity, 2)
        self.assertIs(label_kind(self.item().product), LabelKind.RING_WITHOUT_MATERIAL)

    def test_jueri_again_keeps_pending_ring(self) -> None:
        self.add_from_panel()
        self.assertEqual(self.item().quantity, 3)
        self.assertIs(label_kind(self.item().product), LabelKind.RING_WITHOUT_MATERIAL)

    def test_complete_excel_classification_resolves_pending(self) -> None:
        self.add_from_excel_table(excel("131770", subcategory="ANEL", category="BANHADO PRATA", price=79.9))
        self.assertEqual(self.conflicts, [])
        self.assertEqual(self.item().quantity, 3)
        self.assertEqual(self.item().product.attributes["origem"], "excel")
        self.assertIs(label_kind(self.item().product), LabelKind.RING)

    def choose_on_classification_conflict(self, choice: str) -> None:
        self.conflict_choice = choice
        self.add_from_excel_table(excel("131770", subcategory="COLAR", category="", price=79.9))
        fields = [conflict.field for plan in self.conflicts for conflict in plan.conflicts]
        self.assertIn("Classificação", fields)
        self.assertEqual(self.item().quantity, 3)

    def test_explicit_classification_choice_of_excel_resolves_as_standard(self) -> None:
        self.choose_on_classification_conflict("excel")
        self.assertIs(label_kind(self.item().product), LabelKind.STANDARD)

    def test_explicit_classification_choice_of_jueri_keeps_pending_ring(self) -> None:
        self.choose_on_classification_conflict("jueri")
        self.assertIs(label_kind(self.item().product), LabelKind.RING_WITHOUT_MATERIAL)

    def test_notice_names_excel_as_origin_of_ring_identification(self) -> None:
        with patch("ui.catalog_tab.messagebox.askyesno", return_value=False) as ask:
            self.dispatch("pending")
        message = ask.call_args_list[0].args[1]
        self.assertIn("131770", message)
        self.assertIn("planilha Excel identificou", message)
        self.assertNotIn("O Jueri", message)
        self.assertNotIn("planilha Excel não informa", message)
        self.send.assert_not_called()

    def test_confirmed_pending_ring_prints_chosen_record_as_conventional(self) -> None:
        self.add_from_excel_table(excel("131770", subcategory="", category="", price=79.9))
        expected = standard_rows(list(self.tab.print_queue))
        with patch("ui.catalog_tab.messagebox.askyesno", return_value=True):
            self.dispatch("pending")
        self.assertEqual([call.args[0] for call in self.send.call_args_list], expected)
        self.assertTrue(all("^PW760" not in zpl for zpl in expected))


class NoticeOriginTests(R04Tests):
    def test_notice_names_jueri_when_jueri_identified_the_ring(self) -> None:
        self.run_search(jueri("131770", 3, None))
        self.add_from_panel()
        self.add_from_excel_table(excel("131770", subcategory="", category="BANHADO PRATA"))
        with patch("ui.catalog_tab.messagebox.askyesno", return_value=False) as ask:
            self.dispatch("pending")
        message = ask.call_args_list[0].args[1]
        self.assertIn("Jueri identificou", message)
        self.assertNotIn("planilha Excel identificou", message)

    def test_conventional_products_stay_standard_in_successive_consolidations(self) -> None:
        self.run_search(jueri("131770", 1, 12, description="COLAR"))
        self.add_from_panel()
        self.add_from_excel_table(excel("131770", subcategory="COLAR", description="COLAR"))
        self.add_from_excel_table(excel("131770", subcategory="COLAR", description="COLAR"))
        self.assertEqual(self.conflicts, [])
        self.assertEqual(self.item().quantity, 3)
        self.assertIs(label_kind(self.item().product), LabelKind.STANDARD)

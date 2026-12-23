"""Regressões da v1.3.0: referências físicas, API Jueri, fila entre origens, título e configurações."""
import re
import tkinter as tk
import unittest
from typing import Any
from unittest.mock import Mock, patch

from app.api.product import Product
from core.catalog_repository import CatalogRepository
from core.label_data import LabelData
from core.print_item import PrintItem
from core.print_layout import BATCH_COLUMN_PITCH, BATCH_ROW_COLUMNS
from core.print_queue import PrintQueue
from core.print_queue_adapter import PrintQueueAdapter, is_ring, ring_material
from core.printer import PrinterService
from core.queue_consolidation import plan_addition
from core.zpl_builder import ZplBuilder
from ui.catalog_tab import APP_TITLE, CatalogTab, _ConflictDialog, _RollDialog

# ZPL da V6 homologada fisicamente (faces originais).
V6_REFERENCE_131770 = (
    "^XA\n^CI28\n^PW760\n^LL96\n^FO63,3\n^BY2\n^BCN,32,N,N,N\n^FD>;131770^FS\n"
    "^FO38,42^FB186,1,0,C,0^A0N,18,18^FD131770^FS\n"
    "^FO38,66^A0N,15,15^FDANEL TRANÇADO CRAVEJADO^FS\n"
    "^FO256,3^FB208,1,0,C,0^A0N,23,23^FDNº 15^FS\n"
    "^FO256,31^FB208,1,0,C,0^A0N,17,17^FDBANHADO PRATA^FS\n"
    "^FO256,56^FB208,1,0,C,0^A0N,26,26^FDR$ 77,90^FS\n^XZ"
)
V6_REFERENCE_131390 = (
    "^XA\n^CI28\n^PW760\n^LL96\n^FO63,3\n^BY2\n^BCN,32,N,N,N\n^FD>;131390^FS\n"
    "^FO38,42^FB186,1,0,C,0^A0N,18,18^FD131390^FS\n"
    "^FO38,66^A0N,15,14^FDANEL REG MICRO ZIRCONIA FL^FS\n"
    "^FO256,31^FB208,1,0,C,0^A0N,17,17^FDBANHADO PRATA^FS\n"
    "^FO256,56^FB208,1,0,C,0^A0N,26,26^FDR$ 99,90^FS\n^XZ"
)

# Faces invertidas (complemento da rodada 01, autorizado pela diretoria).
REFERENCE_131770 = (
    "^XA\n^CI28\n^PW760\n^LL96\n^FO303,3\n^BY2\n^BCN,32,N,N,N\n^FD>;131770^FS\n"
    "^FO278,42^FB186,1,0,C,0^A0N,18,18^FD131770^FS\n"
    "^FO278,66^A0N,15,15^FDANEL TRANÇADO CRAVEJADO^FS\n"
    "^FO64,3^FB172,1,0,C,0^A0N,23,23^FDNº 15^FS\n"
    "^FO64,31^FB172,1,0,C,0^A0N,17,17^FDBANHADO PRATA^FS\n"
    "^FO64,56^FB172,1,0,C,0^A0N,26,26^FDR$ 77,90^FS\n^XZ"
)
REFERENCE_131390 = (
    "^XA\n^CI28\n^PW760\n^LL96\n^FO303,3\n^BY2\n^BCN,32,N,N,N\n^FD>;131390^FS\n"
    "^FO278,42^FB186,1,0,C,0^A0N,18,18^FD131390^FS\n"
    "^FO278,66^A0N,15,14^FDANEL REG MICRO ZIRCONIA FL^FS\n"
    "^FO64,31^FB172,1,0,C,0^A0N,17,17^FDBANHADO PRATA^FS\n"
    "^FO64,56^FB172,1,0,C,0^A0N,26,26^FDR$ 99,90^FS\n^XZ"
)
MATERIALS = ("BANHADO OURO", "BANHADO PRATA", "AÇO INOX - PRATA", "AÇO INOX - DOURADO", "PRATA 925")


def swap_v6_faces(v6: str) -> list[str]:
    """Única transformação autorizada sobre a V6: a face do código vai +240 e
    a face de informações passa para a área útil 64..236 (^FB172)."""
    lines = []
    for line in v6.split("\n"):
        match = re.match(r"\^FO(\d+),(\d+)(.*)", line)
        if match:
            x, y, rest = int(match[1]), match[2], match[3]
            if x < 240:
                x += 240
            else:
                x, rest = 64, rest.replace("^FB208,", "^FB172,")
            line = f"^FO{x},{y}{rest}"
        lines.append(line)
    return lines


def material_font_width(material: str) -> int:
    return min(17, int(172 / (len(material) * 0.75)))


class SwappedFacesTests(unittest.TestCase):
    def assert_authorized_change(self, v6: str, current: str, material: str) -> None:
        expected, actual = swap_v6_faces(v6), current.split("\n")
        self.assertEqual(len(expected), len(actual))
        for want, got in zip(expected, actual):
            if want.startswith("^FO64,31^"):
                want = re.sub(r"\^A0N,17,\d+", f"^A0N,17,{material_font_width(material)}", want)
            self.assertEqual(got, want)

    def test_only_horizontal_positions_changed_against_v6(self):
        self.assert_authorized_change(V6_REFERENCE_131770, REFERENCE_131770, "BANHADO PRATA")
        self.assert_authorized_change(V6_REFERENCE_131390, REFERENCE_131390, "BANHADO PRATA")

    def test_every_material_size_and_description_against_v6_rules(self):
        names = ("ANEL", "ANEL TRANÇADO CRAVEJADO", "ANEL REG MICRO ZIRCONIA FLOR NAVETE", "W" * 40, "Ç" * 30)
        for material in MATERIALS:
            for number in ("", "15", "Aro 18", "REGULÁVEL"):
                for name in names:
                    with self.subTest(material=material, number=number, name=name):
                        row = ZplBuilder().build_ring(LabelData("131770", name, material, number, 129.9))
                        info = [line for line in row.split("\n") if line.startswith("^FO64,")]
                        code_face = [line for line in row.split("\n")[4:] if line.startswith("^FO") and not line.startswith("^FO64,")]
                        self.assertEqual([int(re.match(r"\^FO\d+,(\d+)", l)[1]) for l in info],
                                         ([3] if number else []) + [31, 56])
                        self.assertIn(f"^A0N,17,{material_font_width(material)}^FD{material}^FS", row)
                        for line in code_face:
                            self.assertGreaterEqual(int(re.match(r"\^FO(\d+)", line)[1]), 278)
                        found = re.search(r"\^FO(\d+),66\^A0N,15,(\d+)\^FD(.*?)\^FS", row)
                        self.assertEqual(found[3], name[:26].rstrip())
                        units = sum(0.32 if c in " Iil!.,:;|'" else 0.86 if c in "MWmw@%&" else 0.57 for c in found[3])
                        self.assertLessEqual(int(found[1]) + units * int(found[2]), 476)
                        self.assertGreaterEqual(int(found[1]), 278)

    def test_material_width_adapts_for_long_finishes(self):
        self.assertEqual({m: material_font_width(m) for m in MATERIALS}, {
            "BANHADO OURO": 17, "BANHADO PRATA": 17, "AÇO INOX - PRATA": 14,
            "AÇO INOX - DOURADO": 12, "PRATA 925": 17})

    def test_handle_and_glue_margin_stay_blank(self):
        row = ZplBuilder().build_ring(LabelData("131770", "W" * 40, "AÇO INOX - DOURADO", "30", 999.9))
        for x in map(int, re.findall(r"\^FO(\d+),", row)):
            self.assertTrue(64 <= x < 240 or 278 <= x < 480, x)
        barcode_x = int(re.search(r"\^FO(\d+),3\n\^BY2", row)[1])
        self.assertGreaterEqual(barcode_x - 240, 20)
        self.assertLessEqual(barcode_x + 136 + 20, 480)
        self.assertIn("^BCN,32,N,N,N", row)
        self.assertNotIn("^BCR", row)
        self.assertNotIn("^A0R", row)

    def test_price_that_no_longer_fits_blocks_instead_of_truncating(self):
        with self.assertRaisesRegex(ValueError, "não cabe"):
            ZplBuilder().build_ring(LabelData("131770", "ANEL", "BANHADO PRATA", "15", 1234.5))
        self.assertIn("^FDR$ 999,90^FS",
                      ZplBuilder().build_ring(LabelData("131770", "ANEL", "BANHADO PRATA", "15", 999.9)))


class FakeCategories:
    def __init__(self, name: str | None) -> None:
        self.name = name

    def nome_categoria(self, _category_id: int | None) -> str | None:
        return self.name


def api_product(code: str, category: str | None, number: str | None = None):
    raw = {
        "id": 1, "descricao": "PECA JUERI", "codigo_barras": code, "fk_categoria_id": 7,
        "numero_peca": number, "quantidade": 2,
        "tipo_preco": [{"id": 1, "nome": "Varejo", "pivot": {"preco": 89.9}}],
    }
    return Product.from_api(raw).to_catalog_product(FakeCategories(category))


def standard_rows(labels: list[LabelData]) -> list[str]:
    width = BATCH_COLUMN_PITCH * BATCH_ROW_COLUMNS
    return [
        ZplBuilder().build_row(labels[i : i + BATCH_ROW_COLUMNS], column_pitch=BATCH_COLUMN_PITCH, total_width=width)
        for i in range(0, len(labels), BATCH_ROW_COLUMNS)
    ]


class PhysicalReferenceTests(unittest.TestCase):
    def test_131770_matches_validated_label(self):
        label = LabelData("131770", "ANEL TRANÇADO CRAVEJADO", "BANHADO PRATA", "15", 77.9)
        self.assertEqual(ZplBuilder().build_ring(label), REFERENCE_131770)

    def test_131390_matches_validated_label_without_size(self):
        label = LabelData("131390", "ANEL REG MICRO ZIRCONIA FLOR NAVETE", "BANHADO PRATA", "", 99.9)
        self.assertEqual(ZplBuilder().build_ring(label), REFERENCE_131390)


class JueriCompatibilityTests(unittest.TestCase):
    def test_api_product_with_material_category_keeps_standard_label(self):
        product = api_product("171007", "BANHADO PRATA", "16")
        self.assertFalse(is_ring(product))
        queue = PrintQueue()
        queue.add(product, 2)
        legacy = PrintQueueAdapter.to_label_data(queue)
        selected = PrintQueueAdapter.labels_for_items(queue.to_list())
        self.assertEqual(legacy, selected)
        self.assertEqual(selected[0].categoria, "BANHADO PRATA")
        self.assertEqual(standard_rows(legacy), standard_rows(selected))

    def test_api_ring_without_material_is_identified_and_blocked(self):
        product = api_product("171008", "ANEL")
        self.assertTrue(is_ring(product))
        with self.assertRaisesRegex(ValueError, "171008"):
            ring_material(product)

    def test_api_product_without_category_is_standard(self):
        product = api_product("171009", None)
        self.assertFalse(is_ring(product))
        label, = PrintQueueAdapter.labels_for_items([PrintItem(product)])
        self.assertEqual(label.categoria, "")


class RecordingConfigManager:
    def __init__(self) -> None:
        self.saved: list[dict[str, Any]] = []

    def save(self, config: dict[str, Any]) -> None:
        self.saved.append(dict(config))


class QueueFlowTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("Sem display Tk")
        self.addCleanup(self.root.destroy)
        self.manager = RecordingConfigManager()
        self.config: dict[str, Any] = {"last_printer": "Teste", "jueri": {"enabled": True}}
        self.tab = CatalogTab(self.root, self.manager, self.config)
        self.tab.printer_var.set("Teste")
        self.send = self.enterContext(patch.object(PrinterService, "print_raw"))
        self.enterContext(patch("ui.catalog_tab.log_print_job"))
        self.enterContext(patch("ui.catalog_tab.messagebox.showerror"))
        self.warn = self.enterContext(patch("ui.catalog_tab.messagebox.showwarning"))
        self.enterContext(patch("ui.catalog_tab.messagebox.askyesno", return_value=True))
        self.thread = self.enterContext(patch("ui.catalog_tab.threading.Thread"))

    def dispatch(self, choice):
        with patch("ui.catalog_tab._RollDialog") as dialog:
            dialog.return_value.result = choice
            self.tab._on_print_queue()
        if self.thread.called:
            kwargs = self.thread.call_args.kwargs
            kwargs["target"](*kwargs["args"])
            self.root.update()
            self.thread.reset_mock()
        return dialog

    def test_api_ring_without_material_is_pending_not_blocked(self):
        # Rodada 01: o anel do Jueri sem material deixa de ficar bloqueado; vai a um
        # grupo próprio que só imprime no modelo Padrão após confirmação explícita.
        self.tab.add_product_to_queue(api_product("171008", "ANEL"))
        self.tab.add_product_to_queue(api_product("171007", "BANHADO PRATA"))
        dialog = self.dispatch(True)
        dialog.assert_called_once_with(self.root, 2, 0, pending=2)
        self.send.assert_not_called()
        self.assertEqual(self.tab.print_queue.total_labels(), 4)
        self.dispatch(False)
        self.assertEqual(self.send.call_count, 1)
        self.assertNotIn("171008", self.send.call_args.args[0])
        self.assertEqual(self.tab.print_queue.total_labels(), 2)
        self.assertEqual([i.product.codigo for i in self.tab.print_queue], ["171008"])

    def test_printing_both_rolls_does_not_change_configuration(self):
        snapshot = {key: value for key, value in self.config.items()}
        self.tab.add_product_to_queue(api_product("171007", "BANHADO PRATA"))
        ring = api_product("171010", "ANEL")
        ring.attributes["categoria_visual"] = "BANHADO OURO"
        self.tab.add_product_to_queue(ring)
        # Rodada 02: anel do Jueri, mesmo com material, nunca vai sozinho ao rolo de anel.
        self.dispatch(True).assert_called_once_with(self.root, 2, 0, pending=2)
        self.dispatch(False)
        self.dispatch("pending")
        self.assertTrue(all("^PW760" not in call.args[0] for call in self.send.call_args_list))
        self.assertTrue(self.tab.print_queue.is_empty())
        self.assertEqual(self.config, snapshot)
        self.assertEqual(self.manager.saved, [])


def excel_product(code="131770", quantity=1, price=77.9, number="15", subcategory="ANEL", category="BANHADO PRATA",
                  description="ANEL TRANÇADO CRAVEJADO"):
    row = {"CODIGO": code, "DESCRICAO": description, "PRECO": price, "SUBCATEGORIA": subcategory,
           "CATEGORIA": category, "NUMERO": number, "QTD": quantity}
    column_map = {"codigo": "CODIGO", "descricao": "DESCRICAO", "preco": "PRECO", "categoria": "SUBCATEGORIA",
                  "numeracao": "NUMERO", "quantidade": "QTD"}
    return CatalogRepository(Mock())._to_product(row, column_map)


def jueri_ring(code="131770", category="ANEL", quantity=1, price=77.9, number="15"):
    raw = {"id": 1, "descricao": "ANEL TRANÇADO CRAVEJADO", "codigo_barras": code, "fk_categoria_id": 9,
           "numero_peca": number, "quantidade": quantity,
           "tipo_preco": [{"id": 1, "nome": "Varejo", "pivot": {"preco": price}}]}
    return Product.from_api(raw).to_catalog_product(FakeCategories(category))


class Round01FlowTests(QueueFlowTests):
    def rolls(self):
        return [("ANEL" if "^PW760" in call.args[0] else "PADRAO", re.findall(r"\^FD>;(\d+)\^FS", call.args[0]))
                for call in self.send.call_args_list]

    def test_four_architect_scenarios_print_two_ring_labels(self):
        builds = {"A": [jueri_ring(), excel_product()], "B": [excel_product(), jueri_ring()],
                  "C": [jueri_ring(category="BANHADO PRATA"), excel_product()],
                  "D": [excel_product(), jueri_ring(category="BANHADO PRATA")]}
        for name, products in builds.items():
            with self.subTest(scenario=name):
                self.tab.print_queue.clear()
                self.send.reset_mock()
                for product in products:
                    self.tab.add_product_to_queue(product)
                self.dispatch(True).assert_called_once_with(self.root, 0, 2)
                self.assertEqual(self.rolls(), [("ANEL", ["131770"]), ("ANEL", ["131770"])])
                self.assertEqual(self.send.call_args_list[0].args[0], REFERENCE_131770)
                self.assertTrue(self.tab.print_queue.is_empty())

    def test_excel_table_path_uses_same_consolidation(self):
        self.tab.add_product_to_queue(jueri_ring(quantity=2))
        self.tab.service = Mock(create_print_item=lambda p: PrintItem(p, p.attributes["default_quantity"]))
        self.tab.catalog_filtered_products = [excel_product(quantity=3)]
        self.tab.catalog_toast = Mock()
        with patch.object(self.tab.catalog_tree, "selection", return_value=("0",)):
            self.tab._on_add_to_queue()
        item, = self.tab.print_queue
        self.assertEqual((item.product.attributes["origem"], item.quantity), ("excel", 5))

    def test_conflict_cancel_keeps_previous_queue(self):
        self.tab.add_product_to_queue(jueri_ring(quantity=2, price=79.9))
        before = [(i.product, i.quantity) for i in self.tab.print_queue]
        with patch("ui.catalog_tab._ConflictDialog") as dialog:
            dialog.return_value.result = None
            self.tab.add_product_to_queue(excel_product(quantity=3))
        dialog.assert_called_once()
        self.assertEqual([c.field for c in dialog.call_args.args[1].conflicts], ["Preço"])
        self.assertEqual([(i.product, i.quantity) for i in self.tab.print_queue], before)

    def test_conflict_choice_consolidates(self):
        self.tab.add_product_to_queue(jueri_ring(quantity=2, number="16"))
        with patch("ui.catalog_tab._ConflictDialog") as dialog:
            dialog.return_value.result = dialog.call_args = None
            dialog.side_effect = lambda root, plan: Mock(result=plan.excel)
            self.tab.add_product_to_queue(excel_product(quantity=3))
        item, = self.tab.print_queue
        self.assertEqual((item.product.numeracao, item.quantity), ("15", 5))

    def test_pending_requires_explicit_confirmation_and_prints_v120_layout(self):
        product = jueri_ring(quantity=2)
        self.tab.add_product_to_queue(product)
        legacy = PrintQueue()
        legacy.add(product, 2)
        expected = standard_rows(PrintQueueAdapter.to_label_data(legacy))
        with patch("ui.catalog_tab.messagebox.askyesno", side_effect=[True, True, True]) as ask:
            self.dispatch("pending")
        self.assertIn("planilha Excel", ask.call_args_list[0].args[1])
        self.assertIn("131770", ask.call_args_list[0].args[1])
        self.assertEqual([c.args[0] for c in self.send.call_args_list], expected)
        self.assertTrue(self.tab.print_queue.is_empty())

    def test_pending_cancel_sends_nothing(self):
        self.tab.add_product_to_queue(jueri_ring(quantity=2))
        with patch("ui.catalog_tab.messagebox.askyesno", return_value=False):
            self.dispatch("pending")
        self.thread.assert_not_called()
        self.send.assert_not_called()
        self.assertEqual(self.tab.print_queue.total_labels(), 2)

    def test_pending_never_goes_to_standard_or_ring_rolls(self):
        self.tab.add_product_to_queue(jueri_ring("171111"))
        self.tab.add_product_to_queue(excel_product(quantity=2))
        self.tab.add_product_to_queue(excel_product("888888", 3, subcategory="BRINCO", category="BANHADO OURO"))
        self.dispatch(True).assert_called_once_with(self.root, 3, 2, pending=1)
        self.assertEqual(self.rolls(), [("ANEL", ["131770"]), ("ANEL", ["131770"])])
        self.send.reset_mock()
        self.dispatch(False)
        self.assertEqual(self.rolls(), [("PADRAO", ["888888", "888888", "888888"])])
        self.assertEqual([(i.product.codigo, i.quantity) for i in self.tab.print_queue], [("171111", 1)])

    def test_incomplete_excel_ring_does_not_block_standard(self):
        self.tab.add_product_to_queue(excel_product("700001", category=""))
        self.tab.add_product_to_queue(excel_product("888888", 1, subcategory="BRINCO", category="BANHADO OURO"))
        self.dispatch(True)
        self.send.assert_not_called()
        self.assertIn("700001", self.warn.call_args.args[1])
        self.dispatch(False)
        self.assertEqual(self.rolls(), [("PADRAO", ["888888"])])
        self.assertEqual([i.product.codigo for i in self.tab.print_queue], ["700001"])

    def test_failure_preserves_all_groups(self):
        self.tab.add_product_to_queue(jueri_ring("171111"))
        self.tab.add_product_to_queue(excel_product(quantity=2))
        self.tab.add_product_to_queue(excel_product("888888", 3, subcategory="BRINCO", category="BANHADO OURO"))
        self.send.side_effect = RuntimeError("Falha")
        for choice in (True, False, "pending"):
            with patch("ui.catalog_tab.messagebox.askyesno", return_value=True):
                self.dispatch(choice)
            self.assertEqual(self.tab.print_queue.total_labels(), 6)
            self.assertFalse(self.tab._printing_in_progress)

    def test_plural_excel_classification_goes_to_ring_roll(self):
        self.tab.add_product_to_queue(excel_product("131771", subcategory="ANÉIS"))
        self.tab.add_product_to_queue(excel_product("131772", subcategory="ALIANCAS", category="BANHADO OURO"))
        self.dispatch(True).assert_called_once_with(self.root, 0, 2)
        self.assertEqual(self.rolls(), [("ANEL", ["131771"]), ("ANEL", ["131772"])])


class RollDialogTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("Sem display Tk")
        self.addCleanup(self.root.destroy)

    def open_and_read(self, standard: int, rings: int, **extra: int) -> tuple[str, list[str]]:
        seen: dict[str, Any] = {}

        def inspect():
            dialog = next(w for w in self.root.winfo_children() if isinstance(w, _RollDialog))
            widgets = [w for frame in dialog.winfo_children() for w in frame.winfo_children()]
            widgets.extend(dialog.winfo_children())
            seen["title"] = dialog.title()
            seen["buttons"] = [w["text"] for w in widgets if w.winfo_class() == "TButton"]
            dialog.cancel()

        self.root.after(30, inspect)
        self.assertIsNone(_RollDialog(self.root, standard, rings, **extra).result)
        return seen["title"], seen["buttons"]

    def test_title_has_no_test_marker(self):
        title, _ = self.open_and_read(2, 3)
        self.assertEqual(title, f"{APP_TITLE} · Escolher etiqueta")
        self.assertNotIn("V6", title)
        self.assertNotIn("Teste", title)

    def test_single_ring_label_offers_direct_print_without_sample(self):
        _, buttons = self.open_and_read(0, 1)
        self.assertIn("Anel · 95 × 12 mm · 1 coluna    •    1 etiqueta", buttons)
        self.assertFalse(any(text.startswith("Imprimir 1") for text in buttons))
        self.assertFalse(any(text.startswith("Padrão") for text in buttons))

    def test_pending_button_only_when_pending(self):
        _, buttons = self.open_and_read(1, 2, pending=3)
        self.assertIn("Anéis do Jueri no modelo Padrão · 30 × 15 mm    •    3 etiquetas", buttons)
        _, buttons = self.open_and_read(1, 2)
        self.assertFalse(any("Jueri" in text for text in buttons))

    def test_pending_button_returns_pending(self):
        def choose():
            dialog = next(w for w in self.root.winfo_children() if isinstance(w, _RollDialog))
            widgets = [w for frame in dialog.winfo_children() for w in frame.winfo_children()]
            next(w for w in widgets if w.winfo_class() == "TButton" and "Jueri" in w["text"]).invoke()

        self.root.after(30, choose)
        self.assertEqual(_RollDialog(self.root, 0, 0, pending=1).result, "pending")

    def test_conflict_dialog_buttons(self):
        queue = PrintQueue()
        excel, jueri = excel_product(price=77.9), jueri_ring(price=79.9)
        queue.add(jueri, 1)
        plan = plan_addition(queue, excel, 1)
        for prefix, expected in (("Usar dados da planilha", excel), ("Usar dados do Jueri", jueri),
                                 ("Cancelar", None)):
            def choose(prefix=prefix):
                dialog = next(w for w in self.root.winfo_children() if isinstance(w, _ConflictDialog))
                widgets = [w for frame in dialog.winfo_children() for w in frame.winfo_children()]
                next(w for w in widgets if w.winfo_class() == "TButton" and w["text"].startswith(prefix)).invoke()

            self.root.after(30, choose)
            self.assertIs(_ConflictDialog(self.root, plan).result, expected)

    def test_counts_per_roll_are_shown(self):
        _, buttons = self.open_and_read(4, 3)
        self.assertIn("Padrão · 30 × 15 mm · 3 colunas    •    4 etiquetas", buttons)
        self.assertIn("Anel · 95 × 12 mm · 1 coluna    •    3 etiquetas", buttons)
        self.assertIn("Cancelar", buttons)


if __name__ == "__main__":
    unittest.main()

"""Testes sem hardware. A fila usa o mesmo catálogo e a mesma saída RAW."""
import hashlib
import re
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from openpyxl import Workbook

from core.catalog_excel_source import ExcelCatalogSource
from core.catalog_product import CatalogProduct
from core.catalog_repository import CatalogRepository
from core.catalog_settings import CatalogSettings
from core.label_data import LabelData
from core.print_queue_adapter import PrintQueueAdapter, is_ring, ring_material
from core.printer import PrinterService
from core.print_item import PrintItem
from core.zpl_builder import ZplBuilder
from ui.catalog_tab import CatalogTab, _RollDialog


def product(code="001234", category="ANEL", **attributes):
    return CatalogProduct(code, "Gota", 129.90, category, "18", "Loja", attributes)


class RingTests(unittest.TestCase):
    def test_classification_by_first_word(self):
        for name in ("ANEL", " anel  REGULÁVEL ", "anel solitario", "ANEL SOLITÁRIO",
                     "Anel regulavel", "Aliança", "ALIANCA", "ANEL REGULAVEL CRAVEJADO",
                     "ANEL REGULÁVEL CRAVEJADO", "anel infantil", "ANEL SOLITÁRIO - GOTA",
                     "ALIANÇA LISA", "ANEL-REGULÁVEL", "ANEL / PRATA"):
            with self.subTest(name=name):
                self.assertTrue(is_ring(product(category=name)))
        for name in ("ANELADO", "BRINCO CHANEL", "CHANEL", "PORTA ANEL", "KIT ANEL", "ANELARIA",
                     "MEIA ALIANÇA", "SOLITÁRIO", "PINGENTE", ""):
            item = product(category=name)
            item.descricao = "Anel solitário"
            with self.subTest(name=name):
                self.assertFalse(is_ring(item))

    def test_existing_excel_mapping_and_optional_types(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "catalogo.xlsx"
            book = Workbook()
            sheet = book.active
            sheet.title = "Loja"
            sheet.append(["CODIGO", "CATEGORIA", "SUBCATEGORIA", "QTD"])
            sheet.append(["001234", "PRATA", "ANEL SOLITÁRIO", 2])
            sheet.append(["001235", "ALIANÇA", "OURO", 1])
            sheet.append(["001236", "BRINCO", "ARGOLA", 3])
            book.save(path)
            before = path.read_bytes()
            settings = CatalogSettings(selected_sheets=["Loja"], column_map={
                "codigo": "CODIGO", "categoria": "SUBCATEGORIA",
                "categoria_visual": "CATEGORIA", "quantidade": "QTD",
            })
            items = CatalogRepository(ExcelCatalogSource(path)).load(settings)
            self.assertEqual([is_ring(p) for p in items], [True, True, False])
            self.assertEqual(items[0].codigo, "001234")
            self.assertEqual(items[0].attributes["default_quantity"], 2)
            self.assertEqual(path.read_bytes(), before)
        self.assertTrue(is_ring(product(category="PRATA", subcategoria_visual="ANEL")))

    def test_two_faces_and_blank_tail(self):
        zpl = ZplBuilder().build_ring(LabelData("001234", "Gota", "BANHADO PRATA", "18", 129.9))
        self.assertTrue(zpl.startswith("^XA\n^CI28\n^PW760\n^LL96\n"))
        self.assertEqual(zpl.count("^BCN"), 1)
        for data in (">;001234", "001234", "Nº 18", "BANHADO PRATA", "Gota", "R$ 129,90"):
            self.assertIn(f"^FD{data}^FS", zpl)
        fields = re.findall(r"\^FO(\d+),(\d+)\^FB(\d+),1,0,C,0\^A0N,(\d+)", zpl)
        self.assertEqual(len(fields), 4)  # descrição sem bloco de quebra
        for field in fields:
            x, y, width, height = map(int, field)
            self.assertLessEqual(x + width, 240 if x < 240 else 480)
            self.assertLessEqual(y + height, 96)
        # Faces invertidas: o código de barras passa para a segunda face (+240).
        self.assertIn("^FO303,3\n^BY2\n^BCN,32,N,N,N", zpl)

    def test_control_characters_long_description_and_optional_fields(self):
        zpl = ZplBuilder().build_ring(LabelData("123456", "^XZ~\\&\n" + "W"*120, "PRATA 925", "", None))
        self.assertEqual(zpl.count("^XZ"), 1)
        for text in ("~", "\\&", "W"*27, "Aro", "Nº", "R$", "None"):
            self.assertNotIn(text, zpl)

    def test_adjustable_size_does_not_repeat_aro(self):
        zpl = ZplBuilder().build_ring(LabelData("001234", "Gota", "AÇO INOX - PRATA", "REGULÁVEL", 120.0))
        self.assertIn("^FDREGULÁVEL^FS", zpl)

    def test_no_incomplete_barcode(self):
        for code in ("", "00123", "12345678", "123^56", "12345A"):
            with self.subTest(code=code), self.assertRaises(ValueError):
                ZplBuilder().build_ring(LabelData(code, "Gota", "ANEL", "18", 120.0))

    def test_both_column_orders_with_only_one_mapped(self):
        for material in ("BANHADO PRATA", "BANHADO OURO", "PRATA 925", "AÇO INOX - DOURADO", "AÇO INOX - PRATA"):
            for left, right in ((material, "ANEL"), ("ALIANÇA", material)):
                row = {"CATEGORIA": left, "SUBCATEGORIA": right, "Categoria2": "não usar"}
                item = CatalogRepository(Mock())._to_product(row, {"categoria": "SUBCATEGORIA"})
                self.assertTrue(is_ring(item))
                self.assertEqual(ring_material(item), material)
                label, = PrintQueueAdapter.labels_for_items([PrintItem(item)], ring=True)
                self.assertEqual(label.categoria, material)
                self.assertEqual(item.display_category, right)
                zpl = ZplBuilder().build_ring(LabelData("001234", "Gota", label.categoria, "18", 129.9))
                self.assertIn(f"^FD{material}^FS", zpl)

    def test_front_barcode_code_name_back_size_finish_price(self):
        s = ZplBuilder().build_ring(LabelData("131770", "ANEL TRANÇADO CRAVEJADO", "BANHADO PRATA", "15", 77.9))
        fields = [(int(x), int(y), data) for x, y, data in re.findall(
            r"\^FO(\d+),(\d+)[^\n]*?\^FD([^\^]*)\^FS", s)]
        # Faces invertidas: numeração, material e preço na primeira face.
        self.assertEqual([v for x,y,v in fields if x < 240], ["Nº 15", "BANHADO PRATA", "R$ 77,90"])
        self.assertEqual([v for x,y,v in fields if 240 <= x < 480], ["131770", "ANEL TRANÇADO CRAVEJADO"])
        self.assertNotIn("Aro", s)

    def test_single_line_hard_cut_even_mid_word(self):
        for name in ("A"*25, "B"*26, "W"*27, "ANEL REG MICRO ZIRCONIA FLOR NAVETE", "Ç"*120):
            with self.subTest(name=name):
                row = ZplBuilder().build_ring(LabelData("131390", name, "BANHADO PRATA", "", 99.9))
                self.assertEqual(re.findall(r"\^FD(.*?)\^FS", row),
                                 [">;131390", "131390", name[:26].rstrip(), "BANHADO PRATA", "R$ 99,90"])
                self.assertNotIn("...", row)
                self.assertEqual(row.count("^A0N,15,"), 1)
                self.assertNotIn("^FB", next(line for line in row.splitlines() if "^A0N,15," in line))

    def test_front_spacing_and_back_raised_four_dots(self):
        row = ZplBuilder().build_ring(LabelData("131770", "ANEL TRANÇADO CRAVEJADO", "BANHADO PRATA", "15", 77.9))
        # Faces invertidas: mesmas posições verticais; X +240 na face do código e
        # área útil 64..236 na primeira face (margem de colagem à esquerda).
        self.assertIn("^FO303,3\n^BY2\n^BCN,32,N,N,N\n^FD>;131770^FS", row)
        self.assertRegex(row, r"\^FO278,66\^A0N,15,15\^FDANEL TRANÇADO CRAVEJADO\^FS")
        self.assertIn("^FO278,42^FB186,1,0,C,0^A0N,18,18^FD131770^FS", row)
        self.assertTrue(row.endswith(
            "^FO64,3^FB172,1,0,C,0^A0N,23,23^FDNº 15^FS\n"
            "^FO64,31^FB172,1,0,C,0^A0N,17,17^FDBANHADO PRATA^FS\n"
            "^FO64,56^FB172,1,0,C,0^A0N,26,26^FDR$ 77,90^FS\n^XZ"))

    def test_front_lines_stay_separate_and_within_fold(self):
        for name in ("ANEL", "ANEL TRANÇADO CRAVEJADO", "ANEL REG MICRO ZIRCONIA FLOR NAVETE", "W" * 35):
            with self.subTest(name=name):
                row = ZplBuilder().build_ring(LabelData("131770", name, "BANHADO PRATA", "15", 77.9))
                front = row.split("^FO64,", 1)[0]  # faces invertidas: face do código vem antes no ZPL
                self.assertEqual(re.findall(r"\^FD(.*?)\^FS", front), [">;131770", "131770", name[:26]])
                positions = [int(y) for y in re.findall(r"\^FO\d+,(\d+)", front)]
                bar, code, desc = positions
                self.assertGreaterEqual(code - (bar + 32), 6)
                self.assertGreaterEqual(desc - (code + 18), 6)
                self.assertLessEqual(desc + 15, 81)
                x, width = map(int, re.search(r"\^FO(\d+),66\^A0N,15,(\d+)", front).groups())
                self.assertGreaterEqual(x, 38 + 240)
                self.assertGreater(width, 0)
                if name.startswith("W"):
                    self.assertLessEqual(x + 26 * width * 0.86, 236 + 240)

    def test_excel_newlines_and_decomposed_accents(self):
        row = ZplBuilder().build_ring(LabelData("131770", "ANEL\r\n TRANC\u0327ADO\tCRAVEJADO", "PRATA 925", "15", 77.9))
        self.assertIn("^FDANEL TRANÇADO CRAVEJADO^FS", row)
        self.assertNotIn("^A0N,15,", ZplBuilder().build_ring(LabelData("131770", "  ", "PRATA 925", "", None)))

    def test_variants_of_number_and_material(self):
        p = product(categoria_visual="  aco  inox – Dourado  ")
        self.assertEqual(ring_material(p), "AÇO INOX - DOURADO")
        for number in ("Aro 15", "Nº 15", "15", "15.0", "15,00"):
            row = ZplBuilder().build_ring(LabelData("001234", "Gota", "PRATA 925", number, 129.9))
            self.assertEqual(row.count("^FDNº 15^FS"), 1)

    def test_standard_material_does_not_override_label(self):
        p = product(category="BRINCO", categoria_visual="BANHADO OURO")
        label, = PrintQueueAdapter.labels_for_items([PrintItem(p)])
        self.assertEqual(label.categoria, "BRINCO")

    def test_standard_bytes_v120(self):
        labels = [LabelData("001234", "Argola", "BRINCO", "", 69.9),
                  LabelData("123456", "Ponto de luz", "COLAR", "45", 115.0),
                  LabelData("111222", "Coração", "PINGENTE", "", 55.5)]
        expected = [
            "1b054efce5b0f77ccce30db68bd054e445897c7588b25983fb21b294b575b503",
            "48e7d2f867ff750e42ae70ecb7acbcc43f435e0433d542b45aa064943ff2e9dc",
            "c75325ec6a91c8bc474d57e313e901e82ffa88d9ca263fc08d9ac448be1163ce",
        ]
        for count, digest in enumerate(expected, 1):
            zpl = ZplBuilder().build_row(labels[:count], 264, 792)
            self.assertEqual(hashlib.sha256(zpl.encode()).hexdigest(), digest)


class RollSelectionTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("Sem display Tk")
        self.addCleanup(self.root.destroy)
        self.tab = CatalogTab(self.root, Mock(), {})
        self.tab.printer_var.set("Teste")
        self.queue = self.tab.print_queue
        self.queue.add(product(categoria_visual="BANHADO PRATA"), 2)
        self.queue.add(product("888888", "BRINCO"), 4)
        self.queue.add(product("222222", "ALIANÇA", categoria_visual="BANHADO OURO"), 1)
        self.send = self.enterContext(patch.object(PrinterService, "print_raw"))
        self.log = self.enterContext(patch("ui.catalog_tab.log_print_job"))
        self.error = self.enterContext(patch("ui.catalog_tab.messagebox.showerror"))
        self.confirm = self.enterContext(patch("ui.catalog_tab.messagebox.askyesno", return_value=True))
        self.thread = self.enterContext(patch("ui.catalog_tab.threading.Thread"))

    def dispatch(self, choice):
        with patch("ui.catalog_tab._RollDialog") as dialog:
            dialog.return_value.result = choice
            self.tab._on_print_queue()
        if self.thread.called:
            args = self.thread.call_args.kwargs
            args["target"](*args["args"])
            self.root.update()
        return dialog

    def _load_131390(self):
        self.queue.clear()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "catalogo.xlsx"
            book = Workbook()
            sheet = book.active
            sheet.title = "IW"
            sheet.append(["CODIGO", "SUBCATEGORIA", "DESCRICAO", "QTD", "PRECO", "CATEGORIA"])
            # Preço fictício. A foto do incidente mostra os demais dados.
            sheet.append([131390, "ANEL REGULAVEL CRAVEJADO", "ANEL REG MICRO ZIRCONIA", 5, 79.9, "BANHADO PRATA"])
            book.save(path)
            settings = CatalogSettings(selected_sheets=["IW"], column_map={
                "codigo": "CODIGO", "categoria": "SUBCATEGORIA", "descricao": "DESCRICAO",
                "quantidade": "QTD", "preco": "PRECO",
            })
            item, = CatalogRepository(ExcelCatalogSource(path)).load(settings)
            self.tab.add_product_to_queue(item)
        self.assertEqual(self.queue.total_labels(), 5)

    def test_131390_five_single_column_jobs(self):
        self._load_131390()
        self.dispatch(True).assert_called_once_with(self.root, 0, 5)
        self.assertEqual(self.send.call_count, 5)
        for call in self.send.call_args_list:
            row = call.args[0]
            self.assertIn("^PW760\n^LL96", row)
            self.assertEqual(row.count("^BCN"), 1)
            self.assertEqual(row.count("^FD>;131390^FS"), 1)
            self.assertIn("^FDR$ 79,90^FS", row)
            self.assertNotIn("^PW792", row)
            self.assertTrue(all(int(x) < 480 for x in re.findall(r"\^FO(\d+),", row)))

    def test_131390_single_sample_subtracts_one(self):
        self._load_131390()
        self.dispatch("sample")
        self.send.assert_called_once()
        self.assertIn("^FD>;131390^FS", self.send.call_args.args[0])
        self.assertEqual(self.queue.total_labels(), 4)
        self.assertEqual(self.log.call_args.args[:2], (1, 1))

    def test_131390_cannot_send_as_standard(self):
        self._load_131390()
        self.dispatch(False)
        self.thread.assert_not_called()
        self.send.assert_not_called()
        self.assertEqual(self.queue.total_labels(), 5)

    def test_standard_only_always_requires_choice(self):
        self.queue.clear()
        self.queue.add(product("888888", "BRINCO"))
        self.dispatch(None).assert_called_once_with(self.root, 1, 0)
        self.thread.assert_not_called()
        self.send.assert_not_called()

    def test_sample_mixed_queue_keeps_other_items(self):
        self.dispatch("sample")
        self.send.assert_called_once()
        self.assertEqual(self.queue.total_labels(), 6)
        self.assertEqual(self.queue.find(product("888888")).quantity, 4)
        self.assertEqual(self.queue.find(product("222222")).quantity, 1)

    def test_print_rings_then_switch_back(self):
        self.dispatch(True).assert_called_once_with(self.root, 4, 3)
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self.log.call_args.args[:2], (2, 3))
        for call, code in zip(self.send.call_args_list, ["001234", "001234", "222222"]):
            self.assertIn("^PW760", call.args[0])
            self.assertIn("^FD>;" + code, call.args[0])
            self.assertNotIn("888888", call.args[0])
        self.assertEqual(self.queue.total_labels(), 4)
        self.send.reset_mock()
        self.dispatch(False).assert_called_once_with(self.root, 4, 0)
        self.assertEqual(self.send.call_count, 2)
        self.assertTrue(self.queue.is_empty())

    def test_standard_first_only_removes_standard_items(self):
        self.dispatch(False)
        self.assertEqual(self.send.call_count, 2)
        for call in self.send.call_args_list:
            self.assertIn("^PW792\n^LL120", call.args[0])
            self.assertIn("888888", call.args[0])
            self.assertNotIn("001234", call.args[0])
        self.assertEqual(self.queue.total_labels(), 3)
        self.dispatch(True).assert_called_once_with(self.root, 0, 3)

    def test_cancel_keeps_everything(self):
        self.dispatch(None)
        self.thread.assert_not_called()
        self.send.assert_not_called()
        self.assertEqual(self.queue.total_labels(), 7)

    def test_invalid_last_ring_blocks_entire_ring_batch(self):
        self.queue.add(product("12345", categoria_visual="PRATA 925"))
        self.dispatch(True)
        self.send.assert_not_called()
        self.error.assert_called_once()
        self.assertEqual(self.queue.total_labels(), 8)

    def test_missing_or_conflicting_material_blocks_first_send(self):
        for fields in ({}, {"categoria_visual": "OURO"}, {"categoria_visual": "PRATA 925",
                                                          "subcategoria_visual": "BANHADO PRATA"}):
            self.queue.clear()
            self.queue.add(product(categoria_visual="AÇO INOX - PRATA"))
            self.queue.add(product("888111", **fields))
            with patch("ui.catalog_tab.messagebox.showwarning") as warn:
                self.dispatch(True)
                warn.assert_called_once()
                self.assertIn("888111", warn.call_args.args[1])
            self.thread.assert_not_called()
            self.send.assert_not_called()
            self.assertEqual(self.queue.total_labels(), 2)

    def test_hardware_failure_keeps_both_groups(self):
        self.send.side_effect = RuntimeError("Falha")
        self.dispatch(True)
        self.assertEqual(self.queue.total_labels(), 7)
        self.assertFalse(self.tab._printing_in_progress)
        self.error.assert_called_once()

    def test_declining_removal_keeps_both_groups(self):
        self.confirm.side_effect = [True, False]
        self.dispatch(True)
        self.assertEqual(self.queue.total_labels(), 7)

    def test_changes_during_print_are_not_discarded(self):
        self.send.side_effect = lambda _: self.queue.increment(product())
        self.dispatch(True)
        self.assertEqual(self.queue.find(product()).quantity, 3)
        self.assertEqual(self.queue.total_labels(), 7)

    def test_real_dialog_buttons_and_cancel(self):
        def choose():
            dialog = next(w for w in self.root.winfo_children() if isinstance(w, _RollDialog))
            children = [w for frame in dialog.winfo_children() for w in frame.winfo_children()]
            children.extend(dialog.winfo_children())
            button = next(w for w in children if w.winfo_class() == "TButton" and w["text"].startswith(prefix))
            button.invoke()

        for prefix, result in (("Anel", True), ("Padrão", False), ("Imprimir 1", "sample"), ("Cancelar", None)):
            self.root.after(30, choose)
            self.assertEqual(_RollDialog(self.root, 4, 3).result, result)

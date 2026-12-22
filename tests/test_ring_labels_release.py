"""Regressões da v1.3.0: referências físicas, API Jueri, título e configurações."""
import tkinter as tk
import unittest
from typing import Any
from unittest.mock import Mock, patch

from app.api.product import Product
from core.label_data import LabelData
from core.print_item import PrintItem
from core.print_layout import BATCH_COLUMN_PITCH, BATCH_ROW_COLUMNS
from core.print_queue import PrintQueue
from core.print_queue_adapter import PrintQueueAdapter, is_ring, ring_material
from core.printer import PrinterService
from core.zpl_builder import ZplBuilder
from ui.catalog_tab import APP_TITLE, CatalogTab, _RollDialog

REFERENCE_131770 = (
    "^XA\n^CI28\n^PW760\n^LL96\n^FO63,3\n^BY2\n^BCN,32,N,N,N\n^FD>;131770^FS\n"
    "^FO38,42^FB186,1,0,C,0^A0N,18,18^FD131770^FS\n"
    "^FO38,66^A0N,15,15^FDANEL TRANÇADO CRAVEJADO^FS\n"
    "^FO256,3^FB208,1,0,C,0^A0N,23,23^FDNº 15^FS\n"
    "^FO256,31^FB208,1,0,C,0^A0N,17,17^FDBANHADO PRATA^FS\n"
    "^FO256,56^FB208,1,0,C,0^A0N,26,26^FDR$ 77,90^FS\n^XZ"
)
REFERENCE_131390 = (
    "^XA\n^CI28\n^PW760\n^LL96\n^FO63,3\n^BY2\n^BCN,32,N,N,N\n^FD>;131390^FS\n"
    "^FO38,42^FB186,1,0,C,0^A0N,18,18^FD131390^FS\n"
    "^FO38,66^A0N,15,14^FDANEL REG MICRO ZIRCONIA FL^FS\n"
    "^FO256,31^FB208,1,0,C,0^A0N,17,17^FDBANHADO PRATA^FS\n"
    "^FO256,56^FB208,1,0,C,0^A0N,26,26^FDR$ 99,90^FS\n^XZ"
)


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

    def test_api_ring_without_material_keeps_queue_and_names_code(self):
        self.tab.add_product_to_queue(api_product("171008", "ANEL"))
        self.tab.add_product_to_queue(api_product("171007", "BANHADO PRATA"))
        self.dispatch(True)
        self.send.assert_not_called()
        self.assertIn("171008", self.warn.call_args.args[1])
        self.assertEqual(self.tab.print_queue.total_labels(), 4)
        self.dispatch(False)
        self.assertEqual(self.send.call_count, 1)
        self.assertNotIn("171008", self.send.call_args.args[0])
        self.assertEqual(self.tab.print_queue.total_labels(), 2)

    def test_printing_both_rolls_does_not_change_configuration(self):
        snapshot = {key: value for key, value in self.config.items()}
        self.tab.add_product_to_queue(api_product("171007", "BANHADO PRATA"))
        ring = api_product("171010", "ANEL")
        ring.attributes["categoria_visual"] = "BANHADO OURO"
        self.tab.add_product_to_queue(ring)
        self.dispatch(True)
        self.dispatch(False)
        self.assertTrue(self.tab.print_queue.is_empty())
        self.assertEqual(self.config, snapshot)
        self.assertEqual(self.manager.saved, [])


class RollDialogTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("Sem display Tk")
        self.addCleanup(self.root.destroy)

    def open_and_read(self, standard: int, rings: int) -> tuple[str, list[str]]:
        seen: dict[str, Any] = {}

        def inspect():
            dialog = next(w for w in self.root.winfo_children() if isinstance(w, _RollDialog))
            widgets = [w for frame in dialog.winfo_children() for w in frame.winfo_children()]
            widgets.extend(dialog.winfo_children())
            seen["title"] = dialog.title()
            seen["buttons"] = [w["text"] for w in widgets if w.winfo_class() == "TButton"]
            dialog.cancel()

        self.root.after(30, inspect)
        self.assertIsNone(_RollDialog(self.root, standard, rings).result)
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

    def test_counts_per_roll_are_shown(self):
        _, buttons = self.open_and_read(4, 3)
        self.assertIn("Padrão · 30 × 15 mm · 3 colunas    •    4 etiquetas", buttons)
        self.assertIn("Anel · 95 × 12 mm · 1 coluna    •    3 etiquetas", buttons)
        self.assertIn("Cancelar", buttons)


if __name__ == "__main__":
    unittest.main()

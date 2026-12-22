"""Consolidação determinística do mesmo código vindo do Excel e do Jueri."""
import itertools
import unittest
from unittest.mock import Mock

from app.api.product import Product
from core.catalog_product import CatalogProduct
from core.catalog_repository import CatalogRepository
from core.label_classification import LabelKind, is_ring, label_kind, ring_material
from core.print_queue import PrintQueue
from core.queue_consolidation import apply_addition, find_conflicts, plan_addition

COLUMN_MAP = {"codigo": "CODIGO", "descricao": "DESCRICAO", "preco": "PRECO", "categoria": "SUBCATEGORIA",
              "numeracao": "NUMERO", "quantidade": "QTD"}


class Categories:
    def __init__(self, name):
        self.name = name

    def nome_categoria(self, _):
        return self.name


def jueri(category, quantity=1, code="131770", description="ANEL TRANÇADO CRAVEJADO", price=77.9, number="15"):
    raw = {"id": 1, "descricao": description, "codigo_barras": code, "fk_categoria_id": 9,
           "numero_peca": number, "quantidade": quantity,
           "tipo_preco": [{"id": 1, "nome": "Varejo", "pivot": {"preco": price}}]}
    return Product.from_api(raw).to_catalog_product(Categories(category))


def excel(quantity=1, code="131770", description="ANEL TRANÇADO CRAVEJADO", price=77.9, number="15",
          subcategory="ANEL", category="BANHADO PRATA"):
    row = {"CODIGO": code, "DESCRICAO": description, "PRECO": price, "SUBCATEGORIA": subcategory,
           "CATEGORIA": category, "NUMERO": number, "QTD": quantity}
    return CatalogRepository(Mock())._to_product(row, COLUMN_MAP)


def include(queue, product):
    plan = plan_addition(queue, product, product.attributes.get("default_quantity"))
    return plan, apply_addition(queue, plan)


def queue_state(queue):
    return [(i.product.codigo, i.product.attributes["origem"], i.product.categoria, i.quantity,
             label_kind(i.product)) for i in queue]


class ArchitectScenarioTests(unittest.TestCase):
    """Cenários A-D: o resultado não depende da ordem de inclusão."""

    SCENARIOS = {
        "A": lambda: [jueri("ANEL"), excel()],
        "B": lambda: [excel(), jueri("ANEL")],
        "C": lambda: [jueri("BANHADO PRATA"), excel()],
        "D": lambda: [excel(), jueri("BANHADO PRATA")],
    }

    def test_all_four_scenarios_resolve_to_excel_ring(self):
        for name, build in self.SCENARIOS.items():
            with self.subTest(scenario=name):
                queue = PrintQueue()
                for product in build():
                    plan, _ = include(queue, product)
                    self.assertEqual(plan.conflicts, ())
                self.assertEqual(queue_state(queue), [("131770", "excel", "ANEL", 2, LabelKind.RING)])
                self.assertEqual(ring_material(queue.items()[0].product), "BANHADO PRATA")

    def test_order_independence_for_every_pair_and_quantities(self):
        jueri_sources = [lambda q: jueri("ANEL", q), lambda q: jueri("BANHADO PRATA", q), lambda q: jueri("ANÉIS", q)]
        excel_sources = [lambda q: excel(q), lambda q: excel(q, subcategory="ALIANÇAS", category="BANHADO OURO")]
        pairs = list(itertools.product(jueri_sources, excel_sources))
        for (left, right), (q1, q2) in itertools.product(pairs, [(1, 1), (3, 2), (1, 7)]):
            forward, backward = PrintQueue(), PrintQueue()
            include(forward, left(q1))
            include(forward, right(q2))
            include(backward, right(q2))
            include(backward, left(q1))
            self.assertEqual(queue_state(forward), queue_state(backward))
            self.assertEqual(forward.total_labels(), q1 + q2)
            self.assertEqual(forward.count(), 1)

    def test_quantities_are_summed_across_origins(self):
        queue = PrintQueue()
        include(queue, jueri("ANEL", quantity=3))
        include(queue, excel(quantity=2))
        self.assertEqual(queue.total_labels(), 5)
        include(queue, jueri("ANEL", quantity=4))
        self.assertEqual(queue_state(queue), [("131770", "excel", "ANEL", 9, LabelKind.RING)])

    def test_position_in_queue_is_preserved(self):
        queue = PrintQueue()
        include(queue, excel(code="111111", subcategory="BRINCO", category="BANHADO OURO"))
        include(queue, jueri("ANEL"))
        include(queue, excel(code="222222", subcategory="COLAR", category="BANHADO OURO"))
        include(queue, excel())
        self.assertEqual([i.product.codigo for i in queue], ["111111", "131770", "222222"])


class ConflictTests(unittest.TestCase):
    def assert_conflict(self, first, second, field, excel_value, jueri_value):
        for order in ((first, second), (second, first)):
            queue = PrintQueue()
            include(queue, order[0])
            before = queue_state(queue)
            plan = plan_addition(queue, order[1], 1)
            self.assertEqual([(c.field, c.excel, c.jueri) for c in plan.conflicts], [(field, excel_value, jueri_value)])
            self.assertEqual(queue_state(queue), before, "o plano não pode alterar a fila")

    def test_price_divergence(self):
        self.assert_conflict(excel(price=77.9), jueri("ANEL", price=79.9), "Preço", "R$ 77,90", "R$ 79,90")

    def test_size_divergence(self):
        self.assert_conflict(excel(number="15"), jueri("ANEL", number="16"), "Numeração", "15", "16")

    def test_size_missing_in_one_origin_is_a_divergence(self):
        self.assert_conflict(excel(number="15"), jueri("ANEL", number=None), "Numeração", "15", "")

    def test_description_divergence(self):
        self.assert_conflict(excel(), jueri("ANEL", description="ANEL TRANÇADO"), "Descrição",
                             "ANEL TRANÇADO CRAVEJADO", "ANEL TRANÇADO")

    def test_material_divergence(self):
        self.assert_conflict(excel(), jueri("BANHADO OURO"), "Material", "BANHADO PRATA", "BANHADO OURO")

    def test_conventional_category_divergence(self):
        self.assert_conflict(excel(code="300001", subcategory="BRINCO", category="BANHADO OURO"),
                             jueri("BRINCOS", code="300001"), "Categoria", "BRINCO", "BRINCOS")

    def test_equivalent_size_formats_are_not_conflicts(self):
        self.assertEqual(find_conflicts(excel(number="15"), jueri("ANEL", number="15.0")), ())

    def test_cancel_leaves_queue_untouched(self):
        queue = PrintQueue()
        include(queue, jueri("ANEL", quantity=2))
        before = queue_state(queue)
        plan = plan_addition(queue, excel(price=99.9), 3)
        self.assertTrue(plan.conflicts)
        self.assertEqual(queue_state(queue), before)

    def test_operator_choice_is_applied_and_quantities_summed(self):
        for chosen_origin in ("excel", "jueri"):
            queue = PrintQueue()
            include(queue, jueri("ANEL", quantity=2, price=79.9))
            plan = plan_addition(queue, excel(price=77.9), 3)
            chosen = plan.excel if chosen_origin == "excel" else plan.jueri
            apply_addition(queue, plan, chosen)
            item, = queue.items()
            self.assertEqual(item.product.attributes["origem"], chosen_origin)
            self.assertEqual(item.quantity, 5)


class SameOriginTests(unittest.TestCase):
    def test_same_origin_keeps_v120_behaviour(self):
        for first, second in ((excel(price=10.0), excel(price=20.0)), (jueri("ANEL", price=10.0), jueri("X", price=20.0))):
            queue, legacy = PrintQueue(), PrintQueue()
            for product in (first, second):
                include(queue, product)
                legacy.add_or_increment(product, quantity=product.attributes.get("default_quantity"))
            self.assertIs(queue.items()[0].product, legacy.items()[0].product)
            self.assertEqual(queue.total_labels(), legacy.total_labels())

    def test_products_without_origin_use_v120_behaviour(self):
        queue = PrintQueue()
        first = CatalogProduct("500", "Peça", 1.0, "BRINCO", "", "Loja", {})
        include(queue, first)
        plan, _ = include(queue, jueri("ANEL", code="500"))
        self.assertFalse(plan.crosses_origins)
        self.assertIs(queue.items()[0].product, first)
        self.assertEqual(queue.total_labels(), 2)


class ClassificationTests(unittest.TestCase):
    def test_plural_classifications(self):
        for value in ("ANÉIS", "ANEIS", "anéis", "ALIANÇAS", "ALIANCAS", "Alianças", "ANÉIS REGULÁVEIS",
                      "ALIANÇAS - LISAS", "aneis/prata"):
            with self.subTest(value=value):
                self.assertTrue(is_ring(CatalogProduct("1", "x", 1.0, value, "", "", {})))

    def test_plural_lookalikes_and_description_only(self):
        for value in ("ANEISX", "ALIANCASSO", "PORTA ANÉIS", "KIT ALIANÇAS", "BRINCO"):
            with self.subTest(value=value):
                product = CatalogProduct("1", "ANÉIS ALIANÇAS", 1.0, value, "", "", {})
                self.assertFalse(is_ring(product))

    def test_kinds(self):
        self.assertIs(label_kind(jueri("ANEL")), LabelKind.RING_WITHOUT_MATERIAL)
        self.assertIs(label_kind(jueri("ANÉIS")), LabelKind.RING_WITHOUT_MATERIAL)
        self.assertIs(label_kind(jueri("BANHADO PRATA")), LabelKind.STANDARD)
        self.assertIs(label_kind(excel()), LabelKind.RING)
        self.assertIs(label_kind(excel(category="")), LabelKind.RING, "Excel incompleto segue no lote de anéis (bloqueado)")
        self.assertIs(label_kind(excel(subcategory="BRINCO")), LabelKind.STANDARD)


if __name__ == "__main__":
    unittest.main()

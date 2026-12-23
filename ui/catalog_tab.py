"""Aba "Catálogo Integrado".

Configuração da fonte de dados (arquivo, abas, mapeamento de colunas),
teste de configuração, tabela do catálogo (carregado em memória via
CatalogRepository) e a Fila de Impressão (PrintQueue), incluindo o disparo
da impressão reaproveitando o motor existente (ZplBuilder/PrinterService).

Esta classe é apenas apresentação: lê controles da interface, chama
métodos de CatalogService/PrintQueue e atualiza tabela/cartões/contadores
— nenhuma pesquisa, filtro, ordenação ou regra de negócio do catálogo é
feita aqui. Toda essa lógica vive em core/catalog_service.py.

Fluxo: DataSource -> Repository -> CatalogService -> CatalogTab (interface)
-> PrintQueue -> PrintQueueAdapter -> ZplBuilder -> PrinterService.
"""

from __future__ import annotations

import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any

from core.catalog_excel_source import ExcelCatalogSource
from core.catalog_product import CatalogProduct
from core.catalog_repository import CatalogRepository
from core.catalog_service import CATEGORY_ALL, SUPPLIER_ALL, CatalogService
from core.catalog_settings import (
    CATALOG_FIELD_LABELS,
    CATALOG_FIELDS,
    CATALOG_MAPPING_FIELDS,
    CATALOG_OPTIONAL_FIELDS,
    CatalogSettings,
)
from core.catalog_validator import CatalogConfigurationValidator, ValidationReport
from core.config import ConfigManager
from core.label_data import LabelData
from core.print_item import PrintItem, normalize_quantity
from core.print_layout import BATCH_COLUMN_PITCH, BATCH_ROW_COLUMNS
from core.print_log import log_print_job
from core.print_queue import PrintQueue
from core.label_classification import (
    ORIGIN_JUERI,
    LabelKind,
    has_unknown_classification,
    is_pending_ring,
    is_ring,
    label_kind,
    pending_ring_source,
    ring_material,
)
from core.print_queue_adapter import PrintQueueAdapter
from core.printer import PrinterService
from core.queue_consolidation import (
    InclusionResult,
    QueueAddition,
    apply_addition,
    inclusion_result,
    plan_addition,
)
from core.queue_feedback import describe_inclusions
from core.table_state import apply_column_widths, get_column_widths
from core.zpl_builder import ZplBuilder
from ui.toast import Toast
from ui.treeview_selection import enable_drag_selection
from ui.design_system import BORDER, PRIMARY, SELECTION, SURFACE, TEXT, MUTED_TEXT

APP_TITLE = "Santa Rubi Label Studio"

MAIN_PANEL_MIN_WIDTH = 540
QUEUE_PANEL_MIN_WIDTH = 280
CONFIGURATION_PANEL_MIN_HEIGHT = 260
CONFIGURATION_COLLAPSED_MIN_HEIGHT = 150
PRODUCTS_PANEL_MIN_HEIGHT = 220


_PENDING_FROM_JUERI = (
    "Anéis do Jueri: a etiqueta especial de anel só é gerada pela planilha Excel.",
    "Anéis do Jueri no modelo Padrão",
)
# Grupo pendente que não foi (só) identificado pelo Jueri.
_PENDING_NEUTRAL = (
    "Classificação pendente: a etiqueta especial de anel só é gerada pela planilha Excel, com tipo e material.",
    "Classificação pendente no modelo Padrão",
)


class _RollDialog(simpledialog.Dialog):
    """Só um lote por vez. Fechar a janela ou pressionar Esc cancela o envio."""

    def __init__(
        self, parent: tk.Misc, standard: int, rings: int, pending: int = 0,
        pending_texts: tuple[str, str] = _PENDING_FROM_JUERI,
    ) -> None:
        self.counts = {False: standard, True: rings}
        self.pending = pending
        self.pending_texts = pending_texts
        super().__init__(parent, title=f"{APP_TITLE} · Escolher etiqueta")

    def body(self, master: tk.Frame) -> None:
        self.configure(background=SURFACE)
        master.configure(background=SURFACE)
        ttk.Label(master, text="Qual rolo está na impressora?", style="AboutTitle.TLabel").pack(
            anchor="w", padx=12, pady=(12, 4)
        )
        ttk.Label(master, text="Confira o rolo instalado. Clique para imprimir ou cancele.",
                  style="Subtitle.TLabel").pack(anchor="w", padx=12, pady=(0, 8))
        if self.counts[True] > 1:
            ttk.Button(master, style="Primary.TButton", text="Imprimir 1 anel de teste · 95 × 12 mm",
                       command=lambda: self._choose("sample")).pack(fill="x", padx=12, pady=4)
            ttk.Label(master, style="Subtitle.TLabel",
                      text="O teste usa a primeira peça do grupo de anéis.").pack(anchor="w", padx=12, pady=(0, 8))
        for ring, name in ((False, "Padrão · 30 × 15 mm · 3 colunas"), (True, "Anel · 95 × 12 mm · 1 coluna")):
            count = self.counts[ring]
            if count:
                quantity = "1 etiqueta" if count == 1 else f"{count} etiquetas"
                ttk.Button(master, style="Primary.TButton", text=f"{name}    •    {quantity}",
                           command=lambda choice=ring: self._choose(choice)).pack(fill="x", padx=12, pady=4)
        if self.pending:
            quantity = "1 etiqueta" if self.pending == 1 else f"{self.pending} etiquetas"
            notice, button = self.pending_texts
            ttk.Label(master, style="Subtitle.TLabel", text=notice).pack(anchor="w", padx=12, pady=(8, 2))
            ttk.Button(master, style="App.TButton",
                       text=f"{button} · 30 × 15 mm    •    {quantity}",
                       command=lambda: self._choose("pending")).pack(fill="x", padx=12, pady=4)

    def buttonbox(self) -> None:
        ttk.Button(self, text="Cancelar", style="App.TButton", command=self.cancel).pack(pady=(0, 12))
        self.bind("<Escape>", self.cancel)

    def _choose(self, choice: bool | str) -> None:
        self.result = choice
        self.cancel()


class _ConflictDialog(simpledialog.Dialog):
    """Mesmo código pelo Excel e pelo Jueri com dados diferentes. Esc cancela a inclusão."""

    def __init__(self, parent: tk.Misc, plan: QueueAddition) -> None:
        self.plan = plan
        super().__init__(parent, title=f"{APP_TITLE} · Conferir inclusão")

    def body(self, master: tk.Frame) -> None:
        self.configure(background=SURFACE)
        master.configure(background=SURFACE)
        ttk.Label(master, text=f"Código {self.plan.product.codigo} já está na fila por outra origem",
                  style="AboutTitle.TLabel").grid(row=0, column=0, columnspan=3, sticky="w", padx=12, pady=(12, 4))
        ttk.Label(master, style="Subtitle.TLabel",
                  text="Os dados abaixo diferem. Escolha qual cadastro usar ou cancele a inclusão.").grid(
            row=1, column=0, columnspan=3, sticky="w", padx=12, pady=(0, 8))
        for column, header in enumerate(("Campo", "Planilha Excel", "Jueri")):
            ttk.Label(master, text=header, style="Subtitle.TLabel").grid(row=2, column=column, sticky="w", padx=12)
        for row, conflict in enumerate(self.plan.conflicts, start=3):
            for column, value in enumerate((conflict.field, conflict.excel or "—", conflict.jueri or "—")):
                ttk.Label(master, text=value, wraplength=220).grid(row=row, column=column, sticky="w", padx=12, pady=2)

    def buttonbox(self) -> None:
        box = ttk.Frame(self)
        box.pack(fill="x", padx=12, pady=12)
        ttk.Button(box, text="Usar dados da planilha Excel", style="Primary.TButton",
                   command=lambda: self._choose(self.plan.excel)).pack(side="left", padx=(0, 6))
        ttk.Button(box, text="Usar dados do Jueri", style="App.TButton",
                   command=lambda: self._choose(self.plan.jueri)).pack(side="left", padx=6)
        ttk.Button(box, text="Cancelar inclusão", style="App.TButton", command=self.cancel).pack(side="right")
        self.bind("<Escape>", self.cancel)

    def _choose(self, product: CatalogProduct) -> None:
        self.result = product
        self.cancel()


class CatalogTab:
    """Constrói e gerencia a aba do Catálogo Integrado (configuração + navegação)."""

    def __init__(
        self,
        parent: tk.Widget,
        config_manager: ConfigManager,
        config: dict[str, Any],
        queue_parent: tk.Widget | None = None,
    ):
        self.config_manager = config_manager
        self.config = config
        self.settings = CatalogSettings.from_config(config)
        # O mapeamento é configuração eventual: instalações já configuradas
        # sempre começam recolhidas. Em uma instalação incompleta ele fica
        # aberto para não esconder os controles necessários à correção.
        self.settings.configuration_expanded = not bool(
            self.settings.file_path
            and self.settings.selected_sheets
            and all(self.settings.column_map.get(field) for field in CATALOG_FIELDS)
        )

        self.repository: CatalogRepository | None = None
        self.service: CatalogService | None = None

        self.file_path_var = tk.StringVar(value=self.settings.file_path)
        self.sheet_vars: dict[str, tk.BooleanVar] = {}
        self.column_vars: dict[str, tk.StringVar] = {
            internal_field: tk.StringVar(value=self.settings.column_map.get(internal_field, ""))
            for internal_field in CATALOG_MAPPING_FIELDS
        }

        self.catalog_search_var = tk.StringVar()
        self.supplier_var = tk.StringVar(value=SUPPLIER_ALL)
        self.category_filter_var = tk.StringVar(value=CATEGORY_ALL)
        self.catalog_summary_var = tk.StringVar(value="Total: 0 | Exibindo: 0")
        self.last_reload_var = tk.StringVar(value=self._format_last_reload(self.settings.last_reload))
        self.catalog_filtered_products: list[CatalogProduct] = []

        self._sort_field: str | None = None
        self._sort_reverse = False

        self.print_queue = PrintQueue()
        self._selected_queue_codigo: str | None = None
        self._selected_queue_codigos: set[str] = set()
        self._printing_in_progress = False
        self._choosing_roll = False
        # Widgets de cada cartão da fila, por código — permite atualizar só
        # a quantidade do item alterado (+/- ou edição direta) sem
        # reconstruir a lista inteira, preservando scroll/seleção/foco.
        self._queue_card_widgets: dict[str, dict[str, tk.Widget]] = {}
        self._tk_root = parent.winfo_toplevel()
        self.printer_var = tk.StringVar(value=self.config.get("last_printer", ""))
        self._pending_horizontal_sash: int | None = None
        self._pending_vertical_sash: int | None = None
        self._pane_positions_restored = False
        self._queue_is_global_lateral = queue_parent is not None

        self._build_widgets(parent, queue_parent)
        self._load_printer_list()

        if self.settings.file_path:
            self._load_sheets(default_all_checked=False)

        if self._has_complete_settings():
            self._try_initial_load()

        self._refresh_queue_view()

    def _build_widgets(self, parent: tk.Widget, queue_parent: tk.Widget | None = None) -> None:
        container = ttk.Frame(parent, padding=12)
        container.pack(fill="both", expand=True)
        self.horizontal_paned: ttk.Panedwindow | None
        if queue_parent is None:
            self.horizontal_paned = ttk.Panedwindow(container, orient="horizontal")
            self.horizontal_paned.pack(fill="both", expand=True)
            left_frame = ttk.Frame(self.horizontal_paned)
            queue_frame = ttk.Frame(self.horizontal_paned)
            self.horizontal_paned.add(left_frame, weight=1)
            self.horizontal_paned.add(queue_frame, weight=0)
        else:
            self.horizontal_paned = None
            left_frame = container
            queue_frame = queue_parent

        self.vertical_paned = ttk.Panedwindow(left_frame, orient="vertical")
        self.vertical_paned.pack(fill="both", expand=True)
        configuration_area = ttk.Frame(self.vertical_paned)
        products_area = ttk.Frame(self.vertical_paned)
        self.vertical_paned.add(configuration_area, weight=0)
        self.vertical_paned.add(products_area, weight=1)
        configuration_area.grid_columnconfigure(0, weight=1)
        configuration_area.grid_rowconfigure(1, weight=1)
        products_area.grid_columnconfigure(0, weight=1)

        # --- Barra superior compacta: toggle do painel + ações + última atualização ---
        top_bar = ttk.Frame(configuration_area)
        top_bar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        top_bar.grid_columnconfigure(3, weight=1)

        self.toggle_config_button = ttk.Button(
            top_bar, text="Ocultar mapeamento de colunas", command=self._on_toggle_configuration
        )
        self.toggle_config_button.grid(row=0, column=0, padx=(0, 6))
        ttk.Button(
            top_bar, text="Recarregar Catálogo", style="Primary.TButton", command=self._on_reload_catalog
        ).grid(row=0, column=1, padx=(0, 6))
        ttk.Button(top_bar, text="Testar Configuração", command=self._on_test_configuration).grid(
            row=0, column=2, padx=(0, 12)
        )
        ttk.Label(top_bar, textvariable=self.last_reload_var, style="Subtitle.TLabel").grid(
            row=0, column=3, sticky="e"
        )

        # --- Painel de configuração — recolhível (arquivo, abas, mapeamento,
        # resultado do teste). Ocultá-lo libera espaço para a tabela crescer. ---
        self.config_scroll_area = ttk.Frame(configuration_area)
        self.config_scroll_area.grid(row=1, column=0, sticky="nsew", pady=(0, 6))
        self.config_scroll_area.grid_columnconfigure(0, weight=1)
        self.config_scroll_area.grid_rowconfigure(0, weight=1)
        self.config_canvas = tk.Canvas(self.config_scroll_area, highlightthickness=0, bg=SURFACE)
        self.config_canvas.grid(row=0, column=0, sticky="nsew")
        config_scrollbar = ttk.Scrollbar(
            self.config_scroll_area, orient="vertical", command=self.config_canvas.yview
        )
        config_scrollbar.grid(row=0, column=1, sticky="ns")
        self.config_canvas.configure(yscrollcommand=config_scrollbar.set)

        self.config_panel = ttk.Frame(self.config_canvas)
        self._config_canvas_window = self.config_canvas.create_window(
            (0, 0), window=self.config_panel, anchor="nw"
        )
        self.config_panel.bind(
            "<Configure>",
            lambda _event: self.config_canvas.configure(scrollregion=self.config_canvas.bbox("all")),
        )
        self.config_canvas.bind(
            "<Configure>",
            lambda event: self.config_canvas.itemconfigure(self._config_canvas_window, width=event.width),
        )
        self.config_panel.grid_columnconfigure(0, weight=1)

        file_row = ttk.Frame(self.config_panel)
        file_row.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        file_row.grid_columnconfigure(1, weight=1)
        ttk.Label(file_row, text="Arquivo:").grid(row=0, column=0, sticky="w", padx=(0, 6))
        ttk.Entry(file_row, textvariable=self.file_path_var, state="readonly").grid(
            row=0, column=1, sticky="ew", padx=(0, 8)
        )
        ttk.Button(file_row, text="Selecionar Arquivo", command=self._on_select_file).grid(row=0, column=2)

        config_row = ttk.Frame(self.config_panel)
        config_row.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        config_row.grid_columnconfigure(0, weight=1)

        sheets_frame = ttk.LabelFrame(config_row, text="Abas", padding=8)
        sheets_frame.grid(row=0, column=0, sticky="ew")
        self.sheets_container = ttk.Frame(sheets_frame)
        self.sheets_container.pack(fill="x")
        self.sheets_placeholder = ttk.Label(
            self.sheets_container, text="Selecione um arquivo para listar as abas.", style="Subtitle.TLabel"
        )
        self.sheets_placeholder.pack(anchor="w")

        self.mapping_details = ttk.Frame(config_row)
        self.mapping_details.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        self.mapping_details.grid_columnconfigure(0, weight=1)

        mapping_frame = ttk.LabelFrame(self.mapping_details, text="Mapeamento de colunas", padding=8)
        mapping_frame.grid(row=0, column=0, sticky="ew")
        mapping_frame.grid_columnconfigure(1, weight=1)
        self.column_comboboxes: dict[str, ttk.Combobox] = {}
        for row, internal_field in enumerate(CATALOG_MAPPING_FIELDS):
            ttk.Label(mapping_frame, text=CATALOG_FIELD_LABELS[internal_field]).grid(
                row=row, column=0, sticky="w", padx=(0, 8), pady=2
            )
            combobox = ttk.Combobox(
                mapping_frame,
                textvariable=self.column_vars[internal_field],
                state="readonly",
                style="CatalogConfig.TCombobox",
            )
            combobox.grid(row=row, column=1, sticky="ew", pady=2)
            combobox.bind("<<ComboboxSelected>>", self._on_column_mapping_selected)
            self.column_comboboxes[internal_field] = combobox

        report_frame = ttk.LabelFrame(self.mapping_details, text="Resultado do teste", padding=8)
        report_frame.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        self.report_text = tk.Text(report_frame, height=4, wrap="word", state="disabled")
        self.report_text.pack(fill="both", expand=True)

        # --- Linha intermediária: filtros (fornecedor, categoria, pesquisa) ---
        filters_row = ttk.Frame(products_area)
        filters_row.grid(row=2, column=0, sticky="ew", pady=(0, 6))
        filters_row.grid_columnconfigure(0, weight=0, minsize=160)
        filters_row.grid_columnconfigure(1, weight=0, minsize=160)
        filters_row.grid_columnconfigure(2, weight=1)

        ttk.Label(filters_row, text="Fornecedor").grid(row=0, column=0, sticky="w", pady=(0, 2))
        self.supplier_combobox = ttk.Combobox(
            filters_row, textvariable=self.supplier_var, values=[SUPPLIER_ALL], state="readonly"
        )
        self.supplier_combobox.grid(row=1, column=0, sticky="ew", padx=(0, 8))
        self.supplier_combobox.bind("<<ComboboxSelected>>", self._on_supplier_filter_change)

        ttk.Label(filters_row, text="Categoria").grid(row=0, column=1, sticky="w", pady=(0, 2))
        self.category_combobox = ttk.Combobox(
            filters_row, textvariable=self.category_filter_var, values=[CATEGORY_ALL], state="readonly"
        )
        self.category_combobox.grid(row=1, column=1, sticky="ew", padx=(0, 8))
        self.category_combobox.bind("<<ComboboxSelected>>", self._on_category_filter_change)

        ttk.Label(filters_row, text="Pesquisar produto").grid(row=0, column=2, sticky="w", pady=(0, 2))
        self.catalog_search_entry = ttk.Entry(filters_row, textvariable=self.catalog_search_var)
        self.catalog_search_entry.grid(row=1, column=2, sticky="ew")
        self.catalog_search_var.trace_add("write", lambda *_: self._on_catalog_search_change())

        # --- Tabela — ocupa praticamente toda a largura e altura restantes ---
        table_frame = ttk.Frame(products_area)
        table_frame.grid(row=3, column=0, sticky="nsew")
        products_area.grid_rowconfigure(3, weight=1)
        table_frame.grid_columnconfigure(0, weight=1)
        table_frame.grid_rowconfigure(0, weight=1)

        self.catalog_tree = ttk.Treeview(
            table_frame,
            columns=(
                "codigo",
                "descricao",
                "preco",
                "numeracao",
                "subcategoria",
                "categoria",
                "estoque",
                "fornecedor",
                "quantidade",
            ),
            show="headings",
            # Seleção padrão do Treeview: clique único, Ctrl (múltipla) e
            # Shift (contínua) — necessário para "Adicionar à Fila" operar
            # sobre vários produtos de uma vez.
            selectmode="extended",
        )
        self.catalog_tree.grid(row=0, column=0, sticky="nsew")
        vertical_scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.catalog_tree.yview)
        horizontal_scroll = ttk.Scrollbar(table_frame, orient="horizontal", command=self.catalog_tree.xview)
        self.catalog_tree.configure(yscrollcommand=vertical_scroll.set, xscrollcommand=horizontal_scroll.set)
        vertical_scroll.grid(row=0, column=1, sticky="ns")
        horizontal_scroll.grid(row=1, column=0, sticky="ew")

        # Atalho Ctrl+A: seleciona todos os produtos exibidos na tabela
        # principal (mesmo padrão já usado na aba "Impressão").
        self.catalog_tree.bind("<Control-a>", self._on_select_all_products_shortcut)
        self.catalog_tree.bind("<Control-A>", self._on_select_all_products_shortcut)

        # Seleção contínua por clique+arraste (mantém Ctrl/Shift-clique
        # nativos) — mesmo componente usado pela pesquisa Jueri.
        enable_drag_selection(self.catalog_tree)

        # Todas as colunas são clicáveis para ordenar — cada uma só aciona
        # service.sort_by(campo); adicionar um novo critério não exige
        # tocar em nada aqui além de registrar o campo no
        # SORT_KEY_FUNCTIONS do CatalogService.
        self.catalog_tree.heading("codigo", text="Código", command=lambda: self._on_sort_column("codigo"))
        self.catalog_tree.heading("descricao", text="Descrição", command=lambda: self._on_sort_column("descricao"))
        self.catalog_tree.heading("preco", text="Preço", command=lambda: self._on_sort_column("preco"))
        self.catalog_tree.heading("numeracao", text="Numeração", command=lambda: self._on_sort_column("numeracao"))
        self.catalog_tree.heading("subcategoria", text="Subcategoria")
        self.catalog_tree.heading("categoria", text="Categoria")
        self.catalog_tree.heading("estoque", text="Estoque")
        self.catalog_tree.heading("fornecedor", text="Fornecedor", command=lambda: self._on_sort_column("fornecedor"))
        self.catalog_tree.heading(
            "quantidade", text="Qtd. etiquetas", command=lambda: self._on_sort_column("quantidade")
        )

        if self._queue_is_global_lateral:
            self.catalog_tree.column("codigo", anchor="center", width=65, minwidth=60, stretch=False)
            self.catalog_tree.column("descricao", anchor="w", width=190, minwidth=130, stretch=True)
            self.catalog_tree.column("preco", anchor="e", width=75, minwidth=70, stretch=False)
            self.catalog_tree.column("numeracao", anchor="center", width=70, minwidth=65, stretch=False)
            self.catalog_tree.column("subcategoria", anchor="w", width=130, minwidth=90, stretch=False)
            self.catalog_tree.column("categoria", anchor="w", width=110, minwidth=80, stretch=False)
            self.catalog_tree.column("estoque", anchor="center", width=70, minwidth=60, stretch=False)
            self.catalog_tree.column("fornecedor", anchor="w", width=85, minwidth=65, stretch=False)
            self.catalog_tree.column("quantidade", anchor="center", width=95, minwidth=85, stretch=False)
        else:
            self.catalog_tree.column("codigo", anchor="center", width=80, minwidth=70, stretch=False)
            self.catalog_tree.column("descricao", anchor="w", width=280, minwidth=180, stretch=True)
            self.catalog_tree.column("preco", anchor="e", width=90, minwidth=80, stretch=False)
            self.catalog_tree.column("numeracao", anchor="center", width=90, minwidth=75, stretch=False)
            self.catalog_tree.column("subcategoria", anchor="w", width=150, minwidth=100, stretch=False)
            self.catalog_tree.column("categoria", anchor="w", width=130, minwidth=90, stretch=False)
            self.catalog_tree.column("estoque", anchor="center", width=80, minwidth=70, stretch=False)
            self.catalog_tree.column("fornecedor", anchor="w", width=100, minwidth=75, stretch=False)
            self.catalog_tree.column("quantidade", anchor="center", width=105, minwidth=90, stretch=False)

        # --- Rodapé: contadores + ação de enviar a seleção para a fila ---
        footer = ttk.Frame(products_area)
        footer.grid(row=4, column=0, sticky="ew", pady=(6, 0))
        footer.grid_columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.catalog_summary_var, style="Subtitle.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        self.add_to_queue_button = ttk.Button(
            footer, text="Adicionar à Fila", style="Primary.TButton", command=self._on_add_to_queue
        )
        self.add_to_queue_button.grid(row=0, column=1, sticky="e")

        self.catalog_toast_label = tk.Label(
            footer, text="", bg=SURFACE, fg=TEXT,
            font=("Segoe UI", 9, "bold"), anchor="w", justify="left"
        )
        self.catalog_toast_label.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.catalog_toast = Toast(self.catalog_toast_label)

        # --- Painel lateral direito: Fila de Impressão ---
        self._build_print_queue_panel(queue_frame)

        self._apply_configuration_visibility()
        self._configure_resizable_panes()

    def _configure_resizable_panes(self) -> None:
        """Mantém as duas divisórias dentro de tamanhos seguros."""
        if self.horizontal_paned is not None:
            self.horizontal_paned.bind("<Configure>", lambda _event: self._clamp_horizontal_sash())
        self.vertical_paned.bind("<Configure>", lambda _event: self._clamp_vertical_sash())
        if self.horizontal_paned is not None:
            self.horizontal_paned.bind("<Map>", lambda _event: self._restore_pane_positions())
        self.vertical_paned.bind("<Map>", lambda _event: self._restore_pane_positions())
        if self.horizontal_paned is not None:
            self.horizontal_paned.bind(
                "<Motion>", lambda event: self._update_pane_cursor(event, self.horizontal_paned, "sb_h_double_arrow")
            )
        self.vertical_paned.bind(
            "<Motion>", lambda event: self._update_pane_cursor(event, self.vertical_paned, "sb_v_double_arrow")
        )
        if self.horizontal_paned is not None:
            self.horizontal_paned.bind("<Leave>", lambda _event: self.horizontal_paned.configure(cursor=""))
        self.vertical_paned.bind("<Leave>", lambda _event: self.vertical_paned.configure(cursor=""))
        self._restore_pane_positions()

    @staticmethod
    def _update_pane_cursor(event: tk.Event, pane: ttk.Panedwindow, cursor: str) -> None:
        """Exibe cursor de redimensionamento somente sobre a divisória."""
        element = pane.identify(event.x, event.y)
        pane.configure(cursor=cursor if element != "" else "")

    @staticmethod
    def _clamp(value: int, minimum: int, maximum: int) -> int:
        return max(minimum, min(value, max(minimum, maximum)))

    def _horizontal_bounds(self) -> tuple[int, int]:
        if self.horizontal_paned is None:
            return 0, 0
        available = max(1, self.horizontal_paned.winfo_width() - 6)
        minimum = min(MAIN_PANEL_MIN_WIDTH, max(1, available // 2))
        maximum = max(minimum, available - min(QUEUE_PANEL_MIN_WIDTH, max(1, available // 2)))
        return minimum, maximum

    def _vertical_bounds(self) -> tuple[int, int]:
        available = max(1, self.vertical_paned.winfo_height() - 6)
        minimum_config = (
            CONFIGURATION_PANEL_MIN_HEIGHT
            if self.settings.configuration_expanded
            else CONFIGURATION_COLLAPSED_MIN_HEIGHT
        )
        minimum_products = PRODUCTS_PANEL_MIN_HEIGHT
        minimum = min(minimum_config, max(1, available // 2))
        maximum = max(minimum, available - min(minimum_products, max(1, available // 2)))
        return minimum, maximum

    def _clamp_horizontal_sash(self, position: int | None = None) -> None:
        if self.horizontal_paned is None:
            return
        if self.horizontal_paned.winfo_width() <= 1:
            return
        minimum, maximum = self._horizontal_bounds()
        requested_position = self.horizontal_paned.sashpos(0) if position is None else position
        safe_position = self._clamp(requested_position, minimum, maximum)
        if safe_position != self.horizontal_paned.sashpos(0):
            self.horizontal_paned.sashpos(0, safe_position)

    def _clamp_vertical_sash(self, position: int | None = None) -> None:
        if self.vertical_paned.winfo_height() <= 1:
            return
        minimum, maximum = self._vertical_bounds()
        requested_position = self.vertical_paned.sashpos(0) if position is None else position
        safe_position = self._clamp(requested_position, minimum, maximum)
        if safe_position != self.vertical_paned.sashpos(0):
            self.vertical_paned.sashpos(0, safe_position)

    def _restore_pane_positions(self) -> None:
        """Aplica posições persistidas depois que o Tk conhece o tamanho real."""
        if self._pane_positions_restored:
            return
        if self.vertical_paned.winfo_height() <= 1:
            return
        if self.horizontal_paned is not None:
            if self.horizontal_paned.winfo_width() <= 1:
                return
            if self._pending_horizontal_sash is None:
                horizontal_default = int(self.horizontal_paned.winfo_width() * 0.7)
                self._clamp_horizontal_sash(horizontal_default)
            else:
                self._clamp_horizontal_sash(self._pending_horizontal_sash)

        if self._pending_vertical_sash is None:
            vertical_default = int(self.vertical_paned.winfo_height() * 0.42)
            self._clamp_vertical_sash(vertical_default)
        else:
            self._clamp_vertical_sash(self._pending_vertical_sash)
        self._pane_positions_restored = True

    def _build_print_queue_panel(self, container: tk.Widget) -> None:
        queue_panel = ttk.Frame(container, style="Card.TFrame", padding=12)
        queue_panel.pack(fill="both", expand=True)
        queue_panel.grid_columnconfigure(0, weight=1)
        list_row = 1 if self._queue_is_global_lateral else 2
        queue_panel.grid_rowconfigure(list_row, weight=1)

        heading = ttk.Frame(queue_panel)
        heading.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        heading.grid_columnconfigure(0, weight=1)
        ttk.Label(heading, text="Fila de Impressão Universal", font=("Segoe UI", 12, "bold")).grid(
            row=0, column=0, sticky="w"
        )
        self.queue_count_var = tk.StringVar(value="Produtos na fila: 0")
        self.queue_total_var = tk.StringVar(value="Total de etiquetas: 0")
        ttk.Label(heading, textvariable=self.queue_count_var, style="Subtitle.TLabel").grid(
            row=0, column=1, padx=(12, 0)
        )
        ttk.Label(heading, textvariable=self.queue_total_var, style="Subtitle.TLabel").grid(
            row=0, column=2, padx=(12, 0)
        )

        columns_header = ttk.Frame(queue_panel)
        columns_header.grid(row=1, column=0, sticky="ew", padx=(4, 20))
        columns_header.grid_columnconfigure(1, weight=1)
        for column, text, width, anchor in (
            (0, "Código", 14, "w"),
            (1, "Descrição", 0, "w"),
            (2, "Origem", 12, "w"),
            (3, "Preço", 12, "e"),
            (4, "Qtd. etiquetas", 16, ""),
        ):
            options = {"text": text, "style": "Subtitle.TLabel"}
            if width:
                options["width"] = width
            ttk.Label(columns_header, **options).grid(row=0, column=column, sticky=anchor, padx=6)

        if self._queue_is_global_lateral:
            columns_header.grid_remove()
            heading.grid_columnconfigure(1, weight=0)
            heading.grid_columnconfigure(2, weight=0)
            heading.winfo_children()[1].grid_configure(row=1, column=0, sticky="w", padx=0, pady=(4, 0))
            heading.winfo_children()[2].grid_configure(row=2, column=0, sticky="w", padx=0)

        list_area = ttk.Frame(queue_panel)
        list_area.grid(row=list_row, column=0, sticky="nsew", pady=(0, 8))
        list_area.grid_columnconfigure(0, weight=1)
        list_area.grid_rowconfigure(0, weight=1)

        self.queue_canvas = tk.Canvas(list_area, highlightthickness=0, bg=SURFACE)
        self.queue_canvas.grid(row=0, column=0, sticky="nsew")
        queue_scrollbar = ttk.Scrollbar(list_area, orient="vertical", command=self.queue_canvas.yview)
        queue_scrollbar.grid(row=0, column=1, sticky="ns")
        self.queue_canvas.configure(yscrollcommand=queue_scrollbar.set)

        self.queue_items_frame = tk.Frame(self.queue_canvas, bg=SURFACE)
        self._queue_canvas_window = self.queue_canvas.create_window((0, 0), window=self.queue_items_frame, anchor="nw")
        self.queue_items_frame.bind(
            "<Configure>", lambda _event: self.queue_canvas.configure(scrollregion=self.queue_canvas.bbox("all"))
        )
        self.queue_canvas.bind(
            "<Configure>", lambda event: self.queue_canvas.itemconfigure(self._queue_canvas_window, width=event.width)
        )

        queue_buttons = ttk.Frame(queue_panel)
        actions_row = list_row + 1
        queue_buttons.grid(row=actions_row, column=0, sticky="ew")
        queue_buttons.grid_columnconfigure(0, weight=1)
        queue_buttons.grid_columnconfigure(1, weight=1)
        self.remove_from_queue_button = ttk.Button(
            queue_buttons, text="Remover Selecionados", command=self._on_remove_from_queue, state="disabled"
        )
        self.remove_from_queue_button.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.clear_queue_button = ttk.Button(
            queue_buttons,
            text="Limpar Fila (Ctrl+L)",
            style="Destructive.TButton",
            command=self._confirm_clear_queue,
            state="disabled",
        )
        self.clear_queue_button.grid(row=0, column=1, sticky="ew", padx=(4, 0))

        printer_row = ttk.Frame(queue_panel)
        printer_row.grid(row=actions_row + 1, column=0, sticky="ew", pady=(8, 0))
        printer_row.grid_columnconfigure(1, weight=1)
        ttk.Label(printer_row, text="Impressora:", style="Subtitle.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 6)
        )
        self.queue_printer_combobox = ttk.Combobox(
            printer_row, textvariable=self.printer_var, state="readonly", width=32
        )
        self.queue_printer_combobox.grid(row=0, column=1, sticky="ew")
        self.queue_printer_combobox.bind("<<ComboboxSelected>>", self._on_queue_printer_selected)

        self.print_queue_button = ttk.Button(
            printer_row,
            text="Imprimir Fila (Ctrl+P)",
            style="Primary.TButton",
            command=self._on_print_queue,
            state="disabled",
        )
        if self._queue_is_global_lateral:
            self.print_queue_button.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        else:
            self.print_queue_button.grid(row=0, column=2, padx=(8, 0))

    def _load_printer_list(self) -> None:
        """Popula o combobox de impressora e seleciona a última utilizada —
        mesma chave de configuração ("last_printer") e mesmo PrinterService
        já usados pela aba "Impressão", para que as duas abas compartilhem a
        mesma preferência de impressora."""
        printers = PrinterService().list_printers()
        self.queue_printer_combobox["values"] = printers

        if not printers:
            self.printer_var.set("")
            return

        last_printer = self.config.get("last_printer")
        if last_printer in printers:
            self.printer_var.set(last_printer)
            return

        default_printer = PrinterService().get_default_printer()
        self.printer_var.set(default_printer if default_printer in printers else printers[0])

    def _on_queue_printer_selected(self, _event: Any = None) -> None:
        self.config["last_printer"] = self.printer_var.get()
        self.config_manager.save(self.config)

    def _on_toggle_configuration(self) -> None:
        """Mostra/oculta somente o mapeamento; arquivo e abas permanecem."""
        self.settings.configuration_expanded = not self.settings.configuration_expanded
        self._apply_configuration_visibility()
        self._save_settings()

    def _apply_configuration_visibility(self) -> None:
        if self.settings.configuration_expanded:
            self.mapping_details.grid()
            self.toggle_config_button.configure(text="Ocultar mapeamento de colunas")
            requested_sash = CONFIGURATION_PANEL_MIN_HEIGHT
        else:
            self.mapping_details.grid_remove()
            self.toggle_config_button.configure(text="Mostrar mapeamento de colunas")
            requested_sash = CONFIGURATION_COLLAPSED_MIN_HEIGHT
            for combobox in self.column_comboboxes.values():
                combobox.selection_clear()
            self.toggle_config_button.focus_set()
        self._clamp_vertical_sash(requested_sash)

    def _on_column_mapping_selected(self, event: tk.Event) -> None:
        """Persiste a escolha e remove apenas o realce visual do combobox."""
        self._save_settings()
        combobox = event.widget
        if isinstance(combobox, ttk.Combobox):
            combobox.selection_clear()
        self._tk_root.after_idle(self.toggle_config_button.focus_set)

    # ------------------------------------------------------------------
    # Fila de Impressão — a interface nunca manipula listas de PrintItem
    # diretamente; toda leitura/alteração passa pelos métodos do PrintQueue.
    # ------------------------------------------------------------------

    def _on_add_to_queue(self) -> None:
        if self._printing_in_progress or self.service is None:
            return

        selected_ids = self.catalog_tree.selection()
        if not selected_ids:
            messagebox.showinfo(APP_TITLE, "Selecione ao menos um produto para adicionar à fila.")
            return

        results = []
        for iid in selected_ids:
            product = self.catalog_filtered_products[int(iid)]
            print_item = self.service.create_print_item(product)
            results.append(self._include_in_queue(product, print_item.quantity))

        self._refresh_queue_view()
        self.catalog_toast.show(describe_inclusions(results))

    def add_product_to_queue(self, product: CatalogProduct) -> InclusionResult:
        """Ponto de entrada público para origens externas ao Catálogo
        Integrado (ex.: seleção múltipla na pesquisa Jueri) alimentarem
        esta mesma fila — reaproveita exatamente a mesma PrintQueue e a
        mesma regra de deduplicação usada pela tabela do catálogo, sem
        nenhuma lógica nova. A quantidade inicial vem de
        attributes["default_quantity"] (mesma convenção do Excel).
        Devolve o que de fato aconteceu, para quem chamou informar o operador."""
        default_quantity = product.attributes.get("default_quantity")
        result = self._include_in_queue(product, default_quantity)
        self._refresh_queue_view()
        return result

    def _include_in_queue(self, product: CatalogProduct, quantity: object) -> InclusionResult:
        """A regra de consolidação vive em core; aqui só se pergunta ao operador."""
        plan = plan_addition(self.print_queue, product, quantity)
        chosen = None
        if plan.conflicts:
            chosen = _ConflictDialog(self._tk_root, plan).result
            if chosen is None:
                return InclusionResult.CANCELLED
        apply_addition(self.print_queue, plan, chosen)
        return inclusion_result(plan)

    def _on_remove_from_queue(self) -> None:
        if self._printing_in_progress or self._selected_queue_codigo is None:
            return

        selected = self._selected_queue_codigos or {self._selected_queue_codigo}
        for codigo in list(selected):
            item = self._find_queue_item_by_codigo(codigo)
            if item is not None:
                self.print_queue.remove(item.product)
        self._selected_queue_codigos.clear()
        self._selected_queue_codigo = None
        self._refresh_queue_view()

    def _confirm_clear_queue(self) -> None:
        if self._printing_in_progress or self._choosing_roll or self.print_queue.is_empty():
            return
        if messagebox.askyesno(APP_TITLE, "Deseja remover todos os produtos da fila de impressão?"):
            self._on_clear_queue()

    def _on_clear_queue(self) -> None:
        if self._printing_in_progress:
            return

        self.print_queue.clear()
        self._selected_queue_codigos.clear()
        self._selected_queue_codigo = None
        self._refresh_queue_view()

    def _find_queue_item_by_codigo(self, codigo: str) -> PrintItem | None:
        for item in self.print_queue:
            if item.product.codigo == codigo:
                return item
        return None

    def _on_select_queue_card(self, codigo: str, additive: bool = False) -> None:
        if additive:
            if codigo in self._selected_queue_codigos:
                self._selected_queue_codigos.remove(codigo)
            else:
                self._selected_queue_codigos.add(codigo)
        else:
            self._selected_queue_codigos = {codigo}
        self._selected_queue_codigo = codigo if codigo in self._selected_queue_codigos else None
        self._render_queue_cards()

    def _on_increment_queue_item(self, codigo: str) -> None:
        if self._printing_in_progress:
            return
        item = self._find_queue_item_by_codigo(codigo)
        if item is None:
            return
        self.print_queue.increment(item.product)
        self._update_card_quantity_display(codigo, item.quantity)
        self._update_queue_summary()

    def _on_decrement_queue_item(self, codigo: str) -> None:
        if self._printing_in_progress:
            return
        item = self._find_queue_item_by_codigo(codigo)
        if item is None:
            return
        self.print_queue.decrement(item.product)
        self._update_card_quantity_display(codigo, item.quantity)
        self._update_queue_summary()

    def _update_card_quantity_display(self, codigo: str, quantity: int) -> None:
        """Atualiza só o texto de quantidade do cartão deste produto — não
        reconstrói a fila inteira. Corrige o bug de usabilidade em que
        alterar a quantidade fazia a lista voltar ao topo: como nenhum
        cartão é destruído/recriado, a posição do scroll, a seleção e o
        foco de todos os itens (inclusive os outros, não só este)
        permanecem exatamente como estavam."""
        widgets = self._queue_card_widgets.get(codigo)
        if widgets is not None:
            widgets["quantity_label"].configure(text=str(quantity))

    def _on_delete_key(self, codigo: str) -> None:
        if self._printing_in_progress:
            return
        self._selected_queue_codigo = codigo
        self._on_remove_from_queue()

    def _on_select_all_products_shortcut(self, _event: Any = None) -> str:
        self.catalog_tree.selection_set(self.catalog_tree.get_children())
        return "break"

    @staticmethod
    def _parse_quantity_input(raw_value: str) -> float | None:
        """None significa "não é um número" — nesse caso a edição é
        descartada e o valor anterior é mantido (nunca levanta exceção)."""
        text = raw_value.strip()
        if text == "":
            return None
        try:
            return float(text)
        except ValueError:
            return None

    def _on_start_edit_quantity(self, codigo: str, quantity_row: tk.Widget, quantity_label: tk.Label) -> None:
        if self._printing_in_progress:
            return
        item = self._find_queue_item_by_codigo(codigo)
        if item is None:
            return

        quantity_label.pack_forget()

        entry_var = tk.StringVar(value=str(item.quantity))
        entry = tk.Entry(
            quantity_row,
            textvariable=entry_var,
            width=4,
            justify="center",
            bg=SURFACE,
            fg=TEXT,
            insertbackground=TEXT,
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=PRIMARY,
            relief="flat",
            font=("Segoe UI", 10),
        )
        entry.pack(side="left", padx=4)
        entry.focus_set()
        entry.select_range(0, "end")

        widgets = self._queue_card_widgets.setdefault(codigo, {})
        widgets["quantity_row"] = quantity_row
        widgets["quantity_label"] = quantity_label
        widgets["quantity_entry"] = entry

        def commit(_event: Any = None) -> None:
            entry.unbind("<FocusOut>")
            self._commit_quantity_edit(codigo, entry_var.get())

        entry.bind("<Return>", commit)
        entry.bind("<FocusOut>", commit)

    def _commit_quantity_edit(self, codigo: str, raw_value: str) -> None:
        """Aplica a edição direta via PrintQueue.update_quantity(). Se o
        valor digitado não for um número, a fila não é alterada — o
        cartão simplesmente volta a mostrar o valor anterior, sem lançar
        exceção. Só o cartão deste produto é atualizado (ver
        _update_card_quantity_display) — os demais, o scroll e a seleção
        não são tocados."""
        item = self._find_queue_item_by_codigo(codigo)
        if item is None:
            self._refresh_queue_view()
            return

        parsed = self._parse_quantity_input(raw_value)
        if parsed is not None:
            self.print_queue.update_quantity(item.product, parsed)

        self._end_edit_quantity(codigo, item.quantity)
        self._update_queue_summary()

    def _end_edit_quantity(self, codigo: str, quantity: int) -> None:
        """Fecha o modo de edição: remove o Entry temporário (se houver) e
        volta a exibir o rótulo de quantidade, já atualizado — sem
        redesenhar a fila inteira."""
        widgets = self._queue_card_widgets.get(codigo)
        if widgets is None:
            return

        entry = widgets.pop("quantity_entry", None)
        if entry is not None:
            entry.destroy()

        quantity_label = widgets["quantity_label"]
        quantity_label.configure(text=str(quantity))
        quantity_label.pack(side="left", padx=4)

    def _refresh_queue_view(self) -> None:
        """Único ponto de atualização da fila — chamado sempre que o
        PrintQueue muda, para manter cartões, contadores e estado dos
        botões sempre sincronizados com ele."""
        self._render_queue_cards()
        self._update_queue_summary()
        self._update_queue_button_states()

    def _render_queue_cards(self) -> None:
        for child in self.queue_items_frame.winfo_children():
            child.destroy()
        self._queue_card_widgets = {}

        selected_card: tk.Frame | None = None

        for item in self.print_queue.to_list():
            codigo_do_item = item.product.codigo
            is_selected = codigo_do_item in self._selected_queue_codigos
            bg = SELECTION if is_selected else SURFACE

            card = tk.Frame(self.queue_items_frame, bg=bg, highlightthickness=1, highlightbackground=BORDER)
            card.pack(fill="x", padx=4, pady=(4, 0))
            if self._queue_is_global_lateral:
                for column in range(3):
                    card.grid_columnconfigure(column, weight=1)
            else:
                card.grid_columnconfigure(0, minsize=110)
                card.grid_columnconfigure(1, weight=1)
                card.grid_columnconfigure(2, minsize=100)
                card.grid_columnconfigure(3, minsize=100)
                card.grid_columnconfigure(4, minsize=150)
            # takefocus permite que o cartão receba foco de teclado ao ser
            # selecionado, para que o atalho DEL (ligado só a este widget)
            # nunca interfira com o Entry de edição de quantidade.
            card.configure(takefocus=True)
            card.bind("<Delete>", lambda _event, codigo=codigo_do_item: self._on_delete_key(codigo))
            if is_selected:
                selected_card = card

            descricao_label = tk.Label(
                card, text=item.product.descricao, bg=bg, font=("Segoe UI", 10, "bold"),
                anchor="w", justify="left", wraplength=310 if self._queue_is_global_lateral else 0,
            )
            codigo_text = item.product.codigo
            if self._queue_is_global_lateral:
                roll = "Padrão 30 × 15 mm"
                kind = label_kind(item.product)
                if kind is LabelKind.RING_WITHOUT_MATERIAL and is_pending_ring(item.product):
                    roll = "Anel com classificação incompleta · Padrão só com confirmação"
                elif kind is LabelKind.RING_WITHOUT_MATERIAL and has_unknown_classification(item.product):
                    roll = "Classificação não encontrada · Padrão só com confirmação"
                elif kind is LabelKind.RING_WITHOUT_MATERIAL:
                    roll = "Anel do Jueri · Padrão só com confirmação"
                elif kind is LabelKind.RING:
                    try:
                        material = ring_material(item.product)
                    except ValueError:
                        material = "Conferir material"
                    roll = f"Anel 95 × 12 mm   ·   {material}"
                codigo_text = f"Código: {codigo_do_item}   ·   {roll}"
            codigo_label = tk.Label(card, text=codigo_text, bg=bg, fg=MUTED_TEXT, font=("Segoe UI", 9),
                                    anchor="w", justify="left", wraplength=310 if self._queue_is_global_lateral else 0)

            quantity_row = tk.Frame(card, bg=bg)

            origem = "Jueri" if item.product.attributes.get("origem") == "jueri" else "Excel"
            origem_text = f"Origem: {origem}" if self._queue_is_global_lateral else origem
            origem_label = tk.Label(
                card, text=origem_text, bg=bg, fg=MUTED_TEXT, font=("Segoe UI", 9), anchor="w"
            )
            preco_text = f"R$ {item.product.preco:.2f}" if item.product.preco is not None else "—"
            if self._queue_is_global_lateral:
                preco_text = f"Preço: {preco_text}"
            preco_label = tk.Label(
                card, text=preco_text, bg=bg, fg=TEXT, font=("Segoe UI", 9), anchor="e"
            )

            if self._queue_is_global_lateral:
                descricao_label.grid(row=0, column=0, columnspan=3, sticky="ew", padx=8, pady=(7, 3))
                codigo_label.grid(row=1, column=0, columnspan=3, sticky="w", padx=8)
                origem_label.grid(row=2, column=0, columnspan=2, sticky="w", padx=8, pady=(2, 0))
                preco_label.grid(row=2, column=2, sticky="e", padx=8, pady=(2, 0))
                quantity_row.grid(row=3, column=0, columnspan=3, padx=8, pady=(5, 7))
            else:
                descricao_label.grid(row=0, column=1, sticky="ew", padx=6, pady=6)
                codigo_label.grid(row=0, column=0, sticky="w", padx=6, pady=6)
                quantity_row.grid(row=0, column=4, padx=6, pady=4)
                origem_label.grid(row=0, column=2, sticky="w", padx=6)
                preco_label.grid(row=0, column=3, sticky="e", padx=6)

            edit_controls_state = "disabled" if self._printing_in_progress else "normal"

            tk.Button(
                quantity_row, text="-", width=2, state=edit_controls_state,
                bg=SURFACE, fg=TEXT, activebackground=SELECTION, activeforeground=TEXT,
                highlightbackground=PRIMARY, relief="flat", font=("Segoe UI", 10),
                command=lambda codigo=codigo_do_item: self._on_decrement_queue_item(codigo),
            ).pack(side="left")

            quantidade_label = tk.Label(quantity_row, text=str(item.quantity), bg=bg, font=("Segoe UI", 10, "bold"), width=4)
            quantidade_label.pack(side="left", padx=4)
            if not self._printing_in_progress:
                quantidade_label.bind(
                    "<Double-Button-1>",
                    lambda _event, codigo=codigo_do_item, row=quantity_row, label=quantidade_label:
                        self._on_start_edit_quantity(codigo, row, label),
                )

            self._queue_card_widgets[codigo_do_item] = {
                "card": card,
                "quantity_row": quantity_row,
                "quantity_label": quantidade_label,
            }

            tk.Button(
                quantity_row, text="+", width=2, state=edit_controls_state,
                bg=SURFACE, fg=TEXT, activebackground=SELECTION, activeforeground=TEXT,
                highlightbackground=PRIMARY, relief="flat", font=("Segoe UI", 10),
                command=lambda codigo=codigo_do_item: self._on_increment_queue_item(codigo),
            ).pack(side="left")

            for widget in (card, descricao_label, codigo_label, origem_label, preco_label, quantidade_label):
                widget.bind(
                    "<Button-1>",
                    lambda event, codigo=codigo_do_item: self._on_select_queue_card(
                        codigo, additive=bool(event.state & 0x0004)
                    ),
                )

        if selected_card is not None:
            selected_card.focus_set()

    def _update_queue_summary(self) -> None:
        self.queue_count_var.set(f"Produtos na fila: {self._format_count(self.print_queue.count())}")
        self.queue_total_var.set(f"Total de etiquetas: {self._format_count(self.print_queue.total_labels())}")

    def _update_queue_button_states(self) -> None:
        has_items = not self.print_queue.is_empty()
        printing = self._printing_in_progress

        queue_action_state = "normal" if (has_items and not printing) else "disabled"
        self.remove_from_queue_button.configure(state=queue_action_state)
        self.clear_queue_button.configure(state=queue_action_state)
        self.print_queue_button.configure(state=queue_action_state)

        self.add_to_queue_button.configure(state="disabled" if printing else "normal")

    # ------------------------------------------------------------------
    # Impressão da fila — um rolo por trabalho, pelo mesmo serviço RAW.
    # ------------------------------------------------------------------

    def _on_print_queue(self) -> None:
        if self._printing_in_progress or self._choosing_roll:
            return

        if self.print_queue.is_empty():
            messagebox.showinfo(APP_TITLE, "A fila de impressão está vazia. Adicione produtos antes de imprimir.")
            return

        printer_name = self.printer_var.get()
        if not printer_name:
            messagebox.showwarning(APP_TITLE, "Selecione uma impressora antes de imprimir.")
            return

        kinds = {LabelKind.STANDARD: False, LabelKind.RING: True, LabelKind.RING_WITHOUT_MATERIAL: "pending"}
        groups: dict[bool | str, list[PrintItem]] = {False: [], True: [], "pending": []}
        for item in self.print_queue:
            groups[kinds[label_kind(item.product)]].append(item)

        # Sempre exibir o formato, inclusive se nenhum produto foi identificado como anel.
        snapshot = [(item.product.codigo, item.quantity) for item in self.print_queue]
        self._choosing_roll = True
        try:
            standard_count = sum(item.quantity for item in groups[False])
            ring_count = sum(item.quantity for item in groups[True])
            pending_count = sum(item.quantity for item in groups["pending"])
            extra = {"pending": pending_count} if pending_count else {}
            if pending_count and not all(self._identified_by_jueri(item.product) for item in groups["pending"]):
                extra["pending_texts"] = _PENDING_NEUTRAL
            choice = _RollDialog(self._tk_root, standard_count, ring_count, **extra).result
        finally:
            self._choosing_roll = False
        if choice is None:
            return
        if snapshot != [(item.product.codigo, item.quantity) for item in self.print_queue]:
            messagebox.showwarning(APP_TITLE, "A fila mudou. Confira as quantidades e escolha o rolo novamente.")
            return

        if choice == "sample" and groups[True]:
            ring = True
            selected = [PrintItem(product=groups[True][0].product, quantity=1)]
        elif isinstance(choice, bool) and groups[choice]:
            ring = choice
            selected = groups[ring]
        elif choice == "pending" and groups["pending"] and self._confirm_pending_as_standard(groups["pending"]):
            ring = False
            selected = groups["pending"]
        else:
            return
        try:
            labels = PrintQueueAdapter.labels_for_items(selected, ring=ring)
        except ValueError as exc:
            messagebox.showwarning(APP_TITLE, f"{exc}\nNenhuma etiqueta foi enviada. Confira o cadastro e recarregue a fila.")
            return
        quantities = {item.product.codigo: item.quantity for item in selected}
        self._printing_in_progress = True
        self._refresh_queue_view()

        thread = threading.Thread(
            target=self._run_queue_print_job,
            args=(labels, printer_name, quantities, ring),
            daemon=True,
        )
        thread.start()

    def _confirm_pending_as_standard(self, items: list[PrintItem]) -> bool:
        return messagebox.askyesno(
            APP_TITLE,
            "\n\n".join(self._pending_ring_notices(items))
            + "\n\nImprimir estes itens no modelo convencional (Padrão · 30 × 15 mm · 3 colunas)?",
            icon="warning",
        )

    @staticmethod
    def _identified_by_jueri(product: CatalogProduct) -> bool:
        return (is_ring(product) and product.attributes.get("origem") == ORIGIN_JUERI) or (
            pending_ring_source(product) == ORIGIN_JUERI
        )

    @staticmethod
    def _pending_ring_notices(items: list[PrintItem]) -> list[str]:
        """Um aviso por motivo, sempre com a origem real da identificação."""
        groups: dict[str, list[str]] = {}
        for item in items:
            product = item.product
            if is_pending_ring(product):
                key = f"pendente_{pending_ring_source(product)}"
            elif has_unknown_classification(product):
                key = "nao_encontrada"
            else:
                key = "jueri"
            groups.setdefault(key, []).append(product.codigo)
        incomplete = (
            "mas o cadastro em uso na fila não informa o tipo. A etiqueta especial de anel só é gerada "
            "com tipo e material cadastrados na planilha Excel."
        )
        texts = {
            "jueri": "Anéis do Jueri: {codes}.\n\nA etiqueta especial de anel usa somente o material cadastrado "
                     "na planilha Excel. Para gerá-la, inclua o produto pela planilha Excel.",
            "pendente_jueri": "Anéis com classificação incompleta: {codes}.\n\nO Jueri identificou estes produtos "
                              "como anel, " + incomplete,
            "pendente_excel": "Anéis com classificação incompleta: {codes}.\n\nA planilha Excel identificou estes "
                              "produtos como anel em uma inclusão anterior, " + incomplete,
            "nao_encontrada": "Classificação não encontrada no Jueri: {codes}.\n\nA categoria ou a subcategoria "
                              "destes produtos não consta na lista de categorias do Jueri; não é possível "
                              "confirmar se são anéis.",
        }
        neutral = "Anéis com classificação incompleta: {codes}.\n\nUma inclusão anterior identificou estes " \
                  "produtos como anel, " + incomplete
        return [texts.get(key, neutral).format(codes=", ".join(codes)) for key, codes in groups.items()]

    def _run_queue_print_job(
        self, labels: list[LabelData], printer_name: str, quantities: dict[str, int], ring: bool
    ) -> None:
        """Executado em thread separada para não travar a interface —
        mesmo padrão já usado pela impressão em lote da aba "Impressão"."""
        start_time = time.time()
        try:
            printer_service = PrinterService(printer_name)
            zpl_builder = ZplBuilder()

            if ring:
                # Valida todos os modelos antes do primeiro envio. Cada cópia
                # ocupa uma linha física e recebe seu próprio bloco ZPL.
                models = {label: zpl_builder.build_ring(label) for label in dict.fromkeys(labels)}
                for label in labels:
                    printer_service.print_raw(models[label])
            else:
                row_width = BATCH_COLUMN_PITCH * BATCH_ROW_COLUMNS
                for i in range(0, len(labels), BATCH_ROW_COLUMNS):
                    row = labels[i : i + BATCH_ROW_COLUMNS]
                    zpl = zpl_builder.build_row(row, column_pitch=BATCH_COLUMN_PITCH, total_width=row_width)
                    printer_service.print_raw(zpl)
        except Exception as exc:
            elapsed = time.time() - start_time
            log_print_job(len(quantities), len(labels), elapsed, "falha")
            self._tk_root.after(0, self._on_print_job_error, exc)
            return

        elapsed = time.time() - start_time
        log_print_job(len(quantities), len(labels), elapsed, "sucesso")
        self._tk_root.after(0, self._on_print_job_finished, quantities)

    def _on_print_job_finished(self, quantities: dict[str, int]) -> None:
        """Remove só o lote confirmado, preservando o outro rolo e novas inclusões."""
        try:
            if not messagebox.askyesno(APP_TITLE, "A impressão foi concluída com sucesso?"):
                return
            if not messagebox.askyesno(APP_TITLE, "Deseja retirar da fila apenas as etiquetas impressas?"):
                return
            for item in self.print_queue:
                code = item.product.codigo
                printed = quantities.get(code, 0)
                if not printed:
                    continue
                if item.quantity > printed:
                    self.print_queue.update_quantity(item.product, item.quantity - printed)
                else:
                    self.print_queue.remove(item.product)
                    self._selected_queue_codigos.discard(code)
                    if self._selected_queue_codigo == code:
                        self._selected_queue_codigo = None
        finally:
            self._printing_in_progress = False
            self._refresh_queue_view()

    def _on_print_job_error(self, exc: Exception) -> None:
        """Erro nunca apaga a fila — o usuário pode corrigir (impressora,
        papel etc.) e tentar novamente sem perder o que já montou."""
        self._printing_in_progress = False
        self._refresh_queue_view()
        messagebox.showerror(APP_TITLE, f"Não foi possível concluir a impressão: {exc}")

    # ------------------------------------------------------------------
    # Configuração: arquivo, abas, mapeamento
    # ------------------------------------------------------------------

    def _get_repository(self, file_path: str | None = None) -> CatalogRepository:
        """Retorna o repositório atual, recriando-o apenas se o arquivo
        configurado mudou — preserva o cache em memória entre chamadas."""
        path = file_path if file_path is not None else self.file_path_var.get()
        if self.repository is None or str(self.repository.data_source.file_path) != path:
            self.repository = CatalogRepository(ExcelCatalogSource(path))
        return self.repository

    def _ensure_service(self) -> CatalogService:
        """Retorna o CatalogService atual, recriando-o apenas se o
        repositório mudou (arquivo diferente) — preserva pesquisa/filtro/
        ordenação em vigor entre chamadas."""
        repository = self._get_repository()
        if self.service is None or self.service.repository is not repository:
            self.service = CatalogService(repository, self.settings)
        return self.service

    def _on_select_file(self) -> None:
        file_path = filedialog.askopenfilename(
            title="Selecione o arquivo Excel do catálogo",
            filetypes=[("Arquivos Excel", "*.xlsx"), ("Todos os arquivos", "*")],
        )
        if not file_path:
            return

        self.file_path_var.set(file_path)
        self._save_settings()
        self._load_sheets(default_all_checked=True)
        self._clear_catalog_view()

    def _load_sheets(self, default_all_checked: bool) -> None:
        file_path = self.file_path_var.get()
        if not file_path:
            return

        try:
            sheets = self._get_repository().list_sheets()
        except Exception as exc:
            messagebox.showerror(APP_TITLE, f"Não foi possível ler as abas do arquivo: {exc}")
            return

        checked = set(sheets) if default_all_checked else set(self.settings.selected_sheets)
        self._rebuild_sheet_checkboxes(sheets, checked)
        self._refresh_column_options()
        self._save_settings()

    def _rebuild_sheet_checkboxes(self, sheets: list[str], checked: set[str]) -> None:
        for child in self.sheets_container.winfo_children():
            child.destroy()
        self.sheet_vars = {}

        if not sheets:
            ttk.Label(self.sheets_container, text="Nenhuma aba encontrada no arquivo.").pack(anchor="w")
            return

        for name in sheets:
            var = tk.BooleanVar(value=name in checked)
            self.sheet_vars[name] = var
            ttk.Checkbutton(
                self.sheets_container,
                text=name,
                variable=var,
                command=self._on_sheet_toggle,
                style="CatalogConfig.TCheckbutton",
            ).pack(anchor="w")

    def _on_sheet_toggle(self) -> None:
        self._refresh_column_options()
        self._save_settings()

    def _selected_sheet_names(self) -> list[str]:
        return [name for name, var in self.sheet_vars.items() if var.get()]

    def _refresh_column_options(self) -> None:
        selected_sheets = self._selected_sheet_names()
        if not selected_sheets:
            headers: list[str] = []
        else:
            try:
                headers = self._get_repository().get_available_headers(selected_sheets)
            except Exception as exc:
                messagebox.showerror(APP_TITLE, f"Não foi possível ler os cabeçalhos: {exc}")
                headers = []

        for internal_field, combobox in self.column_comboboxes.items():
            combobox["values"] = (["", *headers] if internal_field in CATALOG_OPTIONAL_FIELDS else headers)

    def _save_settings(self) -> None:
        self.settings.file_path = self.file_path_var.get()
        self.settings.selected_sheets = self._selected_sheet_names()
        self.settings.column_map = {
            internal_field: var.get() for internal_field, var in self.column_vars.items() if var.get()
        }
        self.settings.save_to(self.config)
        self.config_manager.save(self.config)

    def _has_complete_settings(self) -> bool:
        return bool(
            self.settings.file_path
            and self.settings.selected_sheets
            and all(self.settings.column_map.get(internal_field) for internal_field in CATALOG_FIELDS)
        )

    def _on_test_configuration(self) -> None:
        self._save_settings()

        if not self.settings.file_path:
            messagebox.showwarning(APP_TITLE, "Selecione um arquivo Excel antes de testar a configuração.")
            return

        try:
            data_source = ExcelCatalogSource(self.settings.file_path)
            report = CatalogConfigurationValidator(data_source).validate(self.settings)
        except Exception as exc:
            messagebox.showerror(APP_TITLE, f"Falha ao testar a configuração: {exc}")
            return

        self._show_report(report)

    def _show_report(self, report: ValidationReport) -> None:
        text = self._format_report(report)
        self.report_text.configure(state="normal")
        self.report_text.delete("1.0", tk.END)
        self.report_text.insert("1.0", text)
        self.report_text.configure(state="disabled")

    def _format_report(self, report: ValidationReport) -> str:
        lines: list[str] = []
        lines.append(("✔" if report.file_found else "✘") + " Arquivo encontrado")

        if report.file_found:
            lines.append(f"✔ {len(report.sheets_found)} aba(s) selecionada(s)")
            lines.append(("✔" if report.all_columns_found else "✘") + " Todas as colunas localizadas")
            if report.all_columns_found:
                total = f"{report.total_products:,}".replace(",", ".")
                lines.append(f"✔ {total} produtos encontrados")

        if report.issues:
            lines.append("")
            for issue in report.issues:
                lines.append(f"✘ {issue.message}")

        lines.append("")
        lines.append("Configuração válida." if report.is_valid else "Configuração inválida — corrija os itens acima.")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Catálogo: apenas apresentação — lê controles, chama CatalogService,
    # atualiza tabela/contadores. Nenhuma pesquisa/filtro/ordenação aqui.
    # ------------------------------------------------------------------

    def _try_initial_load(self) -> None:
        """Carrega o catálogo automaticamente na abertura, se a configuração
        salva já estiver completa. Falha silenciosamente (deixa o catálogo
        vazio) para não interromper a abertura do programa com um erro."""
        try:
            service = self._ensure_service()
            service.reload()
        except Exception:
            return

        self._refresh_filter_options()
        self._refresh_catalog_view()

    def _on_reload_catalog(self) -> None:
        self._save_settings()

        if not self._has_complete_settings():
            messagebox.showwarning(
                APP_TITLE,
                "Configure o arquivo, as abas e o mapeamento de todas as colunas antes de carregar o catálogo.",
            )
            return

        try:
            service = self._ensure_service()
            products = service.reload()
        except Exception as exc:
            messagebox.showerror(APP_TITLE, f"Não foi possível carregar o catálogo: {exc}")
            return

        self._save_settings()  # persiste o last_reload atualizado pelo service

        self._refresh_filter_options()
        self._refresh_catalog_view()
        self.last_reload_var.set(self._format_last_reload(self.settings.last_reload))
        messagebox.showinfo(APP_TITLE, f"Catálogo recarregado: {len(products)} produto(s) encontrado(s).")

    def _clear_catalog_view(self) -> None:
        self.repository = None
        self.service = None
        self.catalog_filtered_products = []
        self.supplier_combobox["values"] = [SUPPLIER_ALL]
        self.supplier_var.set(SUPPLIER_ALL)
        self.category_combobox["values"] = [CATEGORY_ALL]
        self.category_filter_var.set(CATEGORY_ALL)
        self._load_catalog_table()
        self._update_catalog_summary()

    def _refresh_filter_options(self) -> None:
        """Atualiza os valores dos combobox de fornecedor/categoria a
        partir do CatalogService — nunca calculados aqui na interface."""
        if self.service is None:
            return

        suppliers = self.service.get_suppliers()
        self.supplier_combobox["values"] = suppliers
        if self.supplier_var.get() not in suppliers:
            self.supplier_var.set(SUPPLIER_ALL)

        categories = self.service.get_categories()
        self.category_combobox["values"] = categories
        if self.category_filter_var.get() not in categories:
            self.category_filter_var.set(CATEGORY_ALL)

    def _on_catalog_search_change(self) -> None:
        if self.service is None:
            return
        self.service.search(self.catalog_search_var.get())
        self._refresh_catalog_view()

    def _on_supplier_filter_change(self, _event: Any = None) -> None:
        if self.service is None:
            return
        self.service.filter_supplier(self.supplier_var.get())
        self._refresh_catalog_view()

    def _on_category_filter_change(self, _event: Any = None) -> None:
        if self.service is None:
            return
        self.service.filter_category(self.category_filter_var.get())
        self._refresh_catalog_view()

    def _on_sort_column(self, field: str) -> None:
        if self.service is None:
            return
        reverse = self._sort_field == field and not self._sort_reverse
        self._sort_field = field
        self._sort_reverse = reverse
        self.service.sort_by(field, reverse=reverse)
        self._refresh_catalog_view()

    def _refresh_catalog_view(self) -> None:
        """Pede ao CatalogService o resultado já filtrado/ordenado e só
        desenha — a interface nunca decide o que aparece."""
        if self.service is None:
            self.catalog_filtered_products = []
        else:
            self.catalog_filtered_products = self.service.apply_filters()
        self._load_catalog_table()
        self._update_catalog_summary()

    def _load_catalog_table(self) -> None:
        self.catalog_tree.delete(*self.catalog_tree.get_children())
        for index, product in enumerate(self.catalog_filtered_products):
            preco_texto = f"R$ {product.preco:.2f}" if product.preco is not None else "—"
            # Quantidade padrão vive em attributes (não é mais campo do
            # produto) — normalize_quantity() é a mesma regra que
            # CatalogService.create_print_item() usa ao montar um PrintItem.
            quantidade_padrao = normalize_quantity(product.attributes.get("default_quantity"))
            categoria_visual = product.attributes.get("categoria_visual") or "—"
            subcategoria_visual = product.attributes.get("subcategoria_visual") or "—"
            estoque = product.attributes.get("quantidade_estoque")
            estoque_texto = estoque if estoque not in (None, "") else "—"
            self.catalog_tree.insert(
                "",
                "end",
                iid=str(index),
                values=(
                    product.codigo,
                    product.descricao,
                    preco_texto,
                    product.numeracao or "—",
                    subcategoria_visual,
                    categoria_visual,
                    estoque_texto,
                    product.fornecedor,
                    quantidade_padrao,
                ),
            )

    def _update_catalog_summary(self) -> None:
        total = self.service.get_statistics().total_products if self.service is not None else 0
        showing = len(self.catalog_filtered_products)
        self.catalog_summary_var.set(
            f"Total: {self._format_count(total)} | Exibindo: {self._format_count(showing)}"
        )

    def _format_count(self, value: int) -> str:
        return f"{value:,}".replace(",", ".")

    def _format_last_reload(self, value: str | None) -> str:
        if not value:
            return "Última atualização: nunca"
        try:
            parsed = datetime.strptime(value, "%Y-%m-%d %H:%M")
            return f"Última atualização: {parsed.strftime('%d/%m/%Y %H:%M')}"
        except ValueError:
            return f"Última atualização: {value}"

    # ------------------------------------------------------------------
    # Persistência de interface — usada pela MainWindow (atalho Ctrl+F e
    # salvamento/restauração de largura de colunas e ordenação ao
    # fechar/abrir o programa). Nenhuma lógica de catálogo é alterada.
    # ------------------------------------------------------------------

    def focus_search_entry(self) -> None:
        """Atalho global Ctrl+F (ver MainWindow._on_ctrl_f_shortcut) —
        leva o foco direto ao campo de pesquisa desta aba."""
        self.catalog_search_entry.focus_set()
        if self.catalog_search_var.get():
            self.catalog_search_entry.select_range(0, tk.END)
            self.catalog_search_entry.icursor(tk.END)

    def get_persisted_state(self) -> dict[str, Any]:
        """Estado visual persistido: tabela, ordenação e divisórias."""
        state: dict[str, Any] = {
            "column_widths": get_column_widths(self.catalog_tree),
            "vertical_sash": self.vertical_paned.sashpos(0),
        }
        if self.horizontal_paned is not None:
            state["horizontal_sash"] = self.horizontal_paned.sashpos(0)
        if self._sort_field is not None:
            state["sort"] = {"field": self._sort_field, "reverse": self._sort_reverse}
        return state

    def apply_persisted_state(self, state: dict[str, Any]) -> None:
        """Restaura o estado salvo por get_persisted_state() — chamado uma
        vez na abertura do programa, depois que o catálogo já foi
        carregado (a ordenação só pode ser aplicada com o service pronto)."""
        widths = state.get("column_widths")
        if widths:
            apply_column_widths(self.catalog_tree, widths)

        horizontal_sash = state.get("horizontal_sash")
        vertical_sash = state.get("vertical_sash")
        self._pending_horizontal_sash = horizontal_sash if isinstance(horizontal_sash, int) else None
        self._pending_vertical_sash = vertical_sash if isinstance(vertical_sash, int) else None
        self._pane_positions_restored = False
        self._restore_pane_positions()

        sort = state.get("sort")
        if sort and sort.get("field") and self.service is not None:
            self._sort_field = sort["field"]
            self._sort_reverse = bool(sort.get("reverse", False))
            self.service.sort_by(self._sort_field, reverse=self._sort_reverse)
            self._refresh_catalog_view()

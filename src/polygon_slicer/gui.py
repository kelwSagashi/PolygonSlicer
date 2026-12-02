"""Interface desktop para o StackedPolygonSlicer.

Execute a partir da raiz do repositório:
    python polygon_slicer_app.py
"""

from __future__ import annotations

import json
import math
import queue
import threading
import traceback
from pathlib import Path
from tkinter import BOTH, END, LEFT, RIGHT, BooleanVar, Canvas, DoubleVar, StringVar, Tk, filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

import geopandas as gpd
from matplotlib import colormaps
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from PIL import Image, ImageTk

from polygon_slicer.algorithms.rectangular.stacked import CUTMODE
from polygon_slicer.algorithms.rectangular.stacked_improved import StackedPolygonSlicerManagerV2
from polygon_slicer.experiments import ExperimentConfig, run_experiment


DIRECTIONS = {
    "Horizontal — de baixo para cima": 0,
    "Horizontal — de cima para baixo": 1,
    "Vertical — da esquerda para a direita": 2,
    "Vertical — da direita para a esquerda": 3,
}

AREA_STRATEGIES = {
    "Compatível — corte histórico": "split",
    "Semiplano — interseção exata": "half_plane",
    "Pré-calculada — integral analítica": "precomputed",
}

CRS_POLICIES = {
    "UTM automático": "auto_utm",
    "Equivalente em área local (LAEA)": "local_equal_area",
}


def _run_slicer_worker(events: queue.Queue[tuple[str, object]], parameters: dict) -> None:
    """Worker sem referências Tkinter; comunica-se somente por ``Queue``.

    Não deve acessar ``Tk``, variáveis Tk, widgets nem redirecionar ``stdout``:
    ambos são recursos globais da thread principal e causavam destruição de
    imagens/variáveis pela thread errada no encerramento da janela.
    """
    try:
        manager = StackedPolygonSlicerManagerV2(
            parameters["input_path"], parameters["output_path"], parameters["absorb"],
            parameters["direction"], parameters["tolerance"], parameters["offset"], parameters["mode"],
            parameters["area"], parameters["cuts"], parameters["scale"], parameters["angle"],
            area_strategy=parameters["area_strategy"], crs_policy=parameters["crs_policy"],
            accumulate_results=False,
            orientation_strategy=parameters["orientation_strategy"],
            orientation_step=parameters["orientation_step"],
        )
        final_result: dict | None = None
        for event in manager.run_events():
            if event.kind == "part" and event.payload:
                events.put(("part", event.payload))
            elif event.kind == "progress":
                events.put(("progress", event.produced_parts))
            elif event.kind == "warning":
                events.put(("warning", event.message))
            elif event.kind == "completed" and event.payload:
                final_result = event.payload
            elif event.kind == "failure":
                raise RuntimeError(event.message or "A validação final da subdivisão falhou.")
        if not final_result:
            raise RuntimeError("O algoritmo não retornou um evento de conclusão.")
        events.put(("done", final_result))
    except Exception as exc:
        events.put(("error", f"{exc}\n\n{traceback.format_exc()}"))


def _run_experiment_worker(events: queue.Queue[tuple[str, object]], parameters: dict) -> None:
    """Executa avaliação TCC fora da thread do Tkinter."""
    try:
        config = ExperimentConfig(
            input_path=parameters["input_path"], output_directory=parameters["output_directory"],
            cuts=tuple(parameters["experiment_cuts"]), repetitions=parameters["repetitions"],
            absorb_flag=parameters["absorb"], direction=parameters["direction"],
            tolerance=parameters["tolerance"], offset=parameters["offset"],
            scale_of=parameters["scale"], angle=parameters["angle"],
            area_strategy=parameters["area_strategy"], crs_policy=parameters["crs_policy"],
            orientation_strategy=parameters["orientation_strategy"], orientation_step=parameters["orientation_step"],
        )
        artifacts = run_experiment(
            config,
            progress=lambda completed, total, message: events.put(
                ("experiment_progress", {"completed": completed, "total": total, "message": message})
            ),
        )
        events.put(("experiment_done", {"output_directory": str(artifacts.output_directory), "summary": str(artifacts.summary_csv)}))
    except Exception as exc:
        events.put(("error", f"{exc}\n\n{traceback.format_exc()}"))


class PolygonSlicerApp:
    """Aplicação Tkinter; o processamento roda em uma thread para não travar a janela."""

    def __init__(self, root: Tk) -> None:
        self.root = root
        self.root.title("Divisor de Polígonos Geoespaciais")
        self.root.geometry("1180x760")
        self.root.minsize(940, 620)
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.worker: threading.Thread | None = None
        self._closing = False
        self._poll_after_id: str | None = None
        self.running = False
        self.input_geometry: dict | None = None
        self.output_geometry: dict | None = None
        self.progress_features: list[dict] = []
        self.input_area_m2: float | None = None
        self.input_crs = None
        self.generated_area_m2 = 0.0

        self.input_path = StringVar()
        self.output_path = StringVar()
        self.mode = StringVar(value=CUTMODE.Cuts.name)
        self.cuts = StringVar(value="4")
        self.area = StringVar(value="10000")
        self.direction = StringVar(value=next(iter(DIRECTIONS)))
        self.area_strategy = StringVar(value=next(iter(AREA_STRATEGIES)))
        self.crs_policy = StringVar(value=next(iter(CRS_POLICIES)))
        self.tolerance = StringVar(value="0.01")
        self.offset = StringVar(value="0")
        self.scale = StringVar(value="1.0")
        self.angle = DoubleVar(value=0.0)
        self.angle_text = StringVar(value="0°")
        self.absorb = BooleanVar(value=True)
        self.show_labels = BooleanVar(value=False)
        self.show_cut_line = BooleanVar(value=True)
        self.auto_orientation = BooleanVar(value=False)
        self.orientation_step = StringVar(value="10")
        self.experiment_cuts = StringVar(value="10, 50, 100")
        self.experiment_repetitions = StringVar(value="5")
        self.experiment_directory = StringVar()
        self.status = StringVar(value="Selecione uma camada geoespacial para começar.")
        self.area_summary = StringVar(value="Área: selecione uma camada para calcular.")

        self._configure_style()
        self._build_ui()
        self._update_mode_fields()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._poll_after_id = self.root.after(100, self._poll_events)

    def _configure_style(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Title.TLabel", font=("Segoe UI", 17, "bold"), foreground="#17324d")
        style.configure("Section.TLabelframe", padding=12)
        style.configure("Run.TButton", font=("Segoe UI", 10, "bold"), padding=(15, 9))

    def _build_ui(self) -> None:
        outer = ttk.Frame(self.root, padding=18)
        outer.pack(fill=BOTH, expand=True)
        ttk.Label(outer, text="Divisor de Polígonos", style="Title.TLabel").pack(anchor="w")
        ttk.Label(outer, text="Subdivida Polygon e MultiPolygon em partes de área semelhante.").pack(anchor="w", pady=(0, 12))

        body = ttk.PanedWindow(outer, orient="horizontal")
        body.pack(fill=BOTH, expand=True)
        controls_host = ttk.Frame(body, padding=(0, 0, 12, 0))
        preview = ttk.Frame(body)
        body.add(controls_host, weight=1)
        body.add(preview, weight=2)

        # O painel pode crescer com novos parâmetros. Mantê-lo em um Canvas
        # rolável impede que os botões de executar/salvar fiquem fora da janela
        # em telas menores ou com escala de fonte alta do Windows.
        self.controls_canvas = Canvas(controls_host, highlightthickness=0, borderwidth=0)
        controls_scrollbar = ttk.Scrollbar(controls_host, orient="vertical", command=self.controls_canvas.yview)
        self.controls_canvas.configure(yscrollcommand=controls_scrollbar.set)
        self.controls_canvas.pack(side=LEFT, fill=BOTH, expand=True)
        controls_scrollbar.pack(side=RIGHT, fill="y")
        controls = ttk.Frame(self.controls_canvas, padding=(0, 0, 12, 0))
        self._controls_window = self.controls_canvas.create_window((0, 0), window=controls, anchor="nw")
        controls.bind("<Configure>", self._update_controls_scrollregion)
        self.controls_canvas.bind("<Configure>", self._resize_controls_content)
        self.root.bind_all("<MouseWheel>", self._scroll_controls_on_wheel, add="+")

        files = ttk.Labelframe(controls, text="Dados", style="Section.TLabelframe")
        files.pack(fill="x", pady=(0, 10))
        self._path_row(files, "Entrada", self.input_path, self._choose_input, "Abrir…")
        self._path_row(files, "Saída", self.output_path, self._choose_output, "Salvar…")

        options = ttk.Labelframe(controls, text="Subdivisão", style="Section.TLabelframe")
        options.pack(fill="x", pady=(0, 10))
        ttk.Label(options, text="Modo").grid(row=0, column=0, sticky="w", pady=4)
        mode_box = ttk.Combobox(options, textvariable=self.mode, values=[CUTMODE.Cuts.name, CUTMODE.Area.name], state="readonly")
        mode_box.grid(row=0, column=1, sticky="ew", pady=4)
        mode_box.bind("<<ComboboxSelected>>", lambda _event: self._update_mode_fields())
        self.cuts_label = ttk.Label(options, text="Quantidade de partes")
        self.cuts_label.grid(row=1, column=0, sticky="w", pady=4)
        self.cuts_entry = ttk.Entry(options, textvariable=self.cuts)
        self.cuts_entry.grid(row=1, column=1, sticky="ew", pady=4)
        self.area_label = ttk.Label(options, text="Área-alvo (m²)")
        self.area_label.grid(row=2, column=0, sticky="w", pady=4)
        self.area_entry = ttk.Entry(options, textvariable=self.area)
        self.area_entry.grid(row=2, column=1, sticky="ew", pady=4)
        ttk.Label(options, text="Direção inicial").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Combobox(options, textvariable=self.direction, values=list(DIRECTIONS), state="readonly").grid(row=3, column=1, sticky="ew", pady=4)
        ttk.Checkbutton(options, text="Absorver área restante nas partes", variable=self.absorb).grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 2))
        ttk.Checkbutton(options, text="Mostrar área dentro de cada subdivisão", variable=self.show_labels, command=self._render_preview).grid(row=5, column=0, columnspan=2, sticky="w", pady=(2, 2))
        ttk.Checkbutton(options, text="Mostrar linha de rotação na prévia", variable=self.show_cut_line, command=self._render_preview).grid(row=6, column=0, columnspan=2, sticky="w", pady=(2, 2))
        ttk.Checkbutton(
            options,
            text="Otimizar direção e rotação automaticamente",
            variable=self.auto_orientation,
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=(6, 2))
        ttk.Label(options, text="Passo angular automático (°)").grid(row=8, column=0, sticky="w", pady=4)
        ttk.Entry(options, textvariable=self.orientation_step).grid(row=8, column=1, sticky="ew", pady=4)
        options.columnconfigure(1, weight=1)

        advanced = ttk.Labelframe(controls, text="Ajustes avançados", style="Section.TLabelframe")
        advanced.pack(fill="x", pady=(0, 10))
        for row, (label, variable) in enumerate((("Tolerância (m²)", self.tolerance), ("Offset (m²)", self.offset), ("Escala", self.scale))):
            ttk.Label(advanced, text=label).grid(row=row, column=0, sticky="w", pady=3)
            ttk.Entry(advanced, textvariable=variable).grid(row=row, column=1, sticky="ew", pady=3)
        ttk.Label(advanced, text="Rotação").grid(row=3, column=0, sticky="w", pady=3)
        angle_control = ttk.Frame(advanced)
        angle_control.grid(row=3, column=1, sticky="ew", pady=3)
        ttk.Scale(angle_control, from_=-180, to=180, variable=self.angle, command=self._update_angle_text).pack(side=LEFT, fill="x", expand=True)
        ttk.Label(angle_control, textvariable=self.angle_text, width=6, anchor="e").pack(side=RIGHT, padx=(6, 0))
        ttk.Label(advanced, text="Avaliação de área").grid(row=4, column=0, sticky="w", pady=3)
        ttk.Combobox(advanced, textvariable=self.area_strategy, values=list(AREA_STRATEGIES), state="readonly").grid(row=4, column=1, sticky="ew", pady=3)
        ttk.Label(advanced, text="CRS de processamento").grid(row=5, column=0, sticky="w", pady=3)
        ttk.Combobox(advanced, textvariable=self.crs_policy, values=list(CRS_POLICIES), state="readonly").grid(row=5, column=1, sticky="ew", pady=3)
        advanced.columnconfigure(1, weight=1)

        experiment = ttk.Labelframe(controls, text="Avaliação experimental (TCC)", style="Section.TLabelframe")
        experiment.pack(fill="x", pady=(0, 10))
        ttk.Label(experiment, text="Parcelas por cenário").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(experiment, textvariable=self.experiment_cuts).grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Label(experiment, text="Repetições").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(experiment, textvariable=self.experiment_repetitions).grid(row=1, column=1, sticky="ew", pady=3)
        ttk.Label(experiment, text="Pasta de exportação").grid(row=2, column=0, sticky="w", pady=3)
        output_row = ttk.Frame(experiment)
        output_row.grid(row=2, column=1, sticky="ew", pady=3)
        ttk.Entry(output_row, textvariable=self.experiment_directory).pack(side=LEFT, fill="x", expand=True)
        ttk.Button(output_row, text="Pasta…", command=self._choose_experiment_directory).pack(side=RIGHT, padx=(5, 0))
        ttk.Label(
            experiment,
            text="Exporta CSV, metadados, GeoJSONs e gráficos. O tempo exclui importação e renderização.",
            wraplength=390,
            justify=LEFT,
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(5, 7))
        self.experiment_button = ttk.Button(experiment, text="Executar avaliação experimental", command=self._start_experiment)
        self.experiment_button.grid(row=4, column=0, columnspan=2, sticky="ew")
        experiment.columnconfigure(1, weight=1)

        self.run_button = ttk.Button(controls, text="Subdividir polígono", style="Run.TButton", command=self._start)
        self.run_button.pack(fill="x", pady=(2, 8))
        self.save_button = ttk.Button(controls, text="Salvar resultado GeoJSON", command=self._save_result, state="disabled")
        self.save_button.pack(fill="x", pady=(0, 8))
        self.progress = ttk.Progressbar(controls, mode="indeterminate")
        self.progress.pack(fill="x")
        ttk.Label(controls, textvariable=self.status, wraplength=315, justify=LEFT).pack(fill="x", pady=(9, 0))

        ttk.Label(preview, text="Prévia", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        ttk.Label(preview, textvariable=self.area_summary, foreground="#284b63").pack(anchor="w", pady=(2, 0))
        self.canvas = ttk.Label(preview, text="A prévia da entrada e do resultado aparecerá aqui.", anchor="center", relief="solid", foreground="#52616b")
        self.canvas.pack(fill=BOTH, expand=True, pady=(5, 10))
        ttk.Label(preview, text="Registro").pack(anchor="w")
        self.log = ScrolledText(preview, height=10, font=("Cascadia Mono", 9), state="disabled")
        self.log.pack(fill="x")

    def _update_controls_scrollregion(self, _event=None) -> None:
        self.controls_canvas.configure(scrollregion=self.controls_canvas.bbox("all"))

    def _resize_controls_content(self, event) -> None:
        self.controls_canvas.itemconfigure(self._controls_window, width=event.width)

    def _scroll_controls_on_wheel(self, event) -> None:
        """Rola controles somente se o ponteiro estiver sobre esse painel."""
        widget = self.root.winfo_containing(event.x_root, event.y_root)
        while widget is not None:
            if widget == self.controls_canvas:
                steps = -int(event.delta / 120) if event.delta else 0
                if steps:
                    self.controls_canvas.yview_scroll(steps, "units")
                return
            widget = widget.master

    def _path_row(self, parent: ttk.Widget, label: str, variable: StringVar, command, button: str) -> None:
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text=label, width=8).pack(side=LEFT)
        ttk.Entry(row, textvariable=variable).pack(side=LEFT, fill="x", expand=True, padx=(0, 5))
        ttk.Button(row, text=button, command=command).pack(side=RIGHT)

    def _update_mode_fields(self) -> None:
        is_cuts = self.mode.get() == CUTMODE.Cuts.name
        self.cuts_entry.configure(state="normal" if is_cuts else "disabled")
        self.area_entry.configure(state="disabled" if is_cuts else "normal")

    def _update_angle_text(self, _value: str | None = None) -> None:
        self.angle_text.set(f"{self.angle.get():.0f}°")
        if self.input_geometry:
            self._render_preview()

    def _choose_input(self) -> None:
        selected = filedialog.askopenfilename(title="Abrir camada geoespacial", filetypes=[("Camadas geoespaciais", "*.geojson *.json *.gpkg *.shp"), ("Todos os arquivos", "*.*")])
        if selected:
            self.input_path.set(selected)
            default_output = str(Path(selected).with_name(Path(selected).stem + "_subdividido.geojson"))
            self.output_path.set(default_output)
            self.experiment_directory.set(str(Path(selected).with_name(Path(selected).stem + "_experimentos")))
            self._load_input_preview(selected)

    def _choose_output(self) -> None:
        selected = filedialog.asksaveasfilename(title="Salvar resultado", defaultextension=".geojson", filetypes=[("GeoJSON", "*.geojson"), ("JSON", "*.json")])
        if selected:
            self.output_path.set(selected)

    def _choose_experiment_directory(self) -> None:
        selected = filedialog.askdirectory(title="Pasta para exportar a avaliação experimental")
        if selected:
            self.experiment_directory.set(selected)

    def _load_input_preview(self, path: str) -> None:
        try:
            gdf = gpd.read_file(path)
            if gdf.empty:
                raise ValueError("A camada não possui geometrias.")
            self.input_geometry = json.loads(gdf.to_json())
            metric_gdf = gdf
            if gdf.crs is None:
                raise ValueError("A camada não possui CRS. Defina o sistema de referência antes de usá-la.")
            self.input_crs = gdf.crs
            if gdf.crs.is_geographic:
                metric_gdf = gdf.to_crs(gdf.estimate_utm_crs())
            self.input_area_m2 = float(metric_gdf.geometry.area.sum())
            self.progress_features = []
            self.generated_area_m2 = 0.0
            self._render_preview()
            self.status.set(f"Entrada carregada: {len(gdf)} feição(ões).")
        except Exception as exc:
            self.input_geometry = None
            self.status.set("Não foi possível ler a camada selecionada.")
            messagebox.showerror("Erro ao abrir", str(exc))

    def _parse_parameters(self) -> dict:
        if not Path(self.input_path.get()).is_file():
            raise ValueError("Selecione um arquivo de entrada existente.")
        values = {"tolerance": float(self.tolerance.get()), "offset": float(self.offset.get()), "scale": float(self.scale.get()), "angle": float(self.angle.get())}
        if values["tolerance"] <= 0 or values["scale"] <= 0:
            raise ValueError("Tolerância e escala devem ser maiores que zero.")
        if self.mode.get() == CUTMODE.Cuts.name:
            values["cuts"] = int(self.cuts.get())
            if values["cuts"] < 1:
                raise ValueError("A quantidade de partes deve ser ao menos 1.")
            values["area"] = 1.0
        else:
            values["area"] = float(self.area.get())
            if values["area"] <= 0:
                raise ValueError("A área-alvo deve ser maior que zero.")
            values["cuts"] = 1
        values["orientation_step"] = float(self.orientation_step.get())
        if not 0 < values["orientation_step"] <= 90:
            raise ValueError("O passo angular automático deve estar entre 0 e 90 graus.")
        return values

    def _parse_experiment_parameters(self) -> dict:
        values = self._parse_parameters()
        try:
            scenarios = tuple(sorted({int(value.strip()) for value in self.experiment_cuts.get().split(",") if value.strip()}))
            repetitions = int(self.experiment_repetitions.get())
        except ValueError as exc:
            raise ValueError("Informe parcelas por cenário como, por exemplo, 10, 50, 100 e uma quantidade inteira de repetições.") from exc
        if not scenarios or any(value < 1 for value in scenarios):
            raise ValueError("Cada cenário deve solicitar ao menos uma parcela.")
        if repetitions < 1:
            raise ValueError("A quantidade de repetições deve ser ao menos 1.")
        directory = self.experiment_directory.get().strip()
        if not directory:
            directory = str(Path(self.input_path.get()).with_name(Path(self.input_path.get()).stem + "_experimentos"))
        return {**values, "experiment_cuts": scenarios, "repetitions": repetitions, "output_directory": directory}

    def _start(self) -> None:
        if self.running:
            return
        try:
            parameters = self._parse_parameters()
        except ValueError as exc:
            messagebox.showwarning("Parâmetros inválidos", str(exc))
            return
        self.running = True
        self.output_geometry = None
        self.progress_features = []
        self.generated_area_m2 = 0.0
        self.save_button.configure(state="disabled")
        self.run_button.configure(state="disabled")
        self.experiment_button.configure(state="disabled")
        self.progress.start(12)
        self.status.set("Processando a subdivisão…")
        self._write_log("Iniciando processamento.\n")
        configuration = {
            **parameters,
            "input_path": self.input_path.get(),
            "output_path": self.output_path.get(),
            "absorb": self.absorb.get(),
            "direction": DIRECTIONS[self.direction.get()],
            "mode": self.mode.get(),
            "area_strategy": AREA_STRATEGIES[self.area_strategy.get()],
            "crs_policy": CRS_POLICIES[self.crs_policy.get()],
            "orientation_strategy": "auto" if self.auto_orientation.get() else "manual",
            "orientation_step": parameters["orientation_step"],
        }
        self.worker = threading.Thread(target=_run_slicer_worker, args=(self.events, configuration), daemon=True)
        self.worker.start()

    def _start_experiment(self) -> None:
        if self.running:
            return
        try:
            parameters = self._parse_experiment_parameters()
        except ValueError as exc:
            messagebox.showwarning("Parâmetros experimentais inválidos", str(exc))
            return
        self.running = True
        self.run_button.configure(state="disabled")
        self.experiment_button.configure(state="disabled")
        self.save_button.configure(state="disabled")
        self.progress.start(12)
        self.status.set("Executando avaliação experimental…")
        self._write_log(
            f"Avaliação experimental iniciada: cenários={parameters['experiment_cuts']}, repetições={parameters['repetitions']}.\n"
        )
        configuration = {
            **parameters,
            "input_path": self.input_path.get(),
            "absorb": self.absorb.get(),
            "direction": DIRECTIONS[self.direction.get()],
            "area_strategy": AREA_STRATEGIES[self.area_strategy.get()],
            "crs_policy": CRS_POLICIES[self.crs_policy.get()],
            "orientation_strategy": "auto" if self.auto_orientation.get() else "manual",
        }
        self.worker = threading.Thread(target=_run_experiment_worker, args=(self.events, configuration), daemon=True)
        self.worker.start()

    def _poll_events(self) -> None:
        """Consome yields em pequenos lotes sem bloquear o loop do Tk.

        A prévia é redesenhada, no máximo, uma vez por ciclo.  Isso mantém a
        apresentação incremental, mas evita refazer um gráfico completo para
        cada evento quando o algoritmo produz parcelas rapidamente.
        """
        if self._closing:
            return
        redraw = False
        completed = False
        try:
            for _ in range(3):
                event, payload = self.events.get_nowait()
                if event == "part":
                    for feature in payload.get("geojson", {}).get("features", []):
                        feature = dict(feature)
                        feature["properties"] = {**feature.get("properties", {}), "_slice_area_m2": float(payload.get("m2", 0))}
                        self.progress_features.append(feature)
                    self.generated_area_m2 += float(payload.get("m2", 0))
                    self.status.set(f"Processando… {len(self.progress_features)} parte(s) gerada(s).")
                    self._write_log(f"Parte {len(self.progress_features)} gerada (área: {payload.get('m2', 0):,.2f} m²)\n")
                    redraw = True
                elif event == "progress":
                    self.status.set(f"Processando… {int(payload)} parte(s) emitida(s).")
                elif event == "warning":
                    self._write_log(f"Aviso: {payload}\n")
                elif event == "experiment_progress":
                    self.status.set(f"Avaliação experimental… {payload['completed']}/{payload['total']} execuções.")
                    self._write_log(payload["message"] + "\n")
                elif event == "experiment_done":
                    self._finish(True)
                    self.save_button.configure(state="disabled")
                    self.status.set(f"Avaliação concluída. Arquivos exportados em: {payload['output_directory']}")
                    self._write_log(f"Avaliação concluída. Resumo CSV: {payload['summary']}\n")
                    messagebox.showinfo("Avaliação experimental concluída", f"Arquivos exportados em:\n{payload['output_directory']}")
                elif event == "done":
                    self.output_geometry = payload["geojson"]  # Mantido em memória; só é gravado pelo botão Salvar.
                    self.generated_area_m2 = float(payload.get("m2", self.generated_area_m2))
                    redraw = True
                    completed = True
                elif event == "error":
                    self._write_log(str(payload))
                    self._finish(False)
                    messagebox.showerror("Erro na subdivisão", str(payload).split("\n\n")[0])
        except queue.Empty:
            pass
        if redraw:
            self._render_preview()
        if completed:
            self._finish(True)
        if not self._closing:
            self._poll_after_id = self.root.after(65, self._poll_events)

    def _on_close(self) -> None:
        """Destrói recursos visuais na thread principal.

        O worker não mantém referência à aplicação/Tk; ele pode terminar em
        segundo plano sem executar destrutores Tkinter na thread errada.
        """
        self._closing = True
        if self._poll_after_id:
            try:
                self.root.after_cancel(self._poll_after_id)
            except Exception:
                pass
        # O PhotoImage e as variáveis Tk precisam ser liberados enquanto a
        # mainloop ainda pertence a esta thread.  Caso contrário, seus
        # destrutores podem ser executados no encerramento do interpretador e
        # produzir ``Tcl_AsyncDelete ... wrong thread``.
        try:
            self.canvas.configure(image="")
            self.canvas.image = None
            self.root.update_idletasks()
        except Exception:
            pass
        for name in (
            "input_path", "output_path", "mode", "cuts", "area", "direction",
            "area_strategy", "crs_policy", "tolerance", "offset", "scale",
            "angle", "angle_text", "absorb", "show_labels", "show_cut_line",
            "auto_orientation", "orientation_step", "experiment_cuts", "experiment_repetitions",
            "experiment_directory", "status", "area_summary",
        ):
            setattr(self, name, None)
        self.root.destroy()

    def _finish(self, success: bool) -> None:
        self.running = False
        self.progress.stop()
        self.run_button.configure(state="normal")
        self.experiment_button.configure(state="normal")
        if success:
            self.save_button.configure(state="normal")
            self.status.set("Concluído. O resultado está na prévia; clique em “Salvar resultado GeoJSON” para gravá-lo.")
            self._write_log("\nConcluído com sucesso. Resultado ainda não foi salvo.\n")
        else:
            self.status.set("O processamento terminou com erro. Consulte o registro.")

    def _write_log(self, content: str) -> None:
        self.log.configure(state="normal")
        self.log.insert(END, content)
        self.log.see(END)
        self.log.configure(state="disabled")

    def _save_result(self) -> None:
        if not self.output_geometry:
            return
        output_path = self.output_path.get().strip()
        if not output_path:
            self._choose_output()
            output_path = self.output_path.get().strip()
        if not output_path:
            return
        try:
            with open(output_path, "w", encoding="utf-8") as output:
                json.dump(self.output_geometry, output, ensure_ascii=False, indent=2)
            self.status.set(f"Resultado salvo em: {output_path}")
            self._write_log(f"Resultado salvo em: {output_path}\n")
        except OSError as exc:
            messagebox.showerror("Erro ao salvar", str(exc))

    def _render_preview(self) -> None:
        """Gera uma prévia PNG simples; evita depender de um visualizador GIS externo."""
        try:
            # Não usar pyplot aqui: dependendo do backend configurado no
            # ambiente, pyplot inicializa recursos Tk globais que sobrevivem
            # à janela e acabam sendo destruídos pela thread errada.
            figure = Figure(figsize=(7.1, 5.4), dpi=110)
            axis = figure.add_subplot(111)
            input_gdf = None
            if self.input_geometry:
                input_gdf = gpd.GeoDataFrame.from_features(self.input_geometry["features"])
                input_gdf.plot(ax=axis, facecolor="#bed8e8", edgecolor="#28536b", alpha=.55, linewidth=.9)
            # Ao concluir, a geometria consolidada contém também a última
            # parcela, que não existe nos yields incrementais do núcleo legado.
            displayed_result = self.output_geometry or (
                {"type": "FeatureCollection", "features": self.progress_features} if self.progress_features else None
            )
            displayed_count = 0
            if displayed_result:
                result_gdf = gpd.GeoDataFrame.from_features(displayed_result["features"]).explode(index_parts=False).reset_index(drop=True)
                displayed_count = len(result_gdf)
                metric_areas = [None] * displayed_count
                if self.input_crs is not None and not result_gdf.empty:
                    metric_result = result_gdf.set_crs(self.input_crs, allow_override=True)
                    if metric_result.crs.is_geographic:
                        metric_result = metric_result.to_crs(metric_result.estimate_utm_crs())
                    metric_areas = list(metric_result.geometry.area)
                # A paleta turbo mantém saturação alta mesmo com muitas subdivisões.
                colors = colormaps["turbo"]
                color_count = max(len(result_gdf) - 1, 1)
                for index, row in result_gdf.iterrows():
                    color = colors(index / color_count)
                    gpd.GeoSeries([row.geometry]).plot(ax=axis, facecolor=color, edgecolor="#20242a", alpha=.88, linewidth=1.1)
                    if self.show_labels.get():
                        point = row.geometry.representative_point()
                        area_m2 = row.get("_slice_area_m2", metric_areas[index])
                        label = f"{area_m2:,.0f} m²" if area_m2 is not None else f"Parte {index + 1}"
                        axis.annotate(label, (point.x, point.y), ha="center", va="center", fontsize=7, fontweight="bold", bbox={"facecolor": "white", "alpha": .75, "edgecolor": "none", "pad": 1.5})
                title = "Resultado da subdivisão"
            else:
                title = "Geometria de entrada"
            if input_gdf is not None and self.show_cut_line.get():
                self._draw_cut_direction(axis, input_gdf.geometry.union_all())
            axis.set_title(title, loc="left", fontweight="bold")
            axis.set_aspect("equal", adjustable="datalim")
            axis.grid(alpha=.2)
            figure.tight_layout()
            canvas = FigureCanvasAgg(figure)
            canvas.draw()
            image = Image.frombytes("RGBA", canvas.get_width_height(), canvas.buffer_rgba())
            photo = ImageTk.PhotoImage(image, master=self.root)
            self.canvas.configure(image=photo, text="")
            self.canvas.image = photo
            generated_text = f" | Partes geradas: {displayed_count} — {self.generated_area_m2:,.2f} m²" if displayed_count else ""
            input_text = f"Área original: {self.input_area_m2:,.2f} m²" if self.input_area_m2 is not None else "Área original: indisponível"
            self.area_summary.set(input_text + generated_text)
        except Exception as exc:
            self._write_log(f"Não foi possível gerar a prévia: {exc}\n")

    def _draw_cut_direction(self, axis, geometry) -> None:
        """Desenha no centro do polígono a linha pontilhada da rotação selecionada."""
        x_min, y_min, x_max, y_max = geometry.bounds
        direction = DIRECTIONS[self.direction.get()]
        angle = math.radians(self.angle.get())
        base_x, base_y = (1, 0) if direction < 2 else (0, 1)
        vector_x = base_x * math.cos(angle) - base_y * math.sin(angle)
        vector_y = base_x * math.sin(angle) + base_y * math.cos(angle)
        if direction in (1, 3):
            vector_x, vector_y = -vector_x, -vector_y
        center = geometry.centroid
        center_x, center_y = center.x, center.y
        length = math.hypot(x_max - x_min, y_max - y_min) * .62
        start = (center_x - vector_x * length, center_y - vector_y * length)
        end = (center_x + vector_x * length, center_y + vector_y * length)
        # Faixa branca sob o traço evita que a linha se perca entre cores intensas.
        # scalex/scaley evitam que a linha altere os limites ou o zoom da prévia.
        axis.plot((start[0], end[0]), (start[1], end[1]), color="white", linewidth=4.6, solid_capstyle="round", zorder=20, scalex=False, scaley=False)
        axis.plot((start[0], end[0]), (start[1], end[1]), color="#5b138f", linewidth=2.4, linestyle=(0, (2, 3)), solid_capstyle="round", zorder=21, scalex=False, scaley=False)


def main() -> None:
    root = Tk()
    PolygonSlicerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()

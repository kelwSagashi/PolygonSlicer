# Polygon Slicer

Biblioteca Python e aplicação desktop para subdivisão geoespacial de `Polygon`
e `MultiPolygon` em parcelas de área semelhante. O projeto foi desenvolvido
para apoiar o Trabalho de Conclusão de Curso **Projeto e Análise de um Algoritmo
de Subdivisão Geoespacial para Aplicações em Inventários Florestais**.

## Autoria e origem

**Autor da implementação, adaptações e interface:** Kelwp. Para citações
acadêmicas ou distribuição pública, substitua esta identificação pelo nome
completo do autor.

O algoritmo principal foi inspirado e adaptado a partir do **RFCL-PolygonDivider**
de Jonathan Huck. A implementação deste repositório é independente do QGIS:
ela utiliza principalmente Shapely, GeoPandas, Fiona e PyProj, inclui uma
interface Tkinter e introduz normalização geométrica, validação topológica,
estratégias configuráveis de cálculo de área, geração incremental, avaliação
experimental e busca automática de orientação.

Este projeto não é o plugin oficial do QGIS nem é mantido por Jonathan Huck.
O código legado de referência foi preservado para caracterização e comparação;
a V2 é a implementação utilizada pela aplicação desktop.

## Algoritmo principal

O ponto de entrada recomendado é:

```python
from polygon_slicer.algorithms.rectangular.stacked_improved import (
    StackedPolygonSlicerManagerV2,
)
```

O algoritmo é composto por:

- `src/polygon_slicer/algorithms/rectangular/stacked_improved.py` — API pública
  V2, leitura geoespacial, CRS, normalização, alocação entre componentes,
  transformações, validação e serialização;
- `src/polygon_slicer/algorithms/rectangular/stacked_v2_core.py` — núcleo do
  fatiamento empilhado, cortes transversais, Brent-Dekker, resíduos e
  conectividade;
- `src/polygon_slicer/algorithms/rectangular/stacked.py` — adaptação legada,
  preservada como referência histórica e de caracterização, sem ser o núcleo
  utilizado pela V2.

O fluxo principal aceita modo por quantidade de parcelas ou por área-alvo,
quatro direções de corte, absorção/preservação de sobras, escala, rotação,
transformação de CRS e `yield` incremental. A V2 também oferece estratégias de
avaliação de área `split`, `half_plane` e `precomputed`, além de orientação
automática opcional baseada em área, regularidade, compacidade e fragmentação.

## Outras formas de subdivisão presentes

Além do fatiamento empilhado, o repositório mantém implementações alternativas,
úteis para estudo e prototipagem. Elas não são expostas pela interface desktop
como algoritmo principal.

| Implementação | Local | Estratégia | Observação |
| --- | --- | --- | --- |
| Grade regular | `algorithms/grid.py` | Cria uma grade retangular no envelope da geometria e intersecta cada célula com o polígono. | Adequada para malhas com número de colunas e linhas previamente definido. |
| Corte ortogonal pelo centróide | `algorithms/rectangular/centroid.py` | Escolhe um eixo conforme a extensão do polígono e realiza divisões ortogonais recorrentes no centróide. | Implementação simples para geometrias representadas por coordenadas. |
| Colmeia / Voronoi | `algorithms/honeycomb.py` | Gera pontos aleatórios, agrupa-os com K-Means, obtém centróides e usa um diagrama de Voronoi recortado pela área. | Experimental e estocástica; requer `scikit-learn` para uso direto. |

## Recursos da aplicação

- Importação de GeoJSON, Shapefile e GeoPackage com CRS definido;
- visualização incremental das parcelas geradas e áreas opcionais no mapa;
- linha pontilhada para prévia da direção/rotação do corte;
- seleção de estratégia de avaliação de área e CRS de processamento;
- busca automática de orientação de corte por grade angular;
- exportação manual do resultado em GeoJSON;
- modo de avaliação experimental para TCC, com CSVs, metadados, GeoJSONs,
  gráficos PNG e relatório Markdown.

## Instalação e execução

Recomenda-se Python 3.10 ou superior.

```powershell
python -m pip install -r requirements.txt
python polygon_slicer_app.py
```

Como pacote instalável:

```powershell
python -m pip install -e .
polygon-slicer
```

Para gerar o executável no Windows, execute `build_windows_executable.bat`. O
arquivo resultante é criado em `dist/DivisorDePoligonos.exe`.

> As áreas são calculadas em CRS projetado. Dados em latitude/longitude são
> transformados pela V2 para UTM automático ou LAEA local, conforme a opção
> selecionada. Para áreas extensas ou que cruzam zonas, informe um CRS de
> processamento apropriado.

## Avaliação experimental

Depois de carregar uma geometria, use a seção **Avaliação experimental (TCC)**
da interface para configurar quantidades de parcelas, repetições e a pasta de
exportação. O modo gera, entre outros artefatos:

- `execucoes.csv` e `resumo.csv`;
- `caracteristicas_geometria.csv`;
- `metadados_experimento.json` e `requirements-experimento.txt`;
- figuras da entrada, das subdivisões, das métricas de área e do tempo;
- `relatorio_tcc.md` como texto de apoio para documentação dos procedimentos.

Consulte [docs/experimental-test-mode.md](docs/experimental-test-mode.md) para
o protocolo, as métricas e a interpretação dos resultados.

## Estrutura do projeto

```text
src/polygon_slicer/
├── gui.py                              # Interface desktop Tkinter
├── experiments.py                      # Avaliação experimental e exportação
└── algorithms/
    ├── rectangular/
    │   ├── stacked.py                   # Referência legada
    │   ├── stacked_v2_core.py           # Núcleo principal V2
    │   ├── stacked_improved.py          # Gerenciador e API principal V2
    │   └── centroid.py                  # Corte ortogonal pelo centróide
    ├── grid.py                          # Subdivisão em grade
    └── honeycomb.py                     # Abordagem Voronoi/colmeia
tests/                                   # Testes automatizados pytest
benchmarks/                              # Benchmarks reprodutíveis
docs/                                    # Decisões técnicas e documentação
```

## Documentação técnica

- [Fase 1 — normalização e segurança geométrica](docs/phase-1.md)
- [Fase 2 — resíduos, tolerâncias e componentes](docs/phase-2.md)
- [Fase 3 — estratégias de avaliação de área](docs/phase-3.md)
- [Fase 4 — API, eventos e CRS](docs/phase-4.md)
- [Fase 5 — avaliação experimental e limites](docs/phase-5.md)
- [Fase 6 — consistência da V2](docs/phase-6-completion.md)
- [Fase 7 — otimização automática de orientação](docs/phase-7-orientation-optimization.md)

## Referências

HUCK, J. *RFCL-PolygonDivider*. 2017. Repositório de código. Disponível em:
<https://github.com/jonnyhuck/RFCL-PolygonDivider>. Acesso em: 15 dez. 2025.

HUCK, J. The QGIS Polygon Divider: Polygon partition into an irregular equal
area grid. *Environment and Planning B: Urban Analytics and City Science*,
v. 53, n. 3, p. 507–515, 2026.

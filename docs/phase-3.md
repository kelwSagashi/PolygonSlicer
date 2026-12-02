# Fase 3 — Avaliação de área e desempenho

## Problema identificado

Na implementação legada, cada avaliação de `getSliceArea()` chamava
`splitPoly()`. Portanto, durante a busca de Brent uma única coordenada de corte
implicava corte geométrico, classificação de fragmentos, análise de contiguidade
e, em alguns casos, união de geometrias. Esse custo era repetido antes de existir
uma coordenada de corte escolhida.

## Núcleo V2 independente

O primeiro protótipo da V2 ainda herdava de `StackedPolygonSlicer` e, portanto,
usava o `run()` e Brent legados. Isso era insuficiente para uma evolução real do
algoritmo. O núcleo foi migrado para
`algorithms/rectangular/stacked_v2_core.py`: ele não importa nem herda o
fatiador legado. A fachada pública `StackedPolygonSlicerV2` mantém a assinatura
baseada em camada por compatibilidade, mas encaminha a geometria para esse novo
núcleo. O gerenciador V2 também o utiliza diretamente.

O novo núcleo preserva a estrutura do Polygon Divider — fatia principal na
direção escolhida, seguida de cortes transversais na fatia — e implementa a
busca de coordenada com tolerâncias separadas. A cópia legada permanece em
`stacked.py`, intacta e utilizável para comparação experimental.

## Alteração realizada

`StackedPolygonSlicerV2` e `StackedPolygonSlicerManagerV2` recebem
`area_strategy` e preservam `"split"` como padrão. As opções disponíveis são:

| Estratégia | Implementação | Semântica |
|---|---|---|
| `split` | `SplitAreaEvaluator` | Estratégia histórica: mede a área do `chip` produzido por `splitPoly()`. |
| `half_plane` | `HalfPlaneAreaEvaluator` | Intersecta a geometria com o semiplano delimitado pela coordenada de corte. |
| `precomputed` | `PrecomputedAreaEvaluator` | Pré-calcula uma integral quadrática por intervalo entre eventos de vértices. |

O semiplano é construído a partir dos limites da própria geometria, sem uma
extensão fixa arbitrária. Anéis interiores participam naturalmente da operação
de interseção.

Há um cache LRU limitado por `area_cache_size` (512 por padrão). A chave inclui a
identidade da geometria residual, orientação e todos os parâmetros do corte; uma
geometria residual criada após um corte possui nova identidade e não reaproveita
resultado de outra geometria. Os modelos pré-computados também usam LRU limitado;
portanto não crescem indefinidamente em uma execução com muitas parcelas.

## Decisão de compatibilidade

Em polígonos côncavos, `half_plane` pode incluir vários componentes
desconectados do mesmo lado do corte. Isso não é necessariamente equivalente ao
`chip` selecionado historicamente por `splitPoly()`. Por essa razão, `split`
continua sendo a estratégia padrão efetivamente encaminhada pelo gerenciador, e
as duas alternativas são opt-in. A escolha
deve ser comparada nos benchmarks para cada classe de geometria.

## Área acumulada pré-computada

Em cada intervalo aberto entre duas coordenadas consecutivas dos vértices, uma
reta vertical (ou horizontal) não passa por vértices. A ordenação das
interseções com os anéis fica constante nesse intervalo. Cada interseção é uma
função linear da coordenada de corte; assim, a largura da seção é
`m * c + b` e a área acumulada é:

\[
A(c) = A(c_0) + \frac{m}{2}(c^2-c_0^2) + b(c-c_0).
\]

Exteriores são somados e interiores são subtraídos. A implementação constrói
esse modelo para cada identidade de geometria residual e orientação, incluindo
componentes desconectados. As consultas seguintes não criam caixas, não fazem
interseção Shapely e não usam amostragem. Testes com buracos, componentes
desconectados, ambas as orientações e os dois sentidos comparam a resposta à
interseção exata por semiplano.

## Medição reproduzível

Execute, a partir da raiz do projeto:

```powershell
python benchmarks/benchmark_area_evaluators.py --repetitions 5 --cuts 12
```

Para incluir também a referência legada sem modificá-la:

```powershell
python benchmarks/benchmark_area_evaluators.py --repetitions 5 --cuts 12 --include-legacy
```

O resultado em `benchmarks/results/area-evaluators.json` armazena amostras e
média, desvio padrão, mínimo e máximo para tempo total, tempo de avaliação de
área, número de avaliações, operações geométricas, construção de índices,
acertos de cache, pico de memória Python, quantidade de parcelas e erro
topológico. Ele cobre quadrado, polígono côncavo com buraco e multipolígono
desconectado. O pico é obtido por `tracemalloc`, portanto não representa toda a
memória nativa usada por GEOS.

## Verificação desta fase

Os testes automatizados verificam equivalência entre `split` e `half_plane` em
retângulos, preservação de buracos na integral por semiplano, funcionamento e
limite do cache, eventos de vértices e métricas expostas pelo gerenciador. Não é
feita alegação de ganho de desempenho sem consultar o JSON de uma execução no
ambiente-alvo.

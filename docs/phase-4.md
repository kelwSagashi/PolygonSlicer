# Fase 4 — API incremental, diagnóstico e CRS

## Eventos incrementais

`StackedPolygonSlicerManagerV2.run()` permanece compatível e continua a
produzir JSON por `yield`. A nova `run_events()` produz objetos `SlicerEvent`
com tipos explícitos:

- `part`: uma parcela incremental, com o JSON compatível em `payload`;
- `progress`: emitido após cada parcela;
- `warning`: diagnóstico consolidado sem interromper necessariamente o corte;
- `failure`: conclusão sem sucesso;
- `completed`: conclusão bem-sucedida.

Assim, um consumidor não interpreta o evento consolidado como uma parcela
adicional. `accumulate_results=False` impede o gerenciador V2 de reter cópias
das parcelas já emitidas em `manager.geometries`; a lista mínima necessária para
validação e consolidação ainda é mantida durante a execução. Essa opção não faz
alegação de memória constante.

## Erros, parâmetros e logging

As exceções específicas permanecem programáticas (`GeometryNormalizationError`,
`AllocationError`, `TransformParameterError`, `TopologyError`,
`AreaEvaluationError`, `CutSearchError` e `CutTopologyError`). `CutSearchError`
carrega o status da busca (`invalid_interval`, `not_bracketed`,
`constant_area` ou `non_convergence`), sem usar `False` para uma coordenada que
pode legitimamente ser zero. A V2 valida estratégias, cache, tolerâncias e política
de CRS antes do processamento e registra a preparação por `logging`, em vez de
suprimir exceções inesperadas. O módulo legado foi preservado como referência e
ainda contém suas mensagens históricas em `print()`.

## CRS e sequência de transformações

O pipeline V2 é: CRS original → CRS de processamento → normalização → origem
global → escala → rotação → particionamento → inversão de rotação/escala → CRS
original → serialização. A área-alvo, o `offset` e a tolerância absoluta de área
são convertidos por `s²` no espaço escalado; tolerâncias de coordenada e de
fronteira são convertidas pelo fator `s`. No modo `Cuts`, `offset` é adicionado
à área-alvo de cada parcela, como no comportamento histórico.

O parâmetro `require_connected=True` permite transformar uma parcela multipartes
em falha explícita, em vez de a emitir silenciosamente. A validação também
registra quantidade esperada/gerada, maior desvio em relação à área-alvo e número
de parcelas desconectadas.

`crs_policy` oferece:

- `auto_utm` (padrão): estima UTM quando a entrada é geográfica;
- `local_equal_area`: cria uma LAEA centrada no centróide geográfico da entrada;
- `explicit`: exige `processing_crs` fornecido pela aplicação.

UTM é uma projeção métrica local, não equivalente em área. LAEA local é uma
alternativa para priorizar áreas em extensões locais; geometrias muito grandes
ou que cruzam zonas exigem um CRS de processamento escolhido explicitamente.

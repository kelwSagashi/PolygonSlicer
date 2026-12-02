# Fase 5 — Avaliação experimental e limites

## Protocolo reproduzível

Use o benchmark com ao menos cinco repetições, registrando ambiente Python,
versões de Shapely/GEOS e parâmetros de corte junto ao JSON:

```powershell
python benchmarks/benchmark_area_evaluators.py --repetitions 5 --cuts 12 --include-legacy
```

O script compara `split`, `half_plane`, `precomputed` e, opcionalmente, a
referência legada. Para cada cenário, registra tempo total, tempo exclusivo da
avaliação, número de avaliações, operações geométricas, construção de índice,
cache, pico de memória Python, parcelas, sucesso, erro e erro topológico.

## Interpretação

Compare média e desvio padrão, não uma única execução. `half_plane` e
`precomputed` não devem ser declaradas substitutas sem verificar as diferenças
semânticas em polígonos côncavos. A referência legada não possui validação
topológica nem contadores internos comparáveis; por isso seus campos ausentes
são `null`, e não zeros.

## Resultado registrado

O arquivo versionado `benchmarks/results/area-evaluators.json` foi gerado com
cinco repetições, 12 parcelas solicitadas e inclusão do legado. Nos três casos
controlados (quadrado, côncavo com buraco e multipolígono desconectado), as três
estratégias V2 concluíram 5/5 execuções, produziram 12 parcelas e tiveram erro
topológico zero. A estratégia pré-computada não realizou operações geométricas
durante as consultas de área; estes números descrevem apenas este ambiente e não
constituem uma alegação universal de desempenho.

## Limitações remanescentes

- A V2 usa Brent-Dekker com bisseção de segurança. Platôs de área, alvo não
  delimitado e não convergência são relatados como estados distintos; ainda assim,
  geometrias não divisíveis podem exigir trocar a direção ou a estratégia.
- A avaliação pré-computada assume geometria poligonal válida e usa aritmética
  de ponto flutuante; casos extremos devem ser confrontados com `half_plane`.
- `tracemalloc` não contabiliza completamente a memória nativa de GEOS.
- Os testes não substituem uma coleção de dados reais extensa, especialmente em
  múltiplas zonas UTM e extensões continentais.

Essas limitações são registradas para análise acadêmica, não ocultadas como
sucesso algorítmico.

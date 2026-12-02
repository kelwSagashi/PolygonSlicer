# Fase 2 — robustez do particionamento

## Problema

No núcleo legado, resíduos restantes após um corte são incorporados ao lado
principal quando `touches()` retorna verdadeiro. Esse predicado também é
verdadeiro quando duas geometrias compartilham somente um ponto; uni-las pode
produzir uma parcela multipartes ou uma topologia que não representa uma
adjacência útil.

Além disso, a tolerância de área era encaminhada à busca de Brent junto com uma
tolerância de coordenada fixa, sem explicitar as unidades.

## Alterações na V2

- `StackedPolygonSlicerV2.splitPoly()` preserva a semântica de escolha de
  parcelas do algoritmo de Huck, mas classifica como contíguo somente o resíduo
  cuja interseção das fronteiras possui comprimento maior que a tolerância
  topológica.
- `coordinate_tolerance` está em unidades do CRS de processamento;
  `tolerance` e `relative_area_tolerance` são tolerâncias de área. A tolerância
  efetiva de área é `max(tolerance, relative_area_tolerance * área_alvo)`.
- A validação final considera diferença simétrica, sobreposição e validade
  individual dentro das tolerâncias configuradas. Uma falha de validação torna
  o evento final não bem-sucedido e inclui diagnóstico.
- A distribuição por maiores restos usa a política `preserve` por padrão:
  um componente com alocação zero é emitido como residual, sem desaparecer.
  `require_one` relata a incompatibilidade quando o número pedido é menor que
  o de componentes; `error` interrompe em vez de preservar residuais.

## Casos verificados

- polígono com buraco;
- multipolígono desconectado de áreas diferentes;
- componente pequeno com alocação zero;
- polígono côncavo que deixa resíduo desconectado;
- componentes que se tocam apenas em um ponto;
- escala e rotação com transformação inversa.

Os testes estão em `tests/test_stacked_improved_phase1.py` (o nome é mantido
por compatibilidade com a primeira rodada) e são executados com:

```powershell
python -m pytest tests -q
```

## Limitação que permanece

Cada avaliação de área por Brent ainda executa uma divisão geométrica. A Fase 3
deve isolar esse avaliador e comparar a estratégia histórica com interseção por
semiplano, antes de alterar o mecanismo padrão.

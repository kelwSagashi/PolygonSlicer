# Complemento de conclusão — consistência da V2

## Correções finalizadas

- A estratégia `split` voltou a ser encaminhada pelo gerenciador V2 sem ser
  trocada silenciosamente por `half_plane`.
- O núcleo usa Brent-Dekker, com tolerâncias de área e coordenada separadas e
  resultados/erros estruturados para extremidades, intervalo inválido, ausência
  de delimitação, platô e não convergência.
- `offset` participa novamente do alvo no modo por quantidade. Todos os valores
  dependentes de área são transformados por `s²`; tolerâncias lineares por `s`.
- O cache de consultas e os modelos analíticos pré-computados são ambos LRU e
  limitados.
- Resíduos são avaliados por um grafo de adjacência baseado em fronteira comum
  positiva; contato apenas em ponto não cria união artificial.
- A validação registra contagem, desvio máximo de área e desconexão, além de
  diferença simétrica, lacuna, excesso, sobreposição e validade.

## Testes acrescentados

Além da caracterização legada, a suíte cobre escala inválida, offset, Brent sem
convergência, múltiplos buracos, polígono estreito, quatro direções, políticas de
absorção/sobra, cache pré-computado limitado e adjacência por fronteira. Execute:

```powershell
python -m pytest tests -q
```

## Limites científicos

O benchmark reproduzível mede tempo, dispersão, memória Python e erro topológico,
mas não substitui dados reais de diversas zonas/escala cartográfica. Para áreas
continentais ou que cruzam zonas UTM, escolha explicitamente um CRS adequado.

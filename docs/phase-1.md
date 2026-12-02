# Fase 1 — caracterização e segurança geométrica

## Estado anterior

O módulo legado `algorithms/rectangular/stacked.py` concentra leitura, CRS,
reparo, transformações, alocação, corte e serialização. Ele foi preservado sem
edições como referência reprodutível.

Principais riscos identificados:

- `format_geodataframe()` usa `union_all()` e o gerenciador transforma o
  resultado em `GeometryCollection` apenas uma vez; isso não fornece uma lista
  explícita de componentes de um `MultiPolygon`;
- `buffer(0)` é aplicado incondicionalmente e não informa quando altera área ou
  topologia;
- `self.origin` é atribuída dentro de um laço e a inversão pode usar a origem
  do último componente;
- a distribuição com `round(proportion * cuts)` não garante a soma solicitada;
- escala é aplicada à geometria, mas área-alvo e offset não são convertidos por
  `s²`;
- o `MultiPolygon` consolidado pode ser OGC-inválido quando parcelas vizinhas
  compartilham bordas, embora as parcelas individuais sejam válidas.

## Alteração introduzida

`algorithms/rectangular/stacked_improved.py` introduz a V2, sem substituir o
legado:

- `GeometryNormalizer` extrai recursivamente `Polygon`, `MultiPolygon` e
  `GeometryCollection`; mantém anéis interiores e registra vazios, não
  poligonais e reparos feitos por `make_valid()`;
- `TransformContext` usa uma única origem global, valida escala positiva e
  aplica a inversa na ordem matemática correta;
- `allocate_largest_remainder()` distribui quantidades exatamente e usa ID como
  desempate determinístico. Componentes com alocação zero são preservados como
  residuais na política padrão, sendo relatados;
- `ResultValidator` mede diferença simétrica, lacunas, excesso, sobreposição e
  validade individual;
- `StackedPolygonSlicerManagerV2` mantém a assinatura principal e delega o
  núcleo de fatiamento ao algoritmo legado nesta fase. A conversão de área e
  offset para o espaço escalado é `s²`.

## Limitações conhecidas

O avaliador de área ainda é o do legado (divisão completa por candidato de
Brent), e o núcleo ainda contém sua política histórica de resíduos. Eles serão
tratados na Fase 2/3 após comparação de regressão e benchmark.

## Testes executados

```powershell
python -m pytest tests -q
```

Os testes cobrem o contrato legado, normalização de coleções e buracos, reparo
de geometria inválida, transformação inversa, maiores restos, política
incompatível, validação de sobreposição/lacuna, geração incremental e validação
após escala e rotação.

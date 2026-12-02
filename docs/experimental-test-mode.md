# Modo de avaliação experimental para TCC

## Uso na interface

1. Abra uma camada poligonal com CRS definido.
2. No painel **Avaliação experimental (TCC)**, informe as quantidades de
   parcelas (por padrão, `10, 50, 100`), as repetições (por padrão, `5`) e a
   pasta de exportação.
3. Mantenha uma configuração de referência para o experimento principal, ou
   altere apenas uma variável por vez para experimentos complementares.
4. Clique em **Executar avaliação experimental**.

O processamento usa os mesmos parâmetros de tolerância, estratégia de área,
absorção, CRS, rotação e orientação automática da interface. O tempo registrado
em `algorithm_seconds` inicia imediatamente antes de `manager.run()`; leitura da
camada, renderização e gravação dos arquivos não entram nessa métrica.

## Artefatos exportados

- `execucoes.csv`: uma linha por repetição, com erro de área, conservação,
  sobreposição, validade, conectividade, tempo e configuração efetiva;
- `resumo.csv`: mediana, mínimo e máximo do tempo e medianas das métricas por
  quantidade solicitada;
- `caracteristicas_geometria.csv`: componentes, buracos, vértices, área e CRS;
- `metadados_experimento.json`: ambiente Python/bibliotecas, hardware disponível,
  hash do núcleo e protocolo de medição;
- `requirements-experimento.txt`: versões completas do ambiente;
- `geometria_entrada.png`, `subdivisao_n*.png`, `metricas_area.png` e
  `tempo_execucao.png`: figuras PNG prontas para inserir ou adaptar no TCC;
- `relatorio_tcc.md`: texto de apoio preenchido com dados observados, fórmulas e
  tabela-resumo. Revise-o antes de incluí-lo no trabalho.

Execute o modo uma vez para cada geometria G1--G5, usando uma pasta distinta por
geometria. Os CSVs podem então ser reunidos em uma tabela de cenários. Não use a
figura de uma geometria sintética para afirmar comportamento em área florestal
real sem executar esse cenário específico.

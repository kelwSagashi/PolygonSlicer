# Fase 7 — otimização automática de orientação

## Objetivo

Além da orientação manual (`direction` e `angle`), a V2 oferece
`orientation_strategy="auto"`. A busca executa candidatos isolados, evitando
que resíduos, resultados ou caches de um candidato alterem outro, e só então
executa a partição final na orientação escolhida.

Por padrão são avaliadas as quatro direções e os ângulos de 0° a 90°, inclusos,
com `orientation_step=10`. A grade pode ser controlada com `orientation_angles`
e `orientation_directions`. Como o custo cresce aproximadamente com o número de
candidatos, passos de 10° são uma escolha inicial prática; 5° aumenta a precisão
da busca, mas quase dobra seu tempo.

## Função de qualidade

Para cada candidato válido, `evaluate_orientation_quality()` calcula:

\[
J = \alpha E_A + \beta E_R + \gamma E_F.
\]

- `E_A` é a média do erro relativo de área das parcelas;
- `E_R` combina falta de preenchimento do retângulo mínimo orientado, penalidade
  de razão entre lados e complemento da compacidade Polsby--Popper;
- `E_F` é o número de componentes extras por parcela, penalizando multipartes.

Os pesos são configuráveis por `orientation_weights=(alpha, beta, gamma)` e
devem ser finitos, não negativos e possuir soma positiva. Empates são decididos
deterministicamente por custo, ângulo e direção. Candidatos que não convergem ou
falham na validação são mantidos no relatório com a mensagem de falha, mas não
podem ser selecionados.

O resultado fica disponível em `manager.orientation_result`, com todos os
`OrientationCandidate`, suas métricas e a orientação selecionada.

## Interface desktop

Na interface Tkinter, marque **Otimizar direção e rotação automaticamente** e
informe o **Passo angular automático (°)**. A direção e a rotação manuais
continuam sendo utilizadas quando a opção estiver desmarcada.

## Limites

Esta é uma busca em grade, não uma garantia de ótimo global contínuo. A qualidade
geométrica não substitui a validação topológica: um candidato só é elegível se a
partição V2 concluir com sucesso. Para avaliação acadêmica, registre passo,
pesos, estratégias de área, CRS e conjunto de geometrias junto aos benchmarks.

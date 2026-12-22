# IA Quarteto

## Piloto de faturamento · v0.1.0-rc.1

Use um pacote de código sem dados e um mapeamento externo aprovado. O modo privado não grava logs compartilhados. Consulte [instalação](docs/DEPLOYMENT.md), [contrato](docs/ARCHITECTURE.md), [uso](docs/USER_GUIDE.md), [testes](docs/HOMOLOGATION.md), [operação](docs/RUNBOOK.md) e [evolução](docs/ROADMAP.md). As instruções históricas abaixo exigem aprovação específica para qualquer massa operacional. Não rode testes de recuperação de dados por padrão.


Conciliação de faturamento entre Prefeitura, SAP FS10N e SAP ZSD008.
O processamento gera Check e Report com diagnósticos separados de presença,
valor, cancelamento, cadastro e qualidade das entradas. Não emite nem cancela NFs.

## Arquitetura

```text
main.py                  CLI, orquestração, identidade das fontes e logs
src/
    ingestion.py         Leitura e identificação do cabeçalho
    normalization.py     Conversão monetária, identificadores e status
    validation.py        Layout, chaves, empresa e cobertura de datas
    reconciliation.py    Presença, comparação de valores e diagnósticos
    check.py             Prefeitura ativa x SAP FS10N/RV
    report.py            Prefeitura ativa x SAP ZSD008, com canceladas separadas
    operational.py       Seções contábeis completas, insights e agregações por mês/conta
    export.py            Exportação e publicação conjunta da execução
    model_export.py      Exportação visual legada, somente quando solicitada
config/
    platform_accounts.csv Cadastro revisável de contas/plataformas, sem valores históricos
tests/
    test_rules.py        Normalização e regras de presença
    test_controls.py     Falhas de entrada, valor, escopo e publicação
    test_pipeline.py     Regressão dos extratos completos, Check e publicação Excel
    test_september.py    Segundo conjunto real: 254 ausências e 113 exceções
    test_operational.py  Seções, totais, troca de mês, cancelamentos e integração sem modelos
    fixtures/            Manifestos históricos, sem duplicar os extratos
```

O fluxo é **ler → normalizar → validar → conciliar → montar abas → publicar**.
Os builders recebem DataFrames e devolvem um dicionário de abas; não escrevem
arquivos. O módulo de exportação recebe dados prontos e não calcula saldos.

## Entradas e bloqueios

| Fonte | Campos mínimos |
| --- | --- |
| Prefeitura | Numero NF, Tomador, Valor Serviço, Nf Ativa |
| FS10N | Referência, Tipo de documento, Montante em moeda interna |
| ZSD008 | As 16 colunas do Report definidas em `validation.SAP_COLUMNS` |

- A Prefeitura é CSV com separador `;`; leitura UTF-8 com BOM, CP1252 ou Latin-1.
  NF, RPS, CNPJ e chaves de acesso são lidos como texto. Cabeçalhos são aparados.
- A FS10N procura o cabeçalho nas primeiras 20 linhas. Remove somente linhas
  totalmente vazias e registra sua quantidade. A linha original do Excel acompanha
  cada registro. Linhas monetárias sem referência, documento, conta e tipo ficam em
  `Linhas SAP para Revisão`; não entram novamente nos resumos de movimento.
- Valores numéricos e formatos como `1234,56`, `1.234,56`, `1234.56` e
  `1,234.56` são aceitos. Casas adicionais presentes no extrato são preservadas.
  Formatos ambíguos, como `1.234`, precisam ser corrigidos na origem.
- Valor Serviço, Montante em moeda interna e Valor Bruto inválidos, ausentes ou
  não finitos **bloqueiam** o processamento. Nunca são convertidos em zero.
- Total NF e Valor Fatura são auxiliares: um valor inválido permanece nulo,
  com aviso no log e na aba Controle_Entradas. O input original é preservado.
- NF vazia, zero ou não numérica em Prefeitura/ZSD008 bloqueia o fechamento.
  Não existe valor contabilizado no resumo e silenciosamente removido do detalhe.
- NF repetida com situação fiscal ou documento de tomador conflitante bloqueia
  a agregação. Linhas repetidas consistentes são somadas e não deduplicadas.
- Quando Empresa está disponível, múltiplas empresas ou empresas diferentes entre
  FS10N e ZSD008 bloqueiam a execução. A Prefeitura não fornece a mesma identidade
  de empresa; essa abrangência ainda deve ser confirmada pelo responsável.
- Situações desconhecidas na Prefeitura bloqueiam o fechamento. `Sim` com espaços
  e diferenças de caixa é reconhecido; CANCELADA e CANCELADO são cancelamentos.
  Outros textos exigem uma regra explícita, sem inferência por trecho da palavra.

## Presença, valor e situação fiscal

**Check:** seleciona Prefeitura ativa e RV da FS10N por referência exata
normalizada. `123` e `123.0` correspondem; zeros à esquerda são preservados.
Referências compostas não são interpretadas por aproximação.
Saldo SAP permanece o absoluto da soma dos RV encontrados.

`Excecoes` contém somente ausências de Prefeitura ativa no RV. O resumo diferencia
NFs únicas de quantidade de linhas. `Divergencias_Valor` compara valores agrupados
das NFs comuns, usando o absoluto do saldo RV de cada NF.
`RV_Sem_Prefeitura_Ativa` explicita RV sem NF reconhecida na Prefeitura, incluindo
referências compostas e inválidas. RV de NFs canceladas ficam em `RV_Canceladas`,
sem entrar nesse diagnóstico de ativas. Não se infere situação fiscal de uma NF
que não aparece na Prefeitura recebida.

**Report:** compara somente Prefeitura ativa e ZSD008 das mesmas NFs ativas.
Linhas são agregadas por NF antes da comparação. `Nao_Conciliadas` contém notas
ativas da Prefeitura sem ZSD008. NFs SAP sem Prefeitura não são assumidas ativas:
ficam em `SAP_Sem_Prefeitura`, fora dos saldos e alertas da conciliação principal.
`ZSD008 Canceladas` conserva as linhas de NFs canceladas e `ZSD008 Completo`
conserva todo o extrato. As três partições (ativas, canceladas e sem Prefeitura)
recompõem todas as linhas e valores originais, sem descarte ou deduplicação.
Esse recorte vale para resumos, presença, valores, cadastro e segmentos financeiros.

O Report acrescenta:

- `Divergencias_Valor`: NFs comuns com diferença arredondada a centavos, superior
  em valor absoluto a R$ 0,01. Erros opostos não desaparecem em um saldo líquido zero.
- `Canceladas_SAP`: canceladas na Prefeitura ainda presentes no SAP.
- `Cadastro_Divergente`: NFs comuns com documentos do tomador distintos nas fontes,
  quando ambos estão disponíveis.
- `Controle_Entradas`: cobertura de datas, empresa, duplicatas, avisos, fontes e hashes.
  Essa aba também está no Check.

No Check operacional, `Notas emitidas - Razão` e o indicador Saldo SAP usam somente
os RV de notas ativas correspondentes. `FS10N Completo`, `FS10N Canceladas` e
`FS10N Sem Prefeitura` permitem conferir o extrato e as exclusões do cruzamento.
O valor Prefeitura por NF na linha RV é informativo e pode se repetir entre
lançamentos da mesma nota: essa coluna não deve ser somada.
Diagnósticos podem se sobrepor: não some seus contadores como se fossem NFs
exclusivas. `Setup` e `Contratos Cielo` continuam sendo segmentos do SAP,
não classificações automáticas de exceção.

## Competência e emissão

Sem os parâmetros abaixo, o programa conserva todas as linhas e registra
**período não validado**. Não pressupõe que o nome do arquivo define seu recorte.

`--competencia YYYY-MM --criterio-data competencia` valida:

- Prefeitura: Data Base NF;
- FS10N: Data de lançamento;
- ZSD008: Data RPS.

`--competencia YYYY-MM --criterio-data emissao` valida:

- Prefeitura: Data NF;
- FS10N: Data do documento;
- ZSD008: Data Emi NF, e não a coluna distinta Data Emissão.

Uma linha fora do mês ou com data inválida no campo escolhido bloqueia a
publicação e informa a origem. Nenhuma linha é descartada automaticamente.
Cobertura observada não prova que um extrato esteja completo. Mês, empresa,
conta, série, produto e abrangência devem ser confirmados no aceite de negócio.

## Execução

Python 3.11+, com as dependências fixadas em `requirements.txt`.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
python main.py --prefeitura "data/raw/prefeitura/469741DD10OUT2026.csv" --fs10n "data/raw/fs10n/fs10n - Outubro.2026.XLSX" --zsd008 "data/raw/zsd008/zsd008- Outubro.2026.XLSX" --analisar
```

Retire `--analisar` para gerar os relatórios. Acrescente os dois parâmetros de
período para validar o recorte. Para escolher a pasta de execuções, use
`--output-dir <pasta>`.

Na amostra de setembro atual, emissão encontra NFs de outubro no SAP;
competência encontra notas com data-base em agosto na Prefeitura. Há também uma
linha FS10N sem identificação documental, mantida para revisão fora dos movimentos.
Corrija/confirme os extratos antes de solicitar um
fechamento estritamente mensal; a opção de análise sem período mantém esses
pontos visíveis.

## Entrega operacional: dados por finalidade

O padrão é `--layout dados`: primeira aba `Insights`, seguida de dados limpos e
resumos filtráveis, sem imagens, gráficos herdados, fórmulas ou números dos modelos.
O argumento antigo `--layout modelo` é um alias de `dados`, para compatibilidade
com o catálogo já instalado no MELLO BOT. A execução padrão não abre os modelos XLSX.
Somente `Controle_Entradas`/`Controle das fontes` ficam ocultas; os diagnósticos ficam visíveis.

| Check: aba | Conteúdo e critério |
| --- | --- |
| Insights | Contadores da conciliação, quantidade/valor das seções e limites dos dados |
| SAP x Prefeitura | Prefeitura ativa × RV com referência NF exata |
| Prefeitura - Notas emitidas | Todas as linhas ativas, com todas as colunas recebidas |
| Prefeitura completo canceladas | Todas as linhas canceladas e todas as colunas recebidas |
| Notas emitidas - Razão | RV com referência exata em NF ativa da Prefeitura |
| FS10N Completo / FS10N Canceladas / FS10N Sem Prefeitura | Extrato integral e registros separados do cruzamento ativo |
| Estornadas - Razão / Nota Débito | Todos os EF / todos os DG, respectivamente |
| BALANCETE / Resumo por Tipo | Movimento documental por conta/tipo; não saldos de abertura/fechamento |
| Cancelamento NF | Uma linha por NF cancelada, valores e candidatos SAP para revisão |
| Cancelamento NFs | Documentos EF/DG e DZ com texto de cancelamento e referência candidata |
| Prefeitura - Canceladas | Visão compacta das canceladas com NF, RPS, situação e origem |
| Reclassificações - Ok | Estrutura vazia: não foi fornecida fonte de ajustes aprovados |
| Linhas SAP para Revisão | Registros monetários sem identificação documental, preservados |
| Excecoes / Divergencias_Valor / RV_Sem_Prefeitura_Ativa | Diagnósticos completos da conciliação |

| Report: aba | Conteúdo e critério |
| --- | --- |
| Insights / SAP x Prefeitura | Controles e resumo da Prefeitura ativa × ZSD008 das mesmas NFs ativas |
| Análise | Quantidades e valores por conta, descrição de produto e situação do mapeamento |
| Notas Emitidas | SAP de NFs ativas, incluindo colunas adicionais presentes no arquivo |
| ZSD008 Completo / ZSD008 Canceladas / SAP_Sem_Prefeitura | Extrato integral e registros fora da conciliação ativa |
| Setup / Contratos Cielo | Descrição contém SETUP / razão social contém CIELO |
| BALANCETE | Mesmo movimento documental FS10N do Check |
| Receita por Mês | Valor e quantidades por mês da Data RPS e descrição, somente períodos recebidos |
| AntiFraude | Linhas do SAP cuja descrição contém ANTIFRAUDE |
| Resumo por Cliente | Quantidade de linhas/NFs e valor por razão social |
| Produtos sem Mapeamento | Registros mantidos na receita total que exigem cadastro contábil |
| Nao_Conciliadas / Divergencias_Valor / Canceladas_SAP / Cadastro_Divergente | Diagnósticos completos |

Análise, Setup, Contratos Cielo, Receita por Mês, AntiFraude e Resumo por Cliente
seguem o mesmo recorte de NFs ativas. Canceladas e situação fiscal não confirmada
permanecem nas abas separadas, sem compor os saldos comparados dos Insights.
As agregações são tabelas de valores calculadas em Python, sem exigir atualização
de tabela dinâmica no Excel. Identificadores permanecem texto, datas válidas viram
datas Excel e datas inválidas conservam o texto original em coluna de revisão.
Cada detalhe recebe `Fonte` e `Linha Origem`. Não há deduplicação automática.
O mês vem dos dados: junho a novembro, outros meses, anos futuros e entradas
com vários meses usam as mesmas regras. O recorte estrito continua opcional pelos
dois parâmetros de período; não se infere competência pelo nome do arquivo.

O cadastro `config/platform_accounts.csv` contém 33 associações textuais de conta,
descrição e plataforma extraídas da aba Análise do modelo contábil recebido.
Ele deve ser revisado quando o plano de contas/produtos mudar; não contém valores
ou períodos históricos. Correspondência ignora acentos, caixa e espaços duplicados,
mas exige a descrição completa. Produtos desconhecidos permanecem na Análise e no
detalhe, como `SEM MAPEAMENTO`. O hash desse cadastro é registrado no manifesto.
Exceção de classificação confirmada: descrições iniciadas por `STELO - Split`
pertencem ao produto `Split`, com a conta já cadastrada `4101012535` (RECEITA MDR -
SPLIT). A descrição de origem permanece no detalhe e a coluna Produto explicita
a classificação. As saídas usam SAP; cabeçalhos antigos dos extratos são aceitos
e normalizados na leitura para manter compatibilidade com a extração existente.

Cancelamentos usam tokens numéricos **completos** de NF/RPS na referência, sem
associação por cliente ou semelhança de valor. Zeros à esquerda são preservados
na NF; no RPS a representação numérica é comparada. Referência que aponta a
mais de uma NF fica `AMBÍGUO` e não é atribuída. Valor compatível continua com
revisão fiscal pendente; ausência de candidato permanece nula, nunca zero fictício.
Meses anteriores, imagens SAP, saldos contábeis e aprovações ausentes não são inventados.

`--layout tabular` conserva as duas saídas canônicas técnicas. `--layout referencia`
é a opção visual legada, dependente de `data/templates/referencia` e do template do
painel; é separada da entrega operacional padrão.
`data/resultado_esperado` contém os três resultados operacionais atualizados e seu
manifesto de origem. Esses arquivos são exemplos de saída, não templates de entrada.
No padrão, o manifesto usa `presentation_contract=operational_data_v1` e registra
linhas de dados sem cabeçalhos em `sheets`, além da regra de cancelamentos e
quantidades de documentos SAP e linhas separadas para revisão.

## Publicação e integração

Cada execução cria uma pasta exclusiva em `data/output/<run_id>/`, contendo:

- Check_Faturamento.xlsx;
- Report_Faturamento.xlsx;
- Painel_Geral_Faturamento.xlsx (padrão dados e opção referencia);
- manifest.json: hashes dos inputs e outputs, hashes do código, versões das
  bibliotecas, recorte solicitado, avisos e situação de aceite.

Todos os arquivos são preparados em pasta temporária no mesmo volume. A pasta
inteira só é publicada após sucesso. Uma falha na segunda exportação não publica
um Check isolado nem substitui históricos. Execuções simultâneas usam IDs distintos.
Bloqueios temporários do Windows têm novas tentativas por no máximo 5,1 segundos;
uma falha persistente aborta a publicação completa.
Textos dos inputs que começam com `=` permanecem texto no Excel, sem executar fórmula.

**Mudança de integração:** os dois arquivos antigos na raiz de `data/output`
continuam como históricos e não são atualizados. Interfaces e rotinas externas
devem usar os caminhos da execução informados pelo CLI ou os arquivos dentro da
nova pasta. Não devem inferir sucesso pela existência dos Excel antigos.

O manifesto registra `status=generated` e `business_approval=pending`. Arquivo
gerado não equivale a fechamento aprovado. O log permanece em
`logs/reconciliation.log`. `--analisar` não escreve Excel, manifesto ou log em arquivo.

## Testes e referências

```powershell
python -m unittest discover -s tests -v
```

As entradas congeladas são recuperadas do histórico Git em diretórios temporários,
com verificação de SHA-256: commit `efce495` para a amostra inicial e `4ef0e39`
para setembro. Não dependem dos arquivos mutáveis de `data/raw`. Os objetos desses
commits precisam existir no clone; em CI, use histórico completo.

`baseline.json` permanece como registro original. `baseline_semantic.json` foi
congelado **antes** destas correções, usando a mesma amostra inicial. A comparação
dos dados completos ZSD008 e das abas históricas do Check conserva os hashes dos
valores/ordem originais, com equivalência de nomes e identificadores e auxiliar
Valor Fatura nulo em vez do zero antigo. O antigo resumo do Report incluía
canceladas e deixou de ser o contrato de negócio: seu novo recorte é verificado
por testes de partição, totais ativos, ausência, valores e exportação/releitura.

Os testes de setembro verificam independentemente: Prefeitura com 2.239 NFs no
arquivo, sendo 2.209 ativas; 2.097 ativas presentes no SAP e 112 ativas sem SAP.
Outras 112 NFs SAP (130 linhas) ficam separadas por não aparecerem na Prefeitura.
O saldo da Prefeitura ativa é R$ 32.373.001,47 e o ZSD008 das mesmas NFs ativas,
R$ 31.263.074,19; diferença R$ 1.109.927,28. As 2.561 linhas SAP continuam no
extrato completo. O Check mantém 113 exceções e diferença de R$ 4.472.099,73.

Na amostra de outubro recebida, os controles operacionais são: 2.222 linhas de
Prefeitura ativa, 21 canceladas, 2.627 RV, 26 EF, 20 DG e 2.601 linhas de SAP.
O total SAP recebido é R$ 28.416.657,10; as comparações atuais utilizam somente
seu subconjunto de notas ativas confirmadas na Prefeitura.
No recorte ativo, FS10N e ZSD008 somam R$ 28.058.862,78 cada; a Prefeitura ativa
soma R$ 28.079.249,86. A diferença de R$ 20.387,08 corresponde à NF ativa 126673,
ausente nos dois extratos SAP recebidos. Ela permanece pendente, sem ajuste presumido.
O movimento documental FS10N é -R$ 28.075.536,17; uma linha sem identificação
repete esse total e fica fora do movimento, em revisão. As 32 ausências do Report
antigo misturavam situações fiscais; o novo relatório separa as partições. Permanece
uma exceção de NF ativa no Check. A linha Split utiliza a conta
de Split confirmada acima. Dos 21 cancelamentos,
17 têm referência/valor candidatos compatíveis e quatro não têm candidato; nenhum
é aprovado automaticamente. Esses números são controles destas amostras, nunca
constantes usadas no processamento ou aceite fiscal dos extratos.

## Painel Geral integrado

O layout padrão `dados` publica também `Painel_Geral_Faturamento.xlsx`, além
de Check e Report. O painel cruza Prefeitura, ZSD008 e os documentos RV da FS10N
por NF normalizada, preservando zeros à esquerda e os diagnósticos canônicos dos
dois relatórios. Exibe insights tabulares, categorias de alerta e a relação completa
de NFs com alerta ordenadas por valor nominal; os detalhes permanecem filtráveis.

O total com alerta conta cada NF uma única vez, mesmo quando há vários motivos.
Os três primeiros indicadores são `ZSD008 valor total — NFs ativas`,
`Prefeitura valor total — NFs ativas` e `FS10N valor total — RV conciliados
(absoluto)`. Todos usam a Prefeitura ativa como escopo fiscal; a FS10N usa o
absoluto da soma dos RV exatos, sem misturar EF/DG ou outros movimentos da conta.
`Conciliação por NF`, alertas e prioridades contêm exclusivamente NFs ativas,
incluindo as que estão ausentes no SAP. As canceladas e os registros sem Prefeitura
têm abas próprias e não participam das contagens ou diferenças do painel inicial.
Nos Insights dos três arquivos, contagens ficam na coluna Quantidade, como números
inteiros com separador de milhar; dinheiro fica em Valor com moeda e duas casas.
Os resumos SAP x Prefeitura também formatam cada linha conforme a unidade explícita.
Diferenças só são calculadas quando as duas fontes estão presentes; ausência
não vira zero. Referências SAP ausentes, zero ou compostas ficam separadas.
Movimento por conta não representa balancete de saldos, e valor nominal não é
estimativa de perda. A entrega padrão usa somente pandas/openpyxl e dispensa
templates visuais e Node na máquina executora.

Os três arquivos e seus hashes são publicados atomicamente no mesmo diretório.
`--layout tabular` preserva as duas saídas técnicas anteriores. O painel não
substitui a validação de competência nem o aceite de negócio.

## Limites que continuam exigindo regra de negócio

O número da NF continua sendo a chave principal dentro do recorte validado.
Identidade de empresa emissora/série não é inferida de CNPJ do tomador.
Estornos, substituições e contrapartidas DG/RV não são associados automaticamente
por cliente ou semelhança de valor. Moeda e filtros da extração devem ser
confirmados na origem. A aprovação do fechamento continua com o responsável.

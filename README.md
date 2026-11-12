# IA Quarteto

Conciliação de faturamento entre Prefeitura, SAP FS10N e SAP ZSD008 (Billing).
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
    report.py            Prefeitura completa x SAP ZSD008/Billing
    export.py            Exportação e publicação conjunta da execução
    model_export.py      Preenchimento do esqueleto financeiro e caches das fórmulas
tests/
    test_rules.py        Normalização e regras de presença
    test_controls.py     Falhas de entrada, valor, escopo e publicação
    test_pipeline.py     Regressão das 12 abas históricas e Excel completo
    test_september.py    Segundo conjunto real: 254 ausências e 113 exceções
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
| ZSD008 | As 16 colunas do Report definidas em `validation.BILLING_COLUMNS` |

- A Prefeitura é CSV com separador `;`; leitura UTF-8 com BOM, CP1252 ou Latin-1.
  NF, RPS, CNPJ e chaves de acesso são lidos como texto. Cabeçalhos são aparados.
- A FS10N procura o cabeçalho nas primeiras 20 linhas, preservando os registros.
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
`RV_Sem_Prefeitura_Ativa` explicita os RV que ficaram fora do cruzamento; inclui
notas canceladas, referências compostas e referências inválidas. Não significa
automaticamente SAP sem documento fiscal.

**Report:** usa Prefeitura completa e Billing completo. Linhas são agregadas por
NF antes da comparação. `Nao_Conciliadas` mantém somente ausências por origem:
`PREFEITURA_SEM_BILLING` e `BILLING_SEM_PREFEITURA`.
Os contadores de cada lado e a soma de ausências aparecem no resumo.
Diferença entre as quantidades das fontes não representa quantidade de ausências.

O Report acrescenta:

- `Divergencias_Valor`: NFs comuns com diferença arredondada a centavos, superior
  em valor absoluto a R$ 0,01. Erros opostos não desaparecem em um saldo líquido zero.
- `Canceladas_Billing`: canceladas na Prefeitura ainda presentes no Billing.
- `Cadastro_Divergente`: NFs comuns com documentos do tomador distintos nas fontes,
  quando ambos estão disponíveis.
- `Controle_Entradas`: cobertura de datas, empresa, duplicatas, avisos, fontes e hashes.
  Essa aba também está no Check.

As abas originais e as cinco primeiras linhas dos resumos foram mantidas.
Diagnósticos podem se sobrepor: não some seus contadores como se fossem NFs
exclusivas. `Setup` e `Contratos Cielo` continuam sendo segmentos do Billing,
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
python main.py --prefeitura "data/raw/prefeitura/469741ED45SET2026.csv" --fs10n "data/raw/fs10n/fs10n - setembro.XLSX" --zsd008 "data/raw/zsd008/zsd008 - setembro.XLSX" --analisar
```

Retire `--analisar` para gerar os relatórios. Acrescente os dois parâmetros de
período para validar o recorte. Para escolher a pasta de execuções, use
`--output-dir <pasta>`.

Na amostra de setembro atual, emissão encontra NFs de outubro no Billing;
competência encontra notas com data-base em agosto na Prefeitura. Há também uma
linha FS10N sem data válida. Corrija/confirme os extratos antes de solicitar um
fechamento estritamente mensal; a opção de análise sem período mantém esses
pontos visíveis.

## Corpo dos relatórios e modelos esperados

O layout padrão do CLI é `--layout modelo`. Ele preenche os arquivos de
`data/resultado_esperado` preservando abas, organização, cores, mesclagens e
agrupamentos financeiros. São usados somente os três extratos da execução;
os números do modelo não são reaproveitados como dados atuais. `--layout tabular`
mantém disponível a exportação técnica anterior, com as mesmas regras de conciliação.

O Check restaura SAP x Prefeitura, Prefeitura emitida/cancelada, razão, notas de
débito, movimento por conta, candidatos a cancelamento e a área de reclassificações.
O Report restaura Análise por conta/plataforma, subtotais, SAP x Prefeitura, as
visões de notas, setup e contratos e as áreas de histórico. A ordem, a visibilidade
das abas, as fontes, as cores e os agrupamentos seguem os modelos recebidos.
Os diagnósticos de presença, valor e qualidade permanecem em abas de apoio
ocultas: não são páginas de apresentação e podem ser reexibidos para auditoria.
Os avisos ficam discretos nas áreas de observação do modelo, sem faixas adicionais
no resumo. A impressão de SAP x Prefeitura usa B1:F23 em uma página; a Análise do
Report usa B1:J68 em duas páginas. Nenhuma decisão fiscal é inferida do layout.

Regras de disponibilidade:

- O mapeamento conta/plataforma vem das linhas do modelo de Análise. Produtos
  que não correspondem a esse mapeamento ficam em `Produtos_sem_mapeamento`;
  o valor não classificado é explicitado na Análise e não desaparece do total recebido.
- Comparativos anteriores, histórico de receita e reclassificações aprovadas não
  são inferidos dos três extratos. Esses blocos ficam marcados como `n.a.` e pendentes.
- A aba BALANCETE contém o movimento FS10N recebido por conta, claramente identificado;
  não é apresentada como saldo inicial/final de um balancete que não foi fornecido.
- EF/DG e DZ com texto de cancelamento são candidatos de revisão. A correspondência
  com Prefeitura usa somente referência exata disponível. Não há extração aproximada
  de NF em texto, aprovação automática ou cálculo presumido de ISS/PIS/COFINS.
- As legendas das abas não pressupõem outubro. Um único período observado pode ser
  exibido como referência não validada; extratos com múltiplos períodos usam “Atual”.
  A opção `--competencia` com `--criterio-data` continua sendo o controle estrito do recorte.

As fórmulas internas são gravadas com valores calculados a partir das fontes atuais,
para visualização imediata, e o Excel permanece com recálculo automático habilitado.
Nomes e links externos obsoletos herdados dos modelos são removidos. Os modelos
originais não são sobrescritos. Seu hash e as pendências constam no manifesto da
publicação. No layout modelo, `sheets` registra linhas usadas, incluindo cabeçalhos
e avisos; `sheet_rows_kind` explicita essa convenção. O manifesto identifica
`presentation_contract=financial_reference_v1`, as abas visíveis e as abas técnicas.

## Publicação e integração

Cada execução cria uma pasta exclusiva em `data/output/<run_id>/`, contendo:

- Check_Faturamento.xlsx;
- Report_Faturamento.xlsx;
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
das 12 abas tolera somente apresentação equivalente de identificadores numéricos,
o auxiliar Valor Fatura nulo em vez do zero antigo e as linhas extras dos resumos.
Valores e ordem das linhas originais continuam verificados por hash. Novas abas e
mudanças de comportamento são cobertas por testes próprios e por exportação/releitura.

Os testes de setembro verificam independentemente: 2.239 NFs da Prefeitura, 2.209
do Billing, 2.097 comuns, 142 só na Prefeitura e 112 só no Billing; total de 254
ausências e R$ 812.818,54 de diferença. O Check tem 113 exceções, somando
R$ 4.472.099,73. Esses controles não representam aceite fiscal dos extratos.

## Painel Geral integrado

O layout padrão `modelo` publica também `Painel_Geral_Faturamento.xlsx`, além
de Check e Report. O painel cruza Prefeitura, ZSD008 e os documentos RV da FS10N
por NF normalizada, preservando zeros à esquerda e os diagnósticos canônicos dos
dois relatórios. Exibe KPIs, categorias de alerta e as dez NFs com alerta de maior
valor nominal; os detalhes completos permanecem filtráveis nas abas de apoio.

O total com alerta conta cada NF uma única vez, mesmo quando há vários motivos.
Diferenças só são calculadas quando as duas fontes estão presentes; ausência
não vira zero. Referências SAP ausentes, zero ou compostas ficam separadas.
Movimento por conta não representa balancete de saldos, e valor nominal não é
estimativa de perda. O modelo visual do painel fica em
`data/templates/Painel_Geral_Template.xlsx`; o preenchimento usa as dependências
Python existentes, sem exigir Node na máquina executora.

Os três arquivos e seus hashes são publicados atomicamente no mesmo diretório.
`--layout tabular` preserva as duas saídas técnicas anteriores. O painel não
substitui a validação de competência nem o aceite de negócio.

## Limites que continuam exigindo regra de negócio

O número da NF continua sendo a chave principal dentro do recorte validado.
Identidade de empresa emissora/série não é inferida de CNPJ do tomador.
Estornos, substituições e contrapartidas DG/RV não são associados automaticamente
por cliente ou semelhança de valor. Moeda e filtros da extração devem ser
confirmados na origem. A aprovação do fechamento continua com o responsável.
